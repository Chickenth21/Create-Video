"""Modular AI providers package (LLM script, Image generation, Video, TTS)."""

from app.providers.base import (
    DEFAULT_VIETNAMESE_VOICES,
    STYLE_PRESETS,
    ImageProvider,
    ScriptProvider,
    StylePreset,
    get_style_preset,
)
from app.providers.comfyui_image_provider import ComfyUIImageProvider
from app.providers.free_image_provider import (
    AIHordeImageProvider,
    AutoFallbackImageProvider,
    PollinationsImageProvider,
    create_image_provider,
)
from app.providers.gemini_image_provider import DEFAULT_IMAGE_MODELS, GeminiImageProvider
from app.providers.gemini_script_provider import GeminiScriptProvider
from app.providers.tts_provider import TTSProvider, TTSResult, resolve_voice_for_shot

__all__ = [
    "AIHordeImageProvider",
    "AutoFallbackImageProvider",
    "ComfyUIImageProvider",
    "DEFAULT_IMAGE_MODELS",
    "DEFAULT_VIETNAMESE_VOICES",
    "STYLE_PRESETS",
    "GeminiImageProvider",
    "GeminiScriptProvider",
    "PollinationsImageProvider",
    "TTSProvider",
    "TTSResult",
    "ImageProvider",
    "ScriptProvider",
    "StylePreset",
    "create_image_provider",
    "get_style_preset",
    "resolve_voice_for_shot",
]
