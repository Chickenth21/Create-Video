"""Gemini Image / Imagen provider for 4-angle Character Sheets and Storyboard Keyframes."""

from __future__ import annotations

import logging
import mimetypes
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image
from google import genai
from google.genai import types

from app.config import AppConfig, get_effective_api_key
from app.providers.base import ImageProvider, get_style_preset

logger = logging.getLogger(__name__)

DEFAULT_IMAGE_MODELS = [
    "gemini-3.1-flash-image",
    "gemini-3-pro-image",
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-lite-image",
]


def _detect_mime_type(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if mime and mime.startswith("image/"):
        return mime
    suffix = path.suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix == ".webp":
        return "image/webp"
    return "image/jpeg"


def _save_png_bytes(raw_bytes: bytes, output_path: Path) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(BytesIO(raw_bytes)) as img:
        img.save(output_path, format="PNG")
    return str(output_path)


class GeminiImageProvider(ImageProvider):
    """Generates character turnarounds and scene keyframes using google-genai."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._models_cache: dict[str, tuple[float, list[str]]] = {}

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
                timeout=90000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def list_image_models(self, force_refresh: bool = False) -> list[str]:
        """List available image-capable Gemini/Imagen models (cached 10 minutes per API key)."""
        api_key = get_effective_api_key(self.config)
        now_ts = time.monotonic()
        cached = self._models_cache.get(api_key)
        if not force_refresh and cached and (now_ts - cached[0]) < 600.0:
            return list(cached[1])
        try:
            client = self._create_client()
            found: list[str] = []
            for model in client.models.list():
                name = (getattr(model, "name", "") or "").replace("models/", "")
                lower = name.lower()
                if "image" in lower or "imagen" in lower:
                    if name not in found:
                        found.append(name)
            for fallback in DEFAULT_IMAGE_MODELS:
                if fallback not in found:
                    found.append(fallback)
            self._models_cache[api_key] = (now_ts, found)
            return list(found)
        except Exception as exc:
            logger.warning("Failed to list image models: %s", exc)
            return list(DEFAULT_IMAGE_MODELS)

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
        """Generate a single image with optional character reference images and model fallback."""
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Đã hủy vẽ ảnh.")

        client = self._create_client()
        configured = (self.config.image_model or DEFAULT_IMAGE_MODELS[0]).strip()
        candidates = [configured] + [m for m in DEFAULT_IMAGE_MODELS if m != configured]
        ratio = aspect_ratio if aspect_ratio in ("16:9", "9:16", "1:1", "3:4", "4:3") else "16:9"

        full_prompt = prompt.strip()
        if negative_prompt.strip():
            full_prompt += f"\nAvoid: {negative_prompt.strip()}"

        valid_refs: list[Path] = []
        for ref in (reference_images or [])[:6]:
            if not ref:
                continue
            p = Path(ref)
            if p.is_file():
                valid_refs.append(p)
        cached_ref_bytes = [
            (ref_path.read_bytes(), _detect_mime_type(ref_path)) for ref_path in valid_refs
        ]

        last_exc: Optional[Exception] = None
        for model_name in candidates:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy vẽ ảnh.")
            if on_progress:
                on_progress(f"Đang vẽ ảnh ({model_name})...")
            try:
                if model_name.startswith("imagen-"):
                    response = client.models.generate_images(
                        model=model_name,
                        prompt=full_prompt,
                        config=types.GenerateImagesConfig(
                            number_of_images=1,
                            output_mime_type="image/png",
                            aspect_ratio=ratio,
                        ),
                    )
                    images = getattr(response, "generated_images", None) or []
                    if not images:
                        raise RuntimeError("Imagen không trả về ảnh nào.")
                    raw_bytes = images[0].image.image_bytes
                    return _save_png_bytes(raw_bytes, output_path)

                parts: list[Any] = []
                if cached_ref_bytes:
                    for raw_ref, mime_ref in cached_ref_bytes:
                        parts.append(types.Part.from_bytes(data=raw_ref, mime_type=mime_ref))
                    parts.append(
                        "Strictly preserve the exact face, hair, eye color, outfit, accessories of the character(s) "
                        "AND the consistent architectural/background setting shown in the reference image(s). "
                        "Do not render any text or watermark.\n\n"
                        f"Scene description: {full_prompt}"
                    )
                else:
                    parts.append(
                        f"Generate a clean cinematic illustration with NO embedded text or watermarks.\n\n{full_prompt}"
                    )

                response = client.models.generate_content(
                    model=model_name,
                    contents=parts,
                    config=types.GenerateContentConfig(
                        response_modalities=["IMAGE", "TEXT"],
                        image_config=types.ImageConfig(aspect_ratio=ratio),
                    ),
                )
            except Exception as exc:
                last_exc = exc
                err_str = str(exc)
                if any(tok in err_str for tok in ("429", "RESOURCE_EXHAUSTED", "404", "NOT_FOUND", "503")):
                    logger.warning("Gemini Image model '%s' failed (%s); trying next.", model_name, err_str[:120])
                    continue
                raise

            candidates_out = getattr(response, "candidates", None) or []
            for cand in candidates_out:
                content = getattr(cand, "content", None)
                cand_parts = getattr(content, "parts", None) or []
                for part in cand_parts:
                    inline = getattr(part, "inline_data", None)
                    if inline and getattr(inline, "data", None):
                        return _save_png_bytes(bytes(inline.data), output_path)

            text_fallback = (getattr(response, "text", None) or "").strip()
            last_exc = RuntimeError(
                f"Model '{model_name}' không trả về dữ liệu ảnh."
                + (f" Phản hồi: {text_fallback[:200]}" if text_fallback else "")
            )

        assert last_exc is not None
        err_str = str(last_exc)
        if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
            raise RuntimeError(
                f"API Key hiện tại đã hết hạn mức / chưa bật Billing (429 RESOURCE_EXHAUSTED) cho model '{candidates[-1]}'. "
                "Vui lòng bật Billing tại https://aistudio.google.com/apikey hoặc đổi API Key khác."
            ) from last_exc
        raise last_exc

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
        """Generate 4 consistent reference angles for a character profile."""
        preset = get_style_preset(style_preset_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        char_desc = (description or character_name).strip()
        style_tail = preset.prompt_suffix

        view_specs = [
            (
                "front.png",
                "1/4 Chính diện",
                "front-facing head-and-shoulders character design portrait, neutral calm expression, "
                "looking straight at camera, clean solid light-grey studio background, even soft studio lighting",
                False,
            ),
            (
                "three_quarter.png",
                "2/4 Góc nghiêng 3/4",
                "three-quarter angle upper-body character turnaround view, confident subtle smile, "
                "same face hair and outfit, clean solid light-grey studio background, even studio lighting",
                True,
            ),
            (
                "full_body.png",
                "3/4 Toàn thân",
                "full-body standing character design sheet from head to shoes, neutral heroic stance, "
                "clearly showing full outfit, belt, footwear and proportions, clean solid light-grey studio background",
                True,
            ),
            (
                "expression.png",
                "4/4 Biểu cảm",
                "dramatic close-up portrait showing intense focused emotional expression with glowing subtle rim light, "
                "same face hair and accessories, clean dark-grey studio background",
                True,
            ),
        ]

        saved_paths: list[str] = []
        anchor_refs: list[str] = []
        if base_image and Path(base_image).is_file():
            anchor_refs.append(base_image)

        for filename, label, pose_desc, use_front_anchor in view_specs:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo Character Sheet.")
            if on_progress:
                on_progress(label)

            refs = list(anchor_refs)
            if use_front_anchor and saved_paths and saved_paths[0] not in refs:
                refs.insert(0, saved_paths[0])

            prompt = (
                f"Character design sheet for '{character_name}'. "
                f"Character appearance: {char_desc}. "
                f"Pose & framing: {pose_desc}. "
                f"Style: {style_tail}. "
                "Single character only, no text labels, no collage grid."
            )
            aspect = "3:4" if filename == "full_body.png" else "1:1"
            out_file = output_dir / filename
            saved = self.generate_image(
                prompt=prompt,
                output_path=out_file,
                aspect_ratio=aspect,
                reference_images=refs,
                negative_prompt=preset.negative_prompt + ", multiple characters, split screen, text labels",
            )
            saved_paths.append(saved)

        return saved_paths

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
        """Generate 2 consistent 16:9 environment/location views with no characters."""
        preset = get_style_preset(style_preset_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        loc_desc = (description or location_name).strip()
        style_tail = preset.prompt_suffix

        view_specs = [
            (
                "wide_establishing.png",
                "1/2 Toàn cảnh Bối cảnh",
                "wide establishing architectural environment shot showing full layout, lighting, sky/ceiling, "
                "and foreground/background spatial depth",
                False,
            ),
            (
                "detail_angle.png",
                "2/2 Góc cận Bối cảnh",
                "reverse medium-wide angle of the exact same environment showing consistent props, floor texture, "
                "walls, and ambient lighting from another camera position",
                True,
            ),
        ]

        saved_paths: list[str] = []
        anchor_refs: list[str] = []
        if base_image and Path(base_image).is_file():
            anchor_refs.append(base_image)

        for filename, label, framing_desc, use_wide_anchor in view_specs:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo ảnh Bối cảnh.")
            if on_progress:
                on_progress(label)

            refs = list(anchor_refs)
            if use_wide_anchor and saved_paths and saved_paths[0] not in refs:
                refs.insert(0, saved_paths[0])

            prompt = (
                f"Empty environment concept art for '{location_name}'. "
                f"Environment details: {loc_desc}. "
                f"Camera & framing: {framing_desc}. "
                f"Style: {style_tail}. "
                "Empty scene with NO people, NO characters, NO text labels, NO watermarks."
            )
            out_file = output_dir / filename
            saved = self.generate_image(
                prompt=prompt,
                output_path=out_file,
                aspect_ratio="16:9",
                reference_images=refs,
                negative_prompt=preset.negative_prompt + ", people, characters, human figures, text, watermark",
            )
            saved_paths.append(saved)

        return saved_paths
