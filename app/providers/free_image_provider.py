"""Free image providers (Pollinations AI, AI Horde) and Auto-Fallback factory."""

from __future__ import annotations

import base64
import hashlib
import logging
import math
import re
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote

import requests
from PIL import Image

from app.config import AppConfig, get_effective_api_key
from app.providers.base import ImageProvider, get_style_preset
from app.providers.comfyui_image_provider import ComfyUIImageProvider
from app.providers.gemini_image_provider import GeminiImageProvider

logger = logging.getLogger(__name__)

_POLLINATIONS_LOCK = threading.Lock()
_LAST_POLLINATIONS_TS: float = 0.0
_POLLINATIONS_COOLDOWN_SEC: float = 46.0


def _aspect_to_size(aspect_ratio: str, max_dim: int = 1024) -> tuple[int, int]:
    """Return (width, height) multiples of 64 matching the requested aspect ratio."""
    ratio = (aspect_ratio or "16:9").strip()
    if max_dim <= 576:
        # Fits AI Horde 0-kudos anonymous pixel budget (<= 512x512 / 576x320)
        table = {
            "16:9": (576, 320),
            "9:16": (320, 576),
            "3:4": (384, 512),
            "4:3": (512, 384),
            "1:1": (512, 512),
        }
        return table.get(ratio, (576, 320))

    table = {
        "16:9": (1024, 576),
        "9:16": (576, 1024),
        "3:4": (768, 1024),
        "4:3": (1024, 768),
        "1:1": (1024, 1024),
    }
    return table.get(ratio, (1024, 576))


def _stable_seed(seed_key: str) -> int:
    """Compute a deterministic positive 31-bit integer seed from an arbitrary string."""
    digest = hashlib.sha256((seed_key or "seed").encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _clean_prompt_for_url(prompt: str, max_len: int = 750) -> str:
    """Normalize whitespace and truncate cleanly at word boundaries for GET requests."""
    cleaned = re.sub(r"\s+", " ", (prompt or "").strip())
    if len(cleaned) <= max_len:
        return cleaned
    cut = cleaned[:max_len].rsplit(" ", 1)[0].strip()
    return cut or cleaned[:max_len]


def _parse_retry_after_seconds(status_code: int, body_text: str, headers: dict, default_sec: float = 46.0) -> float:
    """Extract wait seconds from Pollinations 402/429 message or Retry-After header."""
    m = re.search(r"retry\s+after\s+(\d+(?:\.\d+)?)\s*s", body_text or "", re.IGNORECASE)
    if m:
        return max(2.0, min(90.0, float(m.group(1)) + 1.5))

    hdr_val = headers.get("Retry-After") or headers.get("retry-after")
    if hdr_val:
        try:
            return max(2.0, min(90.0, float(hdr_val) + 1.0))
        except ValueError:
            pass

    return default_sec if status_code in (402, 429) else 4.0


def _cancellable_sleep(
    seconds: float,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[str], None]] = None,
    label_prefix: str = "Chờ giới hạn miễn phí",
) -> None:
    """Sleep in 0.5s increments while reporting countdown and respecting cancellation."""
    end_ts = time.monotonic() + max(0.0, seconds)
    last_reported = -1
    while True:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Đã hủy vẽ ảnh.")
        rem = end_ts - time.monotonic()
        if rem <= 0:
            break
        sec_int = max(1, math.ceil(rem))
        if on_progress and sec_int != last_reported:
            on_progress(f"{label_prefix} ({sec_int}s)...")
            last_reported = sec_int
        time.sleep(min(0.5, rem))


def _save_validated_png(
    raw_bytes: bytes,
    output_path: Path,
    target_size: Optional[tuple[int, int]] = None,
) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB")
        if target_size and rgb.size != target_size:
            rgb = rgb.resize(target_size, Image.Resampling.LANCZOS)
        rgb.save(output_path, format="PNG")
    return str(output_path)


