"""Base provider interfaces, style presets, and voice presets for AI Short Drama Studio."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
import threading


@dataclass(frozen=True)
class StylePreset:
    """Visual style preset shared across character sheets, keyframes, and video prompts."""

    id: str
    name_vi: str
    prompt_suffix: str
    negative_prompt: str


STYLE_PRESETS: dict[str, StylePreset] = {
    "donghua_3d": StylePreset(
        id="donghua_3d",
        name_vi="3D Donghua Tiên hiệp / Đô thị (UE5)",
        prompt_suffix=(
            "3D Chinese Donghua CGI animation style, semi-realistic anime shading, "
            "Unreal Engine 5 cinematic render, sculpted layered hair strands, "
            "volumetric rim lighting, shallow depth of field, high detail"
        ),
        negative_prompt=(
            "2D flat cartoon, blurry, deformed hands, extra fingers, distorted face, "
            "warped text, low quality, watermark"
        ),
    ),
    "chibi_3d": StylePreset(
        id="chibi_3d",
        name_vi="3D Chibi / Tinh linh Hệ thống (Nendoroid)",
        prompt_suffix=(
            "3D Chinese Donghua chibi fairy style, 3-head Nendoroid proportions, "
            "huge luminous anime eyes with star catchlights, soft pastel glow, "
            "delicate subsurface skin shading, Unreal Engine 5 stylized render"
        ),
        negative_prompt=(
            "realistic adult proportions, creepy face, blurry, extra limbs, low quality, watermark"
        ),
    ),
    "cinematic_real": StylePreset(
        id="cinematic_real",
        name_vi="Điện ảnh Người thật (Cinematic Live-Action)",
        prompt_suffix=(
            "photorealistic cinema film still, 35mm anamorphic lens, dramatic film color grading, "
            "natural skin texture, cinematic volumetric lighting, shallow depth of field"
        ),
        negative_prompt=(
            "cartoon, anime, 3D CGI plastic skin, blurry, deformed hands, extra fingers, watermark"
        ),
    ),
    "xianxia_liveaction": StylePreset(
        id="xianxia_liveaction",
        name_vi="Tiên Hiệp Người Thật 9:16 (Live-Action Cinema)",
        prompt_suffix=(
            "35mm live-action Chinese xianxia cinema film still, photorealistic real human actor, "
            "natural skin pores and hair strands, intricate embroidered traditional hanfu silk robes, "
            "jade ornaments, floating immortal peaks in atmospheric mist, dramatic volumetric rim lighting, "
            "shallow depth of field, movie color grading"
        ),
        negative_prompt=(
            "2D anime, flat cartoon, 3D CGI plastic doll skin, blurry, deformed hands, "
            "extra fingers, distorted face, warped text, watermark, low quality"
        ),
    ),
    "anime_2d": StylePreset(
        id="anime_2d",
        name_vi="Anime 2D Điện ảnh (Cel Shading)",
        prompt_suffix=(
            "high-budget 2D anime movie frame, crisp cel shading, expressive eyes, "
            "vivid atmospheric lighting, Makoto Shinkai / ufotable inspired background detail"
        ),
        negative_prompt=(
            "3D render, photorealistic, blurry, bad anatomy, extra fingers, watermark"
        ),
    ),
    "cyber_dark": StylePreset(
        id="cyber_dark",
        name_vi="Cyberpunk / Sci-Fi Tương lai",
        prompt_suffix=(
            "dark cyberpunk sci-fi 3D CGI animation, neon rain reflections, futuristic metropolis, "
            "dramatic cyan and magenta rim lighting, high-contrast cinematic framing"
        ),
        negative_prompt=(
            "bright flat daylight, medieval village, blurry, distorted anatomy, watermark"
        ),
    ),
}


def get_style_preset(preset_id: str) -> StylePreset:
    """Return StylePreset matching preset_id or default to donghua_3d."""
    return STYLE_PRESETS.get(preset_id) or STYLE_PRESETS["donghua_3d"]


DEFAULT_VIETNAMESE_VOICES: list[tuple[str, str]] = [
    ("Nam Minh — Nam trầm (Edge-TTS)", "vi-VN-NamMinhNeural"),
    ("Hoài My — Nữ truyền cảm (Edge-TTS)", "vi-VN-HoaiMyNeural"),
    ("Gemini TTS — Giọng Nam kể chuyện", "gemini-tts:Charon"),
    ("Gemini TTS — Giọng Nữ nhẹ nhàng", "gemini-tts:Aoede"),
    ("Gemini TTS — Giọng Tinh linh / Trẻ", "gemini-tts:Puck"),
    ("Local F5-TTS / VietTTS — Giọng Clone Nhân Vật", "local_tts:clone"),
    ("ElevenLabs — Rachel / Đa ngôn ngữ v2 (Key)", "elevenlabs:21m00Tcm4TlvDq8ikWAM"),
    ("ElevenLabs — Antoni / Nam trầm v2 (Key)", "elevenlabs:ErXwobaYiN019PkySvjV"),
]


class ImageProvider(ABC):
    """Abstract interface for character sheet & storyboard keyframe image generation."""

    @abstractmethod
    def generate_image(
        self,
        prompt: str,
        output_path: Path,
        aspect_ratio: str = "16:9",
        reference_images: Optional[list[str]] = None,
        negative_prompt: str = "",
        seed: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Generate a single image saved to output_path and return its file path."""

    @abstractmethod
    def generate_character_views(
        self,
        character_name: str,
        description: str,
        style_preset_id: str,
        output_dir: Path,
        base_image: Optional[str] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> list[str]:
        """Generate a consistent 4-angle character sheet and return saved paths."""

    def generate_location_views(
        self,
        location_name: str,
        description: str,
        style_preset_id: str,
        output_dir: Path,
        base_image: Optional[str] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> list[str]:
        """Generate consistent environment/location views (optional override)."""
        raise NotImplementedError("Provider does not implement location view generation.")


class ScriptProvider(ABC):
    """Abstract interface for AI director storyboarding."""

    @abstractmethod
    def generate_storyboard(
        self,
        premise: str,
        style_preset_id: str = "donghua_3d",
        num_shots: int = 10,
        aspect_ratio: str = "16:9",
        existing_characters: Optional[list[Any]] = None,
        existing_locations: Optional[list[Any]] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, Any]:
        """Convert a story premise into structured characters and storyboard shots."""
