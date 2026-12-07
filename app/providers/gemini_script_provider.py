"""Gemini AI Director provider converting story premises into structured storyboards."""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any, Callable, Optional

from google import genai
from google.genai import types

from app.config import AppConfig, get_effective_api_key
from app.models import CharacterProfile, LocationProfile
from app.providers.base import ScriptProvider, get_style_preset

logger = logging.getLogger(__name__)

FALLBACK_SCRIPT_MODELS = [
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
]


def _format_quota_or_api_error(exc: Exception, model_name: str) -> RuntimeError:
    msg = str(exc)
    if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
        return RuntimeError(
            f"API Key hiện tại đã hết hạn mức / chưa bật Billing (429 RESOURCE_EXHAUSTED) cho model '{model_name}'. "
            "Vui lòng bật Billing tại https://aistudio.google.com/apikey hoặc đổi API Key khác."
        )
    return RuntimeError(f"Lỗi Gemini Script ({model_name}): {msg}")


def parse_storyboard_json(raw_text: str) -> dict[str, Any]:
    """Parse AI Director JSON output safely, stripping markdown code fences if present."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise ValueError("Gemini trả về nội dung kịch bản trống.")

    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    # Recover illegal trailing commas emitted by some fast LLM models
    cleaned_no_trailing = re.sub(r",\s*([\]}])", r"\1", cleaned)
    try:
        data = json.loads(cleaned_no_trailing)
    except json.JSONDecodeError:
        data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Dữ liệu phân cảnh JSON không hợp lệ (không phải object).")

    episode_title = str(data.get("episode_title") or "Tập 1").strip()
    synopsis = str(data.get("synopsis") or "").strip()

    raw_chars = data.get("characters") or []
    characters: list[dict[str, str]] = []
    if isinstance(raw_chars, list):
        for ch in raw_chars:
            if not isinstance(ch, dict):
                continue
            name = str(ch.get("name") or "").strip()
            if not name:
                continue
            characters.append(
                {
                    "name": name,
                    "role": str(ch.get("role") or "").strip(),
                    "description": str(ch.get("description") or "").strip(),
                    "voice_hint": str(ch.get("voice_hint") or "vi-VN-NamMinhNeural").strip(),
                }
            )

    raw_locs = data.get("locations") or []
    locations: list[dict[str, str]] = []
    if isinstance(raw_locs, list):
        for loc in raw_locs:
            if not isinstance(loc, dict):
                continue
            lname = str(loc.get("name") or "").strip()
            if not lname:
                continue
            locations.append(
                {
                    "name": lname,
                    "time_of_day": str(loc.get("time_of_day") or "").strip(),
                    "description": str(loc.get("description") or "").strip(),
                }
            )

    raw_shots = data.get("shots") or []
    shots: list[dict[str, Any]] = []
    if isinstance(raw_shots, list):
        for idx, sh in enumerate(raw_shots, start=1):
            if not isinstance(sh, dict):
                continue
            raw_sh_chars = sh.get("characters") or []
            if isinstance(raw_sh_chars, str):
                sh_chars = [c.strip() for c in raw_sh_chars.split(",") if c.strip()]
            elif isinstance(raw_sh_chars, list):
                sh_chars = [str(c).strip() for c in raw_sh_chars if str(c).strip()]
            else:
                sh_chars = []

            try:
                dur = max(3, min(15, int(sh.get("duration_seconds", 4))))
            except (TypeError, ValueError):
                dur = 4

            trans = str(sh.get("transition") or "cut").strip().lower()
            if trans not in ("cut", "fade", "dissolve"):
                trans = "cut"

            shots.append(
                {
                    "index": idx,
                    "camera": str(sh.get("camera") or "Medium Shot").strip(),
                    "characters": sh_chars,
                    "location": str(sh.get("location") or "").strip(),
                    "image_prompt": str(sh.get("image_prompt") or "").strip(),
                    "motion_prompt": str(sh.get("motion_prompt") or "").strip(),
                    "dialogue": str(sh.get("dialogue") or "").strip(),
                    "speaker": str(sh.get("speaker") or "Người dẫn chuyện").strip(),
                    "emotion": str(sh.get("emotion") or "bình tĩnh").strip(),
                    "duration_seconds": dur,
                    "transition": trans,
                    "hud_text": str(sh.get("hud_text") or "").strip(),
                }
            )

    return {
        "episode_title": episode_title,
        "synopsis": synopsis,
        "characters": characters,
        "locations": locations,
        "shots": shots,
    }


class GeminiScriptProvider(ScriptProvider):
    """Generates character sheets and multi-shot drama storyboards via Gemini LLM."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _create_client(self) -> genai.Client:
        api_key = get_effective_api_key(self.config)
        if not api_key:
            raise ValueError(
                "Chưa có Gemini API Key. Vui lòng vào tab Cài đặt để nhập API Key."
            )
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",
                timeout=120000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def generate_storyboard(
        self,
        premise: str,
        style_preset_id: str = "donghua_3d",
        num_shots: int = 10,
        aspect_ratio: str = "16:9",
        existing_characters: Optional[list[CharacterProfile]] = None,
        existing_locations: Optional[list[LocationProfile]] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """Turn a story premise into characters, locations, and structured storyboard shots (up to 120)."""
        cleaned_premise = premise.strip()
        if not cleaned_premise:
            raise ValueError("Vui lòng nhập ý tưởng hoặc nội dung truyện trước.")

        preset = get_style_preset(style_preset_id)
        num_shots = max(3, min(120, int(num_shots)))

        existing_block = ""
        if existing_characters:
            lines = [
                f"- {c.name}: {c.description.strip() or '(chưa có mô tả)'}"
                for c in existing_characters
            ]
            existing_block += (
                "\n\nExisting saved characters (reuse these exact names if they appear in the story):\n"
                + "\n".join(lines)
            )
        if existing_locations:
            loc_lines = [
                f"- {loc.name} ({loc.time_of_day or 'bối cảnh'}): {loc.description.strip() or '(chưa có mô tả)'}"
                for loc in existing_locations
            ]
            existing_block += (
                "\n\nExisting saved locations/settings (reuse these exact location names if they appear):\n"
                + "\n".join(loc_lines)
            )

        live_action_note = ""
        if style_preset_id in ("xianxia_liveaction", "cinematic_real"):
            live_action_note = (
                "\n- Because style is Live-Action Cinema, write image_prompt/motion_prompt for photorealistic "
                "real actors, natural skin pores, intricate fabric physics, 35mm shallow DOF, and cinematic mist/lighting (NEVER 2D anime or 3D CGI)."
            )

        def call_model(system_instruction: str, user_prompt: str) -> dict[str, Any]:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tách kịch bản.")
            client = self._create_client()
            configured = (self.config.prompt_helper_model or "gemini-3.5-flash").strip()
            candidates: list[str] = []
            for m in [configured, *FALLBACK_SCRIPT_MODELS]:
                if m and m not in candidates:
                    candidates.append(m)

            last_exc: Optional[Exception] = None
            for model_name in candidates:
                thinking_modes = (False,) if "flash-lite" in model_name.lower() else (True, False)
                for use_fast_thinking in thinking_modes:
                    if cancel_event and cancel_event.is_set():
                        raise RuntimeError("Đã hủy tách kịch bản.")
                    try:
                        cfg_kwargs: dict[str, Any] = {
                            "system_instruction": system_instruction,
                            "temperature": 0.75,
                            "response_mime_type": "application/json",
                        }
                        if use_fast_thinking:
                            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)

                        response = client.models.generate_content(
                            model=model_name,
                            contents=user_prompt,
                            config=types.GenerateContentConfig(**cfg_kwargs),
                        )
                        raw_text = (getattr(response, "text", None) or "").strip()
                        return parse_storyboard_json(raw_text)
                    except Exception as exc:
                        last_exc = exc
                        err_str = str(exc)
                        if use_fast_thinking and (
                            "400" in err_str or "INVALID_ARGUMENT" in err_str or "thinking" in err_str.lower()
                        ):
                            logger.debug("Model %s rejected thinking_config, retrying without it", model_name)
                            continue
                        logger.warning("Storyboard generation failed on %s: %s", model_name, err_str[:180])
                        break

            assert last_exc is not None
            raise _format_quota_or_api_error(last_exc, candidates[-1]) from last_exc

        def build_sys_prompt(target_count: int, batch_note: str = "") -> str:
            return f"""You are an expert AI Short Drama & Cinema Director.
Convert the user's story/premise into a production-ready JSON storyboard for this segment with EXACTLY {target_count} shots.

Target visual style: {preset.name_vi} ({preset.prompt_suffix})
Target aspect ratio: {aspect_ratio}

Return ONLY valid JSON matching this schema:
{{
  "episode_title": "Short catchy Vietnamese episode title",
  "synopsis": "1-2 sentence Vietnamese episode summary",
  "characters": [
    {{
      "name": "Short Character Name",
      "role": "Nam chính | Tinh linh Hệ thống | Phản diện | Nhân vật phụ",
      "description": "Detailed ENGLISH visual anchor description: ethnicity, age, face, eye color, exact hairstyle & highlight streaks, signature outfit, key accessories (earrings/headband/hairpin), style keywords.",
      "voice_hint": "vi-VN-NamMinhNeural or vi-VN-HoaiMyNeural"
    }}
  ],
  "locations": [
    {{
      "name": "Short Vietnamese Location Name (e.g. Sân đấu Học viện Võ đạo)",
      "time_of_day": "Ban ngày | Hoàng hôn | Đêm tối | Trong nhà",
      "description": "Detailed ENGLISH environment anchor description: architecture, materials, floor/walls, sky/lighting color palette, props, atmosphere, style keywords."
    }}
  ],
  "shots": [
    {{
      "camera": "Wide Establishing | Medium Shot | Over-the-Shoulder | Close-Up | Extreme Close-Up | Low-Angle Hero",
      "characters": ["Exact Character Name"],
      "location": "Exact Location Name from locations list",
      "image_prompt": "Detailed ENGLISH keyframe still prompt: camera framing, exact character action/pose/expression, clothing, environment, lighting, atmosphere, and style suffix. NO embedded text/subtitles inside image.",
      "motion_prompt": "Concise ENGLISH camera & subject animation prompt for Image-to-Video (4-6s subtle motion, hair/cloth movement, camera push-in or pan).",
      "dialogue": "Natural Vietnamese voiceover or spoken line for this shot (10-28 words, punchy drama pacing).",
      "speaker": "Character Name or Người dẫn chuyện",
      "emotion": "Vietnamese emotion tag (e.g. lạnh lùng, kinh ngạc, hào hứng, căng thẳng)",
      "duration_seconds": 4,
      "transition": "cut",
      "hud_text": "Optional short Vietnamese System HUD popup text ONLY if a glowing system notification appears in this shot, otherwise empty string"
    }}
  ]
}}

Rules:
- Vary camera angles (avoid repeating the same angle consecutively).
- Group consecutive shots occurring in the same place under the exact same "location" name so backgrounds stay visually consistent.
- All image_prompt, motion_prompt, character descriptions, and location descriptions MUST be in English. All dialogue, episode_title, synopsis, speaker, emotion, hud_text, and location names MUST be in Vietnamese.
- duration_seconds must be an integer between 4 and 8.
- transition must be one of "cut", "fade", or "dissolve".{live_action_note}{batch_note}{existing_block}"""

        if num_shots <= 25:
            if on_progress:
                on_progress(f"Đang tách kịch bản {num_shots} cảnh...")
            sys_p = build_sys_prompt(
                num_shots,
                batch_note="\n- Open Shot 1 with a strong visual hook and end the final shot with a dramatic cliffhanger.",
            )
            return call_model(sys_p, f"Story / Premise:\n{cleaned_premise}")

        # Batch-chunking pipeline for long episodes (26..120 shots)
        batch_size = 20
        counts: list[int] = []
        remaining = num_shots
        while remaining > 0:
            c = min(batch_size, remaining)
            counts.append(c)
            remaining -= c

        merged_title = ""
        merged_synopsis = ""
        all_chars: list[dict[str, str]] = []
        seen_char_names: set[str] = set()
        all_locs: list[dict[str, str]] = []
        seen_loc_names: set[str] = set()
        all_shots: list[dict[str, Any]] = []

        total_batches = len(counts)
        for b_idx, b_count in enumerate(counts, start=1):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tách kịch bản.")
            start_no = len(all_shots) + 1
            end_no = start_no + b_count - 1
            if on_progress:
                on_progress(f"Đang tách kịch bản phần {b_idx}/{total_batches} (Cảnh {start_no}–{end_no}/{num_shots})...")

            continuity = ""
            if all_shots:
                recent = all_shots[-3:]
                recent_lines = [
                    f"Shot {s['index']} [{s['location']} | {s['camera']}]: {s['dialogue']}"
                    for s in recent
                ]
                known_c = ", ".join(c["name"] for c in all_chars) or "N/A"
                known_l = ", ".join(loc["name"] for loc in all_locs) or "N/A"
                continuity = (
                    f"\n\nContinuity context (MUST continue seamlessly from Shot {all_shots[-1]['index']}):\n"
                    f"- Established characters (reuse exact names): {known_c}\n"
                    f"- Established locations (reuse exact names): {known_l}\n"
                    f"- Previous last shots:\n" + "\n".join(recent_lines)
                )

            act_note = (
                f"\n- You are writing ACT {b_idx}/{total_batches} covering shots {start_no}..{end_no} out of {num_shots} total shots."
            )
            if b_idx == 1:
                act_note += " Open with an explosive hook."
            elif b_idx == total_batches:
                act_note += " Resolve the climax and end the final shot with a gripping cliffhanger."
            else:
                act_note += " Escalate conflict and keep strict continuity from the previous act."

            part_data = call_model(
                build_sys_prompt(b_count, batch_note=act_note),
                f"Story / Premise:\n{cleaned_premise}{continuity}",
            )
            if not merged_title:
                merged_title = str(part_data.get("episode_title") or "Tập 1").strip()
            if not merged_synopsis:
                merged_synopsis = str(part_data.get("synopsis") or "").strip()

            for ch in part_data.get("characters") or []:
                nm = str(ch.get("name") or "").strip()
                if nm and nm.lower() not in seen_char_names:
                    seen_char_names.add(nm.lower())
                    all_chars.append(ch)
            for loc in part_data.get("locations") or []:
                lnm = str(loc.get("name") or "").strip()
                if lnm and lnm.lower() not in seen_loc_names:
                    seen_loc_names.add(lnm.lower())
                    all_locs.append(loc)
            for sh in part_data.get("shots") or []:
                all_shots.append(sh)

        for idx, sh in enumerate(all_shots, start=1):
            sh["index"] = idx

        return {
            "episode_title": merged_title or "Tập 1",
            "synopsis": merged_synopsis,
            "characters": all_chars,
            "locations": all_locs,
            "shots": all_shots,
        }