class PollinationsImageProvider(ImageProvider):
    """Free image generation via Pollinations AI (auto-paces 45s IP cooldown)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "GeminiVideoStudio/1.0"})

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
        global _LAST_POLLINATIONS_TS

        width, height = _aspect_to_size(aspect_ratio, max_dim=1024)
        model_name = (self.config.pollinations_model or "flux").strip()
        clean_prompt = _clean_prompt_for_url(prompt)
        if not clean_prompt:
            raise ValueError("Prompt vẽ ảnh không được để trống.")

        chosen_seed = seed if seed is not None else _stable_seed(clean_prompt)
        url = f"https://image.pollinations.ai/prompt/{quote(clean_prompt)}"
        params = {
            "width": width,
            "height": height,
            "model": model_name,
            "nologo": "true",
            "seed": chosen_seed,
        }

        last_err: Optional[Exception] = None
        for attempt in range(4):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy vẽ ảnh.")

            # Reserve slot under lock, then sleep outside lock so concurrent threads serialize cleanly
            wait_rem = 0.0
            with _POLLINATIONS_LOCK:
                now_ts = time.monotonic()
                target_ts = (
                    _LAST_POLLINATIONS_TS + _POLLINATIONS_COOLDOWN_SEC
                    if _LAST_POLLINATIONS_TS > 0
                    else now_ts
                )
                if target_ts > now_ts:
                    wait_rem = target_ts - now_ts
                    _LAST_POLLINATIONS_TS = target_ts
                else:
                    _LAST_POLLINATIONS_TS = now_ts

            if wait_rem > 0.0:
                _cancellable_sleep(
                    wait_rem,
                    cancel_event=cancel_event,
                    on_progress=on_progress,
                    label_prefix="Chờ nhịp miễn phí Pollinations",
                )

            try:
                if on_progress:
                    on_progress("Đang vẽ ảnh (Pollinations)...")
                resp = self._session.get(
                    url,
                    params=params,
                    timeout=60,
                )
                if resp.status_code == 200 and resp.content:
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "image" in ctype or resp.content[:4] in (
                        b"\xff\xd8\xff\xe0",
                        b"\xff\xd8\xff\xe1",
                        b"\x89PNG",
                    ):
                        with _POLLINATIONS_LOCK:
                            _LAST_POLLINATIONS_TS = max(_LAST_POLLINATIONS_TS, time.monotonic())
                        return _save_validated_png(resp.content, output_path)

                body_txt = resp.text[:300] if hasattr(resp, "text") else ""
                last_err = RuntimeError(f"Pollinations HTTP {resp.status_code}: {body_txt}")
                if resp.status_code in (400, 401, 403, 404):
                    raise last_err
                if resp.status_code in (402, 429) or resp.status_code >= 500:
                    wait_sec = _parse_retry_after_seconds(resp.status_code, body_txt, dict(resp.headers))
                    with _POLLINATIONS_LOCK:
                        _LAST_POLLINATIONS_TS = max(
                            _LAST_POLLINATIONS_TS,
                            time.monotonic() + max(0.0, wait_sec - _POLLINATIONS_COOLDOWN_SEC),
                        )
                    if attempt < 3:
                        _cancellable_sleep(
                            wait_sec,
                            cancel_event=cancel_event,
                            on_progress=on_progress,
                            label_prefix="Chờ giới hạn miễn phí",
                        )
                        continue
            except RuntimeError:
                raise
            except Exception as exc:
                last_err = exc
                if attempt < 3:
                    _cancellable_sleep(
                        3.0 * (attempt + 1),
                        cancel_event=cancel_event,
                        on_progress=on_progress,
                        label_prefix="Thử kết nối lại",
                    )

        raise RuntimeError(f"Pollinations AI vẽ ảnh thất bại: {last_err}")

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
        preset = get_style_preset(style_preset_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        char_desc = (description or character_name).strip()
        base_seed = _stable_seed(f"char:{character_name}:{char_desc}")

        view_specs = [
            (
                "front.png",
                "1/4 Chính diện",
                "front-facing head-and-shoulders character portrait, calm expression, solid light-grey studio background",
                "1:1",
            ),
            (
                "three_quarter.png",
                "2/4 Góc nghiêng 3/4",
                "three-quarter angle upper-body character view, subtle smile, solid light-grey studio background",
                "1:1",
            ),
            (
                "full_body.png",
                "3/4 Toàn thân",
                "full-body standing character design sheet from head to shoes, solid light-grey studio background",
                "3:4",
            ),
            (
                "expression.png",
                "4/4 Biểu cảm",
                "dramatic close-up portrait showing intense focused expression, glowing rim light, dark studio background",
                "1:1",
            ),
        ]

        saved_paths: list[str] = []
        for idx, (filename, label, pose_desc, aspect) in enumerate(view_specs):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo Character Sheet.")
            if on_progress:
                on_progress(label)

            def sub_progress(msg: str, lbl: str = label) -> None:
                if on_progress:
                    on_progress(f"{lbl} · {msg}")

            prompt = (
                f"Single character design sheet of {character_name}, {char_desc}, "
                f"{pose_desc}, {preset.prompt_suffix}, no text, no watermark"
            )
            saved = self.generate_image(
                prompt=prompt,
                output_path=output_dir / filename,
                aspect_ratio=aspect,
                negative_prompt=preset.negative_prompt,
                seed=base_seed + idx,
                cancel_event=cancel_event,
                on_progress=sub_progress,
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
        preset = get_style_preset(style_preset_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        loc_desc = (description or location_name).strip()
        base_seed = _stable_seed(f"loc:{location_name}:{loc_desc}")

        view_specs = [
            (
                "wide_establishing.png",
                "1/2 Toàn cảnh Bối cảnh",
                "wide establishing architectural environment shot, spatial depth, empty scene with no people",
            ),
            (
                "detail_angle.png",
                "2/2 Góc cận Bối cảnh",
                "reverse medium-wide angle of the exact same environment, consistent lighting, no people",
            ),
        ]

        saved_paths: list[str] = []
        for idx, (filename, label, framing_desc) in enumerate(view_specs):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo ảnh Bối cảnh.")
            if on_progress:
                on_progress(label)

            def sub_progress(msg: str, lbl: str = label) -> None:
                if on_progress:
                    on_progress(f"{lbl} · {msg}")

            prompt = (
                f"Empty environment concept art of {location_name}, {loc_desc}, "
                f"{framing_desc}, {preset.prompt_suffix}, no people, no text"
            )
            saved = self.generate_image(
                prompt=prompt,
                output_path=output_dir / filename,
                aspect_ratio="16:9",
                negative_prompt=preset.negative_prompt,
                seed=base_seed + idx,
                cancel_event=cancel_event,
                on_progress=sub_progress,
            )
            saved_paths.append(saved)
        return saved_paths


class AIHordeImageProvider(ImageProvider):
    """Free community-powered image generation via AI Horde (0-kudos size + LANCZOS upscale)."""

    _API_BASE = "https://stablehorde.net/api/v2"
    _ANON_KEY = "0000000000"

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._session = requests.Session()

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
        # Anonymous 0-kudos budget is <= 576x576 and steps <= 20; upscale to HD after download
        gen_w, gen_h = _aspect_to_size(aspect_ratio, max_dim=576)
        target_size = _aspect_to_size(aspect_ratio, max_dim=1024)

        full_prompt = re.sub(r"\s+", " ", (prompt or "").strip())
        if not full_prompt:
            raise ValueError("Prompt vẽ ảnh không được để trống.")
        if negative_prompt.strip():
            full_prompt = f"{full_prompt} ### {negative_prompt.strip()}"

        headers = {
            "apikey": self._ANON_KEY,
            "Client-Agent": "GeminiVideoStudio:1.0:local",
            "Content-Type": "application/json",
        }
        seed_str = str(seed if seed is not None else _stable_seed(full_prompt))
        attempts = [
            (gen_w, gen_h, 18),
            (max(320, gen_w - 64), max(320, gen_h - 64), 15),
        ]

        if on_progress:
            on_progress("Đang xếp hàng AI Horde...")

        job_id = None
        last_err_text = ""
        for w_try, h_try, steps_try in attempts:
            payload = {
                "prompt": full_prompt[:1000],
                "params": {
                    "width": w_try,
                    "height": h_try,
                    "steps": steps_try,
                    "sampler_name": "k_euler",
                    "cfg_scale": 7.0,
                    "n": 1,
                    "seed": seed_str,
                },
                "nsfw": False,
                "censor_nsfw": True,
                "r2": True,
            }
            sub = self._session.post(
                f"{self._API_BASE}/generate/async",
                headers=headers,
                json=payload,
                timeout=30,
            )
            if sub.status_code < 400:
                job_id = (sub.json() or {}).get("id")
                break
            last_err_text = f"({sub.status_code}): {sub.text[:240]}"
            if sub.status_code == 403 and "kudos" in sub.text.lower():
                logger.info("AI Horde 403 KudosUpfront at %sx%s s%s, retrying lighter...", w_try, h_try, steps_try)
                continue
            raise RuntimeError(f"AI Horde từ chối yêu cầu {last_err_text}")

        if not job_id:
            raise RuntimeError(f"AI Horde từ chối yêu cầu {last_err_text or '(không có job ID)'}")

        for _ in range(45):
            _cancellable_sleep(3.0, cancel_event=cancel_event)
            chk = self._session.get(f"{self._API_BASE}/generate/check/{job_id}", headers=headers, timeout=20)
            if chk.status_code >= 400:
                continue
            cdata = chk.json() or {}
            if cdata.get("faulted"):
                raise RuntimeError("AI Horde worker gặp lỗi khi tạo ảnh.")
            if on_progress:
                qpos = cdata.get("queue_position", 0)
                wait_est = cdata.get("wait_time", 0)
                on_progress(f"AI Horde đang vẽ (chờ ~{wait_est}s, vị trí #{qpos})...")
            if cdata.get("done"):
                break
        else:
            raise RuntimeError("AI Horde quá thời gian chờ (135s). Hãy thử lại hoặc chọn Pollinations AI.")

        st = self._session.get(f"{self._API_BASE}/generate/status/{job_id}", headers=headers, timeout=30)
        if st.status_code >= 400:
            raise RuntimeError(f"Không lấy được kết quả AI Horde ({st.status_code}).")
        gens = (st.json() or {}).get("generations") or []
        if not gens:
            raise RuntimeError("AI Horde hoàn tất nhưng không có ảnh trả về.")

        img_val = str(gens[0].get("img") or "")
        if img_val.startswith("http"):
            dl = self._session.get(img_val, timeout=45)
            if dl.status_code >= 400 or not dl.content:
                raise RuntimeError(f"Không tải được ảnh từ AI Horde ({dl.status_code}).")
            return _save_validated_png(dl.content, output_path, target_size=target_size)
        if img_val:
            raw = base64.b64decode(img_val)
            return _save_validated_png(raw, output_path, target_size=target_size)
        raise RuntimeError("Dữ liệu ảnh AI Horde trống.")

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
        preset = get_style_preset(style_preset_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        char_desc = (description or character_name).strip()
        base_seed = _stable_seed(f"char:{character_name}:{char_desc}")

        view_specs = [
            ("front.png", "1/4 Chính diện", "front portrait, calm expression, grey background", "1:1"),
            ("three_quarter.png", "2/4 Góc nghiêng 3/4", "three-quarter view, grey background", "1:1"),
            ("full_body.png", "3/4 Toàn thân", "full body standing character sheet, grey background", "3:4"),
            ("expression.png", "4/4 Biểu cảm", "dramatic close-up portrait, dark background", "1:1"),
        ]
        saved_paths: list[str] = []
        for idx, (filename, label, pose_desc, aspect) in enumerate(view_specs):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo Character Sheet.")
            if on_progress:
                on_progress(label)
            prompt = f"Character {character_name}, {char_desc}, {pose_desc}, {preset.prompt_suffix}"
            saved_paths.append(
                self.generate_image(
                    prompt=prompt,
                    output_path=output_dir / filename,
                    aspect_ratio=aspect,
                    negative_prompt=preset.negative_prompt,
                    seed=base_seed + idx,
                    cancel_event=cancel_event,
                    on_progress=lambda m, lbl=label: on_progress(f"{lbl} · {m}") if on_progress else None,
                )
            )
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
        preset = get_style_preset(style_preset_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        loc_desc = (description or location_name).strip()
        base_seed = _stable_seed(f"loc:{location_name}:{loc_desc}")

        view_specs = [
            ("wide_establishing.png", "1/2 Toàn cảnh Bối cảnh", "wide establishing empty scene, no people"),
            ("detail_angle.png", "2/2 Góc cận Bối cảnh", "reverse wide angle empty environment, no people"),
        ]
        saved_paths: list[str] = []
        for idx, (filename, label, framing_desc) in enumerate(view_specs):
            if cancel_event and cancel_event.is_set():
                raise RuntimeError("Đã hủy tạo ảnh Bối cảnh.")
            if on_progress:
                on_progress(label)
            prompt = f"Environment art of {location_name}, {loc_desc}, {framing_desc}, {preset.prompt_suffix}"
            saved_paths.append(
                self.generate_image(
                    prompt=prompt,
                    output_path=output_dir / filename,
                    aspect_ratio="16:9",
                    negative_prompt=preset.negative_prompt,
                    seed=base_seed + idx,
                    cancel_event=cancel_event,
                    on_progress=lambda m, lbl=label: on_progress(f"{lbl} · {m}") if on_progress else None,
                )
            )
        return saved_paths


class AutoFallbackImageProvider(ImageProvider):
    """Tries GeminiImageProvider first (if key present), falling back to Pollinations on 429/quota."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._gemini = GeminiImageProvider(config)
        self._free = PollinationsImageProvider(config)

    @staticmethod
    def _is_quota_or_key_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(
            token in msg
            for token in (
                "429",
                "404",
                "503",
                "504",
                "resource_exhausted",
                "limit: 0",
                "chưa có gemini api key",
                "quota",
                "deadline",
                "timed out",
            )
        )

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
        if get_effective_api_key(self.config):
            try:
                return self._gemini.generate_image(
                    prompt=prompt,
                    output_path=output_path,
                    aspect_ratio=aspect_ratio,
                    reference_images=reference_images,
                    negative_prompt=negative_prompt,
                    seed=seed,
                    cancel_event=cancel_event,
                    on_progress=on_progress,
                )
            except Exception as exc:
                if not self._is_quota_or_key_error(exc):
                    raise
                logger.info("Gemini Image unavailable, falling back to Pollinations AI: %s", exc)
        return self._free.generate_image(
            prompt=prompt,
            output_path=output_path,
            aspect_ratio=aspect_ratio,
            reference_images=reference_images,
            negative_prompt=negative_prompt,
            seed=seed,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )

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
        if get_effective_api_key(self.config):
            try:
                return self._gemini.generate_character_views(
                    character_name=character_name,
                    description=description,
                    style_preset_id=style_preset_id,
                    output_dir=output_dir,
                    base_image=base_image,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                )
            except Exception as exc:
                if not self._is_quota_or_key_error(exc):
                    raise
                logger.info("Gemini Character Sheet quota hit, falling back to Pollinations AI.")
        return self._free.generate_character_views(
            character_name=character_name,
            description=description,
            style_preset_id=style_preset_id,
            output_dir=output_dir,
            base_image=base_image,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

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
        if get_effective_api_key(self.config):
            try:
                return self._gemini.generate_location_views(
                    location_name=location_name,
                    description=description,
                    style_preset_id=style_preset_id,
                    output_dir=output_dir,
                    base_image=base_image,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                )
            except Exception as exc:
                if not self._is_quota_or_key_error(exc):
                    raise
                logger.info("Gemini Location Views quota hit, falling back to Pollinations AI.")
        return self._free.generate_location_views(
            location_name=location_name,
            description=description,
            style_preset_id=style_preset_id,
            output_dir=output_dir,
            base_image=base_image,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )


def create_image_provider(config: AppConfig) -> ImageProvider:
    """Instantiate the configured ImageProvider (free or Gemini)."""
    kind = (config.image_provider or "pollinations_free").strip().lower()
    if kind == "comfyui_free":
        return ComfyUIImageProvider(config)
    if kind == "gemini":
        return GeminiImageProvider(config)
    if kind == "aihorde_free":
        return AIHordeImageProvider(config)
    if kind == "auto":
        return AutoFallbackImageProvider(config)
    return PollinationsImageProvider(config)
