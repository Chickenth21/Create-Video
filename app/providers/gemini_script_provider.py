"""Gemini AI Director provider converting story premises into structured storyboards."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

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
    ) -> dict[str, Any]:
        """Turn a story premise into characters, locations, and structured storyboard shots."""
        cleaned_premise = premise.strip()
        if not cleaned_premise:
            raise ValueError("Vui lòng nhập ý tưởng hoặc nội dung truyện trước.")

        preset = get_style_preset(style_preset_id)
        num_shots = max(3, min(30, int(num_shots)))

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

        system_instruction = f"""You are an expert AI Short Drama & 3D Donghua Director.
Convert the user's story/premise into a production-ready JSON storyboard for an episode with EXACTLY {num_shots} shots.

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
- Open Shot 1 with a strong visual hook, vary camera angles (avoid repeating the same angle consecutively), and end the final shot with a dramatic cliffhanger.
- Group consecutive shots occurring in the same place under the exact same "location" name so backgrounds stay visually consistent.
- All image_prompt, motion_prompt, character descriptions, and location descriptions MUST be in English. All dialogue, episode_title, synopsis, speaker, emotion, hud_text, and location names MUST be in Vietnamese.
- duration_seconds must be an integer between 4 and 8.
- transition must be one of "cut", "fade", or "dissolve".{existing_block}"""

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
                        contents=f"Story / Premise:\n{cleaned_premise}",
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
