"""Gemini AI Edit Planner for optimizing EditTimeline pacing, transitions, and Ken Burns motion."""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Optional

from google import genai
from google.genai import types

from app.config import AppConfig, get_effective_api_key
from app.core.timeline import EditTimeline, KEN_BURNS_MODES, TRANSITION_MODES
from app.providers.gemini_script_provider import FALLBACK_SCRIPT_MODELS

logger = logging.getLogger(__name__)


class AIEditPlanner:
    """Uses Gemini text model to refine EditTimeline pacing, transitions, and camera motion."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _create_client(self) -> genai.Client:
        api_key = get_effective_api_key(self.config)
        if not api_key:
            raise ValueError("Chưa có Gemini API Key. Vui lòng vào tab Cài đặt để nhập API Key.")
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=45000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def optimize_timeline(self, timeline: EditTimeline) -> EditTimeline:
        """Ask Gemini to optimize clip duration, transitions, and Ken Burns motion on a copy."""
        if not timeline.clips:
            raise ValueError("Timeline chưa có cảnh nào để tối ưu.")

        compact_clips = [
            {
                "shot_id": c.shot_id,
                "index": c.index,
                "source_type": c.source_type,
                "duration": c.duration,
                "audio_duration": c.audio_duration,
                "dialogue": c.dialogue,
                "emotion": c.emotion,
                "hud_text": c.hud_text,
                "transition": c.transition,
                "ken_burns": c.ken_burns,
            }
            for c in timeline.clips
        ]

        system_instruction = (
            "You are an expert AI Short Drama Film Editor. Given a JSON list of timeline clips, "
            "optimize pacing, transitions, and Ken Burns camera motion for high-retention short drama.\n"
            "Return ONLY valid JSON: {\"clips\": [{\"shot_id\": \"...\", \"duration\": 4.5, "
            "\"transition\": \"cut|fade|dissolve\", \"transition_duration\": 0.45, "
            "\"ken_burns\": \"none|zoom_in|zoom_out|pan_left|pan_right\"}]}.\n"
            "Rules:\n"
            "- Keep the exact same shot_id values.\n"
            "- If audio_duration > 0, duration MUST be >= audio_duration + 0.30.\n"
            "- Use 'cut' for fast action/dialogue beats, 'dissolve' or 'fade' for emotional or location shifts.\n"
            "- For source_type == 'video', set ken_burns to 'none'. For 'keyframe', vary zoom_in, zoom_out, pan_left, pan_right.\n"
            "- transition_duration must be between 0.3 and 0.7 (or 0.0 for 'cut')."
        )

        client = self._create_client()
        configured = (self.config.prompt_helper_model or "gemini-3.5-flash").strip()
        candidates: list[str] = []
        for m in [configured, *FALLBACK_SCRIPT_MODELS]:
            if m and m not in candidates:
                candidates.append(m)

        last_exc: Optional[Exception] = None
        for model_name in candidates:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=json.dumps({"clips": compact_clips}, ensure_ascii=False),
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.4,
                        response_mime_type="application/json",
                    ),
                )
                raw = (getattr(response, "text", None) or "").strip()
                fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
                if fence:
                    raw = fence.group(1).strip()
                raw = re.sub(r",\s*([\]}])", r"\1", raw)
                parsed = json.loads(raw)
                return self._apply_updates(timeline, parsed)
            except Exception as exc:
                last_exc = exc
                logger.warning("AIEditPlanner failed on %s: %s", model_name, str(exc)[:180])

        if last_exc is not None and ("429" in str(last_exc) or "RESOURCE_EXHAUSTED" in str(last_exc)):
            raise RuntimeError(
                f"API Key đã hết hạn mức (429 RESOURCE_EXHAUSTED) cho '{candidates[-1]}'."
            ) from last_exc
        raise RuntimeError(f"AI Biên tập không thể tối ưu timeline: {last_exc}")

    @staticmethod
    def _apply_updates(timeline: EditTimeline, parsed: dict[str, Any]) -> EditTimeline:
        updated = EditTimeline.from_dict(timeline.to_dict())
        items = parsed.get("clips") if isinstance(parsed, dict) else None
        if not isinstance(items, list):
            raise ValueError("AI Biên tập trả về JSON thiếu danh sách 'clips'.")

        by_id: dict[str, dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("shot_id") or "").strip()
            if sid and sid not in by_id:
                by_id[sid] = item

        pad_s = max(0.0, float(getattr(updated, "pad_seconds", 0.35) or 0.35))
        for clip in updated.clips:
            patch = by_id.get(clip.shot_id)
            if not patch:
                continue
            trans = str(patch.get("transition") or clip.transition).strip().lower()
            if trans in TRANSITION_MODES:
                clip.transition = trans

            if clip.transition == "cut":
                clip.transition_duration = 0.0
            else:
                try:
                    td = float(patch.get("transition_duration", clip.transition_duration or 0.45))
                    if math.isfinite(td):
                        clip.transition_duration = round(max(0.25, min(0.8, td)), 2)
                except (TypeError, ValueError):
                    pass

            if clip.source_type == "keyframe":
                kb = str(patch.get("ken_burns") or clip.ken_burns).strip().lower()
                if kb in KEN_BURNS_MODES:
                    clip.ken_burns = kb
            else:
                clip.ken_burns = "none"

            try:
                new_dur = float(patch.get("duration", clip.duration))
                if math.isfinite(new_dur):
                    min_dur = max(1.5, (clip.audio_duration + pad_s) if clip.audio_duration > 0 else 1.5)
                    clip.duration = round(max(min_dur, min(60.0, new_dur)), 2)
            except (TypeError, ValueError):
                pass

        return updated
