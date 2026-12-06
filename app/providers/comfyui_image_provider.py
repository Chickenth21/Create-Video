"""ComfyUI local / Google Colab (tunnel) high-quality Anime image provider with IP-Adapter."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Optional

import requests
from PIL import Image

from app.config import AppConfig
from app.providers.base import ImageProvider, get_style_preset

logger = logging.getLogger(__name__)

_PREFERRED_ANIME_KEYWORDS: tuple[str, ...] = (
    "animagine",
    "illustrious",
    "noobai",
    "pony",
    "anime",
    "counterfeit",
    "anything",
)

_BASELINE_NEGATIVE_TOKENS: tuple[str, ...] = (
    "lowres",
    "bad anatomy",
    "bad hands",
    "extra fingers",
    "missing fingers",
    "text",
    "error",
    "worst quality",
    "low quality",
    "jpeg artifacts",
    "signature",
    "watermark",
    "username",
    "blurry",
    "artist name",
    "deformed face",
    "disfigured",
)


def _sdxl_aspect_to_size(aspect_ratio: str) -> tuple[int, int]:
    """Return SDXL-optimal (width, height) multiples of 64 for the aspect ratio."""
    ratio = (aspect_ratio or "16:9").strip()
    table = {
        "16:9": (1152, 640),
        "9:16": (640, 1152),
        "3:4": (832, 1152),
        "4:3": (1152, 832),
        "1:1": (1024, 1024),
    }
    return table.get(ratio, (1152, 640))


def _stable_seed(seed_key: str) -> int:
    """Compute a deterministic positive 31-bit integer seed from an arbitrary string."""
    digest = hashlib.sha256((seed_key or "seed").encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _enhance_positive_prompt(prompt: str) -> str:
    """Append high-quality SDXL Anime boosters if not already present (no 750-char cap)."""
    cleaned = re.sub(r"\s+", " ", (prompt or "").strip())
    if not cleaned:
        return ""
    if "masterpiece" in cleaned.lower():
        return cleaned
    return f"masterpiece, best quality, very aesthetic, absurdres, {cleaned}"


def _build_negative_prompt(negative_prompt: str = "") -> str:
    """Merge caller negative prompt with strong SDXL Anime negative baseline."""
    merged: list[str] = []
    seen: set[str] = set()
    for raw_source in (negative_prompt or "", ", ".join(_BASELINE_NEGATIVE_TOKENS)):
        for part in raw_source.split(","):
            token = part.strip()
            if not token:
                continue
            key = token.lower()
            if key not in seen:
                seen.add(key)
                merged.append(token)
    return ", ".join(merged)


class ComfyUIImageProvider(ImageProvider):
    """High-quality free image generation via ComfyUI API (Local or Colab tunnel)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._client_id = uuid.uuid4().hex
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "GeminiVideoStudio/1.0"})
        self._ckpt_cache: dict[str, tuple[float, list[str]]] = {}
        self._ipa_cache: dict[str, tuple[float, bool]] = {}
        self._upload_cache: dict[tuple[str, str, int, int], str] = {}
        self._cache_ttl_sec: float = 60.0

    @property
    def base_url(self) -> str:
        raw = (getattr(self.config, "comfyui_url", "") or "http://127.0.0.1:8188").strip()
        return raw.rstrip("/") or "http://127.0.0.1:8188"

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": "GeminiVideoStudio/1.0"}

    def invalidate_cache(self) -> None:
        """Clear cached checkpoint/node probes for this provider."""
        self._ckpt_cache.clear()
        self._ipa_cache.clear()

    def list_checkpoints(self, timeout: int = 10, force_refresh: bool = False) -> list[str]:
        """Fetch available checkpoint filenames from ComfyUI /object_info (short TTL cached)."""
        base = self.base_url
        cached = self._ckpt_cache.get(base)
        now_ts = time.monotonic()
        if not force_refresh and cached and (now_ts - cached[0]) < self._cache_ttl_sec:
            return list(cached[1])

        url = f"{base}/object_info/CheckpointLoaderSimple"
        resp = self._session.get(url, timeout=timeout)
        if resp.status_code != 200:
            raise RuntimeError(
                f"ComfyUI trả về HTTP {resp.status_code} khi lấy danh sách checkpoint."
            )
        data = resp.json()
        node = data.get("CheckpointLoaderSimple") if isinstance(data, dict) else None
        if not isinstance(node, dict):
            return []
        ckpt_field = (
            node.get("input", {}).get("required", {}).get("ckpt_name", [])
        )
        result = (
            [str(x) for x in ckpt_field[0] if str(x).strip()]
            if isinstance(ckpt_field, list) and ckpt_field and isinstance(ckpt_field[0], list)
            else []
        )
        self._ckpt_cache[base] = (now_ts, result)
        return list(result)

    def has_ipadapter(self, timeout: int = 10, force_refresh: bool = False) -> bool:
        """Return True if ComfyUI_IPAdapter_plus nodes are registered on the server."""
        base = self.base_url
        cached = self._ipa_cache.get(base)
        now_ts = time.monotonic()
        if not force_refresh and cached and (now_ts - cached[0]) < self._cache_ttl_sec:
            return cached[1]
        try:
            for node_name in ("IPAdapterUnifiedLoader", "IPAdapterAdvanced", "PrepImageForClipVision"):
                resp = self._session.get(
                    f"{base}/object_info/{node_name}",
                    timeout=timeout,
                )
                if resp.status_code != 200:
                    self._ipa_cache[base] = (now_ts, False)
                    return False
                payload = resp.json()
                if not isinstance(payload, dict) or node_name not in payload:
                    self._ipa_cache[base] = (now_ts, False)
                    return False
            self._ipa_cache[base] = (now_ts, True)
            return True
        except Exception:
            return False

    def pick_checkpoint(self, checkpoints: list[str]) -> str:
        """Pick configured checkpoint or auto-prefer SDXL Anime models."""
        configured = (getattr(self.config, "comfyui_checkpoint", "") or "").strip()
        if configured:
            if not checkpoints or configured in checkpoints:
                return configured
            logger.warning(
                "Configured checkpoint '%s' not found on %s; falling back to available model.",
                configured,
                self.base_url,
            )
        if not checkpoints:
            return ""
        for ckpt in checkpoints:
            low = ckpt.lower()
            if any(kw in low for kw in _PREFERRED_ANIME_KEYWORDS):
                return ckpt
        return checkpoints[0]

    def test_connection(self) -> tuple[bool, str]:
        """Check ComfyUI reachability, GPU VRAM, checkpoints, and IP-Adapter support."""
        base = self.base_url
        self.invalidate_cache()
        try:
            stats_resp = self._session.get(f"{base}/system_stats", timeout=10)
            if stats_resp.status_code != 200:
                return False, (
                    f"Không kết nối được ComfyUI tại {base} (HTTP {stats_resp.status_code})."
                )
            stats = stats_resp.json() if stats_resp.content else {}
        except requests.exceptions.RequestException as exc:
            return False, (
                f"Không thể kết nối ComfyUI tại {base}.\n"
                "Hãy kiểm tra ComfyUI local đang chạy (cổng 8188) hoặc dán đúng link "
                "https://*.trycloudflare.com từ Google Colab.\n"
                f"Chi tiết: {exc}"
            )

        gpu_line = "Không đọc được thông tin GPU"
        devices = stats.get("devices") if isinstance(stats, dict) else None
        if isinstance(devices, list) and devices:
            dev = devices[0] if isinstance(devices[0], dict) else {}
            dev_name = dev.get("name") or dev.get("type") or "GPU"
            vram_total = dev.get("vram_total") or 0
            if vram_total:
                gb = vram_total / (1024 ** 3)
                gpu_line = f"{dev_name} ({gb:.1f} GB VRAM)"
            else:
                gpu_line = str(dev_name)

        try:
            checkpoints = self.list_checkpoints(timeout=10, force_refresh=True)
        except Exception as exc:
            return False, f"Kết nối tới {base} thành công nhưng lỗi đọc checkpoint: {exc}"

        selected = self.pick_checkpoint(checkpoints)
        ipa_ready = self.has_ipadapter(timeout=10, force_refresh=True)
        ipa_text = (
            "✅ Đã cài IP-Adapter (giữ đồng bộ nhân vật từ ảnh tham chiếu)"
            if ipa_ready
            else "⚠️ Chưa thấy ComfyUI_IPAdapter_plus (sẽ vẽ theo mô tả chữ)"
        )

        if not checkpoints:
            return False, (
                f"Đã kết nối {base} ({gpu_line}) nhưng chưa có file Checkpoint nào trong "
                "models/checkpoints/. Hãy tải animagine-xl-3.1.safetensors trước."
            )

        return True, (
            f"Kết nối ComfyUI thành công!\n"
            f"• Máy chủ: {base}\n"
            f"• GPU: {gpu_line}\n"
            f"• Checkpoint ({len(checkpoints)} model) — Đang chọn: {selected}\n"
            f"• {ipa_text}"
        )

    def _upload_reference_image(self, image_path: Path) -> str:
        """Upload a local reference image to ComfyUI input/ (cached by mtime+size)."""
        resolved = image_path.resolve()
        st = resolved.stat()
        cache_key = (self.base_url, str(resolved), st.st_mtime_ns, st.st_size)
        cached_name = self._upload_cache.get(cache_key)
        if cached_name:
            return cached_name

        unique_name = f"ref_{uuid.uuid4().hex[:10]}.png"
        buf = BytesIO()
        with Image.open(resolved) as img:
            img.convert("RGB").save(buf, format="PNG")
        buf.seek(0)

        resp = self._session.post(
            f"{self.base_url}/upload/image",
            files={"image": (unique_name, buf.getvalue(), "image/png")},
            data={"overwrite": "true"},
            timeout=30,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(
                f"Upload ảnh tham chiếu lên ComfyUI thất bại (HTTP {resp.status_code}): "
                f"{resp.text[:250]}"
            )
        payload = resp.json()
        name = str(payload.get("name") or unique_name)
        subfolder = str(payload.get("subfolder") or "").strip("/")
        remote_ref = f"{subfolder}/{name}" if subfolder else name
        self._upload_cache[cache_key] = remote_ref
        return remote_ref

    @staticmethod
    def build_workflow(
        checkpoint: str,
        positive_prompt: str,
        negative_prompt: str,
        width: int,
        height: int,
        seed: int,
        steps: int,
        cfg: float,
        ref_image_name: Optional[str] = None,
        ipadapter_weight: float = 0.50,
        start_at: float = 0.20,
    ) -> dict[str, Any]:
        """Build a clean ComfyUI API prompt graph (with optional IP-Adapter Plus)."""
        workflow: dict[str, Any] = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": checkpoint},
            },
            "2": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": positive_prompt, "clip": ["1", 1]},
            },
            "3": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": negative_prompt, "clip": ["1", 1]},
            },
            "4": {
                "class_type": "EmptyLatentImage",
                "inputs": {"width": int(width), "height": int(height), "batch_size": 1},
            },
        }

        model_ref: list[Any] = ["1", 0]
        if ref_image_name and float(ipadapter_weight) > 0.0:
            workflow["10"] = {
                "class_type": "LoadImage",
                "inputs": {"image": ref_image_name},
            }
            workflow["13"] = {
                "class_type": "PrepImageForClipVision",
                "inputs": {
                    "image": ["10", 0],
                    "interpolation": "LANCZOS",
                    "crop_position": "pad",
                    "sharpening": 0.0,
                },
            }
            workflow["11"] = {
                "class_type": "IPAdapterUnifiedLoader",
                "inputs": {"model": ["1", 0], "preset": "PLUS (high strength)"},
            }
            workflow["12"] = {
                "class_type": "IPAdapterAdvanced",
                "inputs": {
                    "model": ["11", 0],
                    "ipadapter": ["11", 1],
                    "image": ["13", 0],
                    "weight": float(ipadapter_weight),
                    "weight_type": "ease in-out",
                    "combine_embeds": "concat",
                    "start_at": max(0.0, min(0.5, float(start_at))),
                    "end_at": 0.75,
                    "embeds_scaling": "K+V w/ C penalty",
                },
            }
            model_ref = ["12", 0]

        workflow["5"] = {
            "class_type": "KSampler",
            "inputs": {
                "model": model_ref,
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
                "seed": int(seed),
                "steps": int(steps),
                "cfg": float(cfg),
                "sampler_name": "euler_ancestral",
                "scheduler": "normal",
                "denoise": 1.0,
            },
        }
        workflow["6"] = {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["5", 0], "vae": ["1", 2]},
        }
        workflow["7"] = {
            "class_type": "SaveImage",
            "inputs": {"images": ["6", 0], "filename_prefix": "render_video"},
        }
        return workflow

    @staticmethod
    def _is_ipadapter_error(err_text: str) -> bool:
        low = (err_text or "").lower()
        return any(
            marker in low
            for marker in ("ipadapter", "clip_vision", "clipvision", "ip-adapter", "unifiedloader")
        )

    def _interrupt_best_effort(self) -> None:
        try:
            self._session.post(f"{self.base_url}/interrupt", timeout=5)
        except Exception:
            pass

    def _execute_workflow(
        self,
        workflow: dict[str, Any],
        output_path: Path,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        timeout_sec: float = 300.0,
    ) -> str:
        queue_resp = self._session.post(
            f"{self.base_url}/prompt",
            json={"prompt": workflow, "client_id": self._client_id},
            timeout=30,
        )
        if queue_resp.status_code != 200:
            raise RuntimeError(
                f"ComfyUI từ chối workflow (HTTP {queue_resp.status_code}): {queue_resp.text[:350]}"
            )

        queue_data = queue_resp.json()
        node_errors = queue_data.get("node_errors")
        if node_errors:
            raise RuntimeError(f"ComfyUI node_errors: {node_errors}")

        prompt_id = str(queue_data.get("prompt_id") or "").strip()
        if not prompt_id:
            raise RuntimeError(f"ComfyUI không trả về prompt_id: {queue_data}")

        deadline = time.monotonic() + timeout_sec
        start_ts = time.monotonic()
        last_sec = -1
        consecutive_poll_errs = 0

        while time.monotonic() < deadline:
            if cancel_event and cancel_event.is_set():
                self._interrupt_best_effort()
                raise RuntimeError("Đã hủy vẽ ảnh ComfyUI.")

            elapsed = int(time.monotonic() - start_ts)
            if on_progress and elapsed != last_sec:
                on_progress(f"ComfyUI đang vẽ ({elapsed}s)...")
                last_sec = elapsed

            try:
                hist_resp = self._session.get(
                    f"{self.base_url}/history/{prompt_id}",
                    timeout=15,
                )
                consecutive_poll_errs = 0
            except requests.exceptions.RequestException as exc:
                consecutive_poll_errs += 1
                logger.warning(
                    "Transient ComfyUI poll error (%d/5): %s", consecutive_poll_errs, exc
                )
                if consecutive_poll_errs >= 5:
                    raise RuntimeError(f"Mất kết nối tới ComfyUI khi đang vẽ: {exc}") from exc
                time.sleep(1.5)
                continue

            if hist_resp.status_code == 200:
                hist_json = hist_resp.json()
                entry = hist_json.get(prompt_id) if isinstance(hist_json, dict) else None
                if isinstance(entry, dict):
                    status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
                    status_str = str(status.get("status_str") or "")
                    if status_str == "error":
                        raise RuntimeError(
                            f"ComfyUI lỗi thực thi workflow: {status.get('messages')}"
                        )

                    outputs = entry.get("outputs") if isinstance(entry.get("outputs"), dict) else {}
                    for node_out in outputs.values():
                        if not isinstance(node_out, dict):
                            continue
                        images = node_out.get("images")
                        if isinstance(images, list) and images:
                            img_info = images[0]
                            view_resp = self._session.get(
                                f"{self.base_url}/view",
                                params={
                                    "filename": img_info.get("filename", ""),
                                    "subfolder": img_info.get("subfolder", ""),
                                    "type": img_info.get("type", "output"),
                                },
                                timeout=60,
                            )
                            if view_resp.status_code != 200:
                                raise RuntimeError(
                                    f"Tải ảnh từ ComfyUI thất bại (HTTP {view_resp.status_code})."
                                )
                            output_path.parent.mkdir(parents=True, exist_ok=True)
                            with Image.open(BytesIO(view_resp.content)) as pil_img:
                                pil_img.convert("RGB").save(output_path, format="PNG")
                            return str(output_path)

                    if status.get("completed"):
                        raise RuntimeError("ComfyUI hoàn tất nhưng không tạo được ảnh đầu ra.")

            time.sleep(1.0)

        self._interrupt_best_effort()
        raise RuntimeError(f"ComfyUI vẽ quá thời gian ({int(timeout_sec)}s).")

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
        ipadapter_weight_override: Optional[float] = None,
        ipadapter_start_at: float = 0.20,
    ) -> str:
        positive_prompt = _enhance_positive_prompt(prompt)
        if not positive_prompt:
            raise ValueError("Prompt vẽ ảnh không được để trống.")

        neg_prompt = _build_negative_prompt(negative_prompt)
        width, height = _sdxl_aspect_to_size(aspect_ratio)
        chosen_seed = int(seed) if seed is not None else _stable_seed(positive_prompt)

        steps = max(10, min(60, int(getattr(self.config, "comfyui_steps", 24) or 24)))
        cfg = max(1.0, min(15.0, float(getattr(self.config, "comfyui_cfg", 6.5) or 6.5)))
        ipa_weight = (
            float(ipadapter_weight_override)
            if ipadapter_weight_override is not None
            else float(getattr(self.config, "comfyui_ipadapter_weight", 0.50))
        )
        ipa_weight = max(0.0, min(1.0, ipa_weight))

        try:
            checkpoints = self.list_checkpoints(timeout=12)
        except requests.exceptions.RequestException as exc:
            raise RuntimeError(
                f"Không thể kết nối ComfyUI tại {self.base_url}. "
                "Hãy bật ComfyUI local hoặc Google Colab tunnel rồi thử lại.\n"
                f"Chi tiết: {exc}"
            ) from exc

        checkpoint = self.pick_checkpoint(checkpoints)
        if not checkpoint:
            raise RuntimeError(
                f"ComfyUI tại {self.base_url} chưa có checkpoint nào trong models/checkpoints/."
            )

        valid_refs = [
            Path(p) for p in (reference_images or []) if p and Path(p).is_file()
        ]
        ref_image_name: Optional[str] = None
        if valid_refs and ipa_weight > 0.0 and self.has_ipadapter(timeout=8):
            if on_progress:
                on_progress("Đang tải ảnh tham chiếu lên ComfyUI...")
            try:
                ref_image_name = self._upload_reference_image(valid_refs[0])
            except Exception as exc:
                logger.warning("Failed uploading reference image to ComfyUI, using txt2img: %s", exc)
                ref_image_name = None

        workflow = self.build_workflow(
            checkpoint=checkpoint,
            positive_prompt=positive_prompt,
            negative_prompt=neg_prompt,
            width=width,
            height=height,
            seed=chosen_seed,
            steps=steps,
            cfg=cfg,
            ref_image_name=ref_image_name,
            ipadapter_weight=ipa_weight,
            start_at=ipadapter_start_at,
        )

        try:
            return self._execute_workflow(
                workflow=workflow,
                output_path=output_path,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
        except Exception as exc:
            if ref_image_name and self._is_ipadapter_error(str(exc)):
                logger.warning(
                    "IP-Adapter failed on ComfyUI server (%s); retrying without IP-Adapter.", exc
                )
                if on_progress:
                    on_progress("Thiếu model IP-Adapter, tự chuyển sang chế độ txt2img...")
                fallback_wf = self.build_workflow(
                    checkpoint=checkpoint,
                    positive_prompt=positive_prompt,
                    negative_prompt=neg_prompt,
                    width=width,
                    height=height,
                    seed=chosen_seed,
                    steps=steps,
                    cfg=cfg,
                    ref_image_name=None,
                    ipadapter_weight=0.0,
                )
                return self._execute_workflow(
                    workflow=fallback_wf,
                    output_path=output_path,
                    cancel_event=cancel_event,
                    on_progress=on_progress,
                )
            raise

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
        base_seed = _stable_seed(f"comfy_char:{character_name}:{char_desc}:{style_preset_id}")

        view_specs = [
            (
                "front.png",
                "1/4 Chính diện",
                "front-facing upper-body character portrait, neutral calm expression, flat solid light-grey studio background",
                "1:1",
            ),
            (
                "three_quarter.png",
                "2/4 Góc nghiêng 3/4",
                "three-quarter angle upper-body character view, subtle slight smile, flat solid light-grey studio background",
                "1:1",
            ),
            (
                "full_body.png",
                "3/4 Toàn thân",
                "full-body standing character design sheet from head to shoes, relaxed standing pose, flat solid light-grey studio background",
                "3:4",
            ),
            (
                "expression.png",
                "4/4 Biểu cảm",
                "dramatic close-up portrait showing intense focused expression, warm rim light, dark moody studio background",
                "1:1",
            ),
        ]

        saved_paths: list[str] = []
        anchor_ref: Optional[str] = base_image if (base_image and Path(base_image).is_file()) else None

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
                f"{pose_desc}, {preset.prompt_suffix}, solo, clean silhouette"
            )
            refs = [anchor_ref] if anchor_ref else None
            saved = self.generate_image(
                prompt=prompt,
                output_path=output_dir / filename,
                aspect_ratio=aspect,
                reference_images=refs,
                negative_prompt=preset.negative_prompt,
                seed=base_seed + idx,
                cancel_event=cancel_event,
                on_progress=sub_progress,
            )
            saved_paths.append(saved)
            if idx == 0 and not anchor_ref:
                anchor_ref = saved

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
        base_seed = _stable_seed(f"comfy_loc:{location_name}:{loc_desc}")

        view_specs = [
            (
                "wide_establishing.png",
                "1/2 Toàn cảnh Bối cảnh",
                "wide establishing architectural environment shot, spatial depth, empty scene with no people",
            ),
            (
                "detail_angle.png",
                "2/2 Góc cận Bối cảnh",
                "reverse medium-wide angle of the exact same environment, consistent lighting and architecture, no people",
            ),
        ]

        saved_paths: list[str] = []
        anchor_ref: Optional[str] = base_image if (base_image and Path(base_image).is_file()) else None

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
                f"{framing_desc}, {preset.prompt_suffix}, scenery, no humans, no people"
            )
            refs = [anchor_ref] if anchor_ref else None
            saved = self.generate_image(
                prompt=prompt,
                output_path=output_dir / filename,
                aspect_ratio="16:9",
                reference_images=refs,
                negative_prompt=preset.negative_prompt,
                seed=base_seed + idx,
                cancel_event=cancel_event,
                on_progress=sub_progress,
                ipadapter_weight_override=0.45 if refs else None,
            )
            saved_paths.append(saved)
            if idx == 0 and not anchor_ref:
                anchor_ref = saved

        return saved_paths
