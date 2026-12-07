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
from typing import TYPE_CHECKING, Any, Callable, Optional

import requests
from PIL import Image

from app.config import AppConfig
from app.providers.base import ImageProvider, get_style_preset

if TYPE_CHECKING:
    from app.services.comfyui_capability import ComfyUICapabilities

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

_PREFERRED_REALISTIC_KEYWORDS: tuple[str, ...] = (
    "juggernaut",
    "realvis",
    "realistic",
    "epicrealism",
    "flux",
    "cyberrealistic",
    "dreamshaper",
    "majicmix",
)

_REALISTIC_PRESETS: tuple[str, ...] = ("cinematic_real", "xianxia_liveaction")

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

_REALISTIC_NEGATIVE_TOKENS: tuple[str, ...] = (
    "anime",
    "2d cartoon",
    "illustration",
    "3d cgi",
    "plastic skin",
    "painting",
)


def _sdxl_aspect_to_size(aspect_ratio: str, low_vram: bool = False) -> tuple[int, int]:
    """Return SDXL-optimal (width, height) multiples of 64 for the aspect ratio."""
    ratio = (aspect_ratio or "16:9").strip()
    if low_vram:
        table = {
            "16:9": (1024, 576),
            "9:16": (576, 1024),
            "3:4": (768, 1024),
            "4:3": (1024, 768),
            "1:1": (896, 896),
        }
        return table.get(ratio, (1024, 576))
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


def _enhance_positive_prompt(prompt: str, style_preset_id: str = "") -> str:
    """Append realistic or SDXL Anime quality boosters according to style preset."""
    cleaned = re.sub(r"\s+", " ", (prompt or "").strip())
    if not cleaned:
        return ""
    low = cleaned.lower()
    if style_preset_id in _REALISTIC_PRESETS:
        if "photorealistic" in low or "raw photo" in low or "35mm" in low:
            return cleaned
        return f"RAW photo, 8k uhd, photorealistic cinema still, natural skin texture, {cleaned}"
    if "masterpiece" in low:
        return cleaned
    return f"masterpiece, best quality, very aesthetic, absurdres, {cleaned}"


def _build_negative_prompt(negative_prompt: str = "", style_preset_id: str = "") -> str:
    """Merge caller negative prompt with strong Anime or Realistic negative baseline."""
    merged: list[str] = []
    seen: set[str] = set()
    extras = (
        (", ".join(_REALISTIC_NEGATIVE_TOKENS) if style_preset_id in _REALISTIC_PRESETS else ""),
    )
    for raw_source in (negative_prompt or "", ", ".join(_BASELINE_NEGATIVE_TOKENS), *extras):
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
        from app.services.comfyui_capability import ComfyUICapabilityService

        self._ckpt_cache.clear()
        self._ipa_cache.clear()
        ComfyUICapabilityService.invalidate(self.base_url)

    def probe_capabilities(self, force_refresh: bool = False) -> ComfyUICapabilities:
        """Return cached ComfyUICapabilities for this provider's server."""
        from app.services.comfyui_capability import ComfyUICapabilityService

        return ComfyUICapabilityService.probe(
            self.base_url,
            timeout=10,
            force_refresh=force_refresh,
        )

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

    def pick_checkpoint(self, checkpoints: list[str], style_preset_id: str = "") -> str:
        """Pick configured checkpoint or auto-prefer Realistic/Anime models per preset."""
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
        keywords = (
            _PREFERRED_REALISTIC_KEYWORDS
            if style_preset_id in _REALISTIC_PRESETS
            else _PREFERRED_ANIME_KEYWORDS
        )
        for ckpt in checkpoints:
            low = ckpt.lower()
            if any(kw in low for kw in keywords):
                return ckpt
        if style_preset_id in _REALISTIC_PRESETS:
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
        lora_name: str = "",
        lora_weight: float = 0.75,
        face_mode: str = "ipadapter_plus",
        extra_ref_names: Optional[list[str]] = None,
        enable_facedetailer: bool = False,
        sampler_name: str = "euler_ancestral",
        scheduler: str = "normal",
    ) -> dict[str, Any]:
        """Build ComfyUI API prompt graph with optional LoRA, FaceID/InstantID, Multi-Ref, and FaceDetailer."""
        workflow: dict[str, Any] = {
            "1": {
                "class_type": "CheckpointLoaderSimple",
                "inputs": {"ckpt_name": checkpoint},
            },
        }
        model_ref: list[Any] = ["1", 0]
        clip_ref: list[Any] = ["1", 1]
        vae_ref: list[Any] = ["1", 2]

        clean_lora = (lora_name or "").strip()
        if clean_lora and float(lora_weight) > 0.0:
            workflow["14"] = {
                "class_type": "LoraLoader",
                "inputs": {
                    "model": model_ref,
                    "clip": clip_ref,
                    "lora_name": clean_lora,
                    "strength_model": float(lora_weight),
                    "strength_clip": float(lora_weight),
                },
            }
            model_ref = ["14", 0]
            clip_ref = ["14", 1]

        workflow["2"] = {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": positive_prompt, "clip": clip_ref},
        }
        workflow["3"] = {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": negative_prompt, "clip": clip_ref},
        }
        workflow["4"] = {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": int(width), "height": int(height), "batch_size": 1},
        }

        pos_ref: list[Any] = ["2", 0]
        neg_ref: list[Any] = ["3", 0]
        ipa_node_ref: Optional[list[Any]] = None
        mode = (face_mode or "ipadapter_plus").strip().lower()

        if ref_image_name and float(ipadapter_weight) > 0.0 and mode != "none":
            workflow["10"] = {
                "class_type": "LoadImage",
                "inputs": {"image": ref_image_name},
            }
            if mode == "faceid_plus_v2":
                workflow["11"] = {
                    "class_type": "IPAdapterUnifiedLoaderFaceID",
                    "inputs": {
                        "model": model_ref,
                        "preset": "FACEID PLUS V2",
                        "lora_strength": 0.6,
                        "provider": "CPU",
                    },
                }
                workflow["12"] = {
                    "class_type": "IPAdapterFaceID",
                    "inputs": {
                        "model": ["11", 0],
                        "ipadapter": ["11", 1],
                        "image": ["10", 0],
                        "weight": float(ipadapter_weight),
                        "weight_faceidv2": min(1.5, float(ipadapter_weight) * 1.2),
                        "weight_type": "linear",
                        "combine_embeds": "concat",
                        "start_at": 0.0,
                        "end_at": 0.85,
                        "embeds_scaling": "V only",
                    },
                }
                model_ref = ["12", 0]
            elif mode == "instantid":
                workflow["11"] = {
                    "class_type": "InstantIDModelLoader",
                    "inputs": {"instantid_file": "ip-adapter.bin"},
                }
                workflow["15"] = {
                    "class_type": "ControlNetLoader",
                    "inputs": {"control_net_name": "control_instant_id_sdxl.safetensors"},
                }
                workflow["16"] = {
                    "class_type": "InstantIDFaceAnalysis",
                    "inputs": {"provider": "CPU"},
                }
                workflow["12"] = {
                    "class_type": "ApplyInstantID",
                    "inputs": {
                        "instantid": ["11", 0],
                        "insightface": ["16", 0],
                        "control_net": ["15", 0],
                        "image": ["10", 0],
                        "model": model_ref,
                        "positive": pos_ref,
                        "negative": neg_ref,
                        "weight": float(ipadapter_weight),
                        "start_at": 0.0,
                        "end_at": 0.85,
                    },
                }
                model_ref = ["12", 0]
                pos_ref = ["12", 1]
                neg_ref = ["12", 2]
            else:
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
                    "inputs": {"model": model_ref, "preset": "PLUS (high strength)"},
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
                ipa_node_ref = ["11", 1]

        extra_refs = [r for r in (extra_ref_names or []) if r and r != ref_image_name][:1]
        if extra_refs and float(ipadapter_weight) > 0.0:
            workflow["18"] = {
                "class_type": "LoadImage",
                "inputs": {"image": extra_refs[0]},
            }
            workflow["19"] = {
                "class_type": "PrepImageForClipVision",
                "inputs": {
                    "image": ["18", 0],
                    "interpolation": "LANCZOS",
                    "crop_position": "pad",
                    "sharpening": 0.0,
                },
            }
            if ipa_node_ref is None:
                workflow["20"] = {
                    "class_type": "IPAdapterUnifiedLoader",
                    "inputs": {"model": model_ref, "preset": "PLUS (high strength)"},
                }
                style_model_in: list[Any] = ["20", 0]
                style_ipa_in: list[Any] = ["20", 1]
            else:
                style_model_in = model_ref
                style_ipa_in = ipa_node_ref
            workflow["21"] = {
                "class_type": "IPAdapterAdvanced",
                "inputs": {
                    "model": style_model_in,
                    "ipadapter": style_ipa_in,
                    "image": ["19", 0],
                    "weight": max(0.25, min(0.80, float(ipadapter_weight) * 0.7)),
                    "weight_type": "ease in-out",
                    "combine_embeds": "concat",
                    "start_at": 0.25,
                    "end_at": 0.85,
                    "embeds_scaling": "K+V w/ C penalty",
                },
            }
            model_ref = ["21", 0]

        workflow["5"] = {
            "class_type": "KSampler",
            "inputs": {
                "model": model_ref,
                "positive": pos_ref,
                "negative": neg_ref,
                "latent_image": ["4", 0],
                "seed": int(seed),
                "steps": int(steps),
                "cfg": float(cfg),
                "sampler_name": sampler_name or "euler_ancestral",
                "scheduler": scheduler or "normal",
                "denoise": 1.0,
            },
        }
        workflow["6"] = {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["5", 0], "vae": vae_ref},
        }
        image_out_ref: list[Any] = ["6", 0]
        if enable_facedetailer:
            workflow["22"] = {
                "class_type": "UltralyticsDetectorProvider",
                "inputs": {"model_name": "bbox/face_yolov8m.pt"},
            }
            workflow["23"] = {
                "class_type": "FaceDetailer",
                "inputs": {
                    "image": ["6", 0],
                    "model": model_ref,
                    "clip": clip_ref,
                    "vae": vae_ref,
                    "positive": pos_ref,
                    "negative": neg_ref,
                    "bbox_detector": ["22", 0],
                    "guide_size": 384,
                    "guide_size_for": True,
                    "max_size": 768,
                    "seed": int(seed) + 1,
                    "steps": min(20, int(steps)),
                    "cfg": float(cfg),
                    "sampler_name": sampler_name or "euler_ancestral",
                    "scheduler": scheduler or "normal",
                    "denoise": 0.42,
                    "feather": 5,
                    "noise_mask": True,
                    "force_inpaint": True,
                    "bbox_threshold": 0.5,
                    "bbox_dilation": 10,
                    "bbox_crop_factor": 3.0,
                    "drop_size": 10,
                    "wildcard": "",
                    "cycle": 1,
                },
            }
            image_out_ref = ["23", 0]

        workflow["7"] = {
            "class_type": "SaveImage",
            "inputs": {"images": image_out_ref, "filename_prefix": "render_video"},
        }
        return workflow

    @staticmethod
    def _is_ipadapter_error(err_text: str) -> bool:
        low = (err_text or "").lower()
        return any(
            marker in low
            for marker in (
                "ipadapter",
                "clip_vision",
                "clipvision",
                "ip-adapter",
                "unifiedloader",
                "faceid",
                "instantid",
                "facedetailer",
                "ultralytics",
                "loraloader",
            )
        )

    def _interrupt_best_effort(self) -> None:
        try:
            self._session.post(f"{self.base_url}/interrupt", timeout=5)
        except Exception:
            pass

    def _free_memory_best_effort(self, unload_models: bool = False) -> bool:
        """Ask ComfyUI to purge execution caches (and optionally unload models) to prevent RAM OOM."""
        try:
            resp = self._session.post(
                f"{self.base_url}/free",
                json={"unload_models": bool(unload_models), "free_memory": True},
                timeout=5,
            )
            return resp.status_code == 200
        except Exception as exc:
            logger.debug("ComfyUI /free failed (ignored): %s", exc)
            return False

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
                        from app.services.comfyui_capability import format_comfyui_error

                        raise RuntimeError(
                            format_comfyui_error(status.get("messages"), context="ComfyUI")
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
        style_preset_id: str = "",
        face_mode_override: Optional[str] = None,
    ) -> str:
        eff_style = (
            style_preset_id or getattr(self.config, "default_style_preset", "donghua_3d") or ""
        ).strip()
        positive_prompt = _enhance_positive_prompt(prompt, style_preset_id=eff_style)
        if not positive_prompt:
            raise ValueError("Prompt vẽ ảnh không được để trống.")

        neg_prompt = _build_negative_prompt(negative_prompt, style_preset_id=eff_style)
        caps = self.probe_capabilities()
        low_vram = bool(caps.reachable and 0.0 < caps.vram_gb < 6.0)
        width, height = _sdxl_aspect_to_size(aspect_ratio, low_vram=low_vram)
        chosen_seed = int(seed) if seed is not None else _stable_seed(positive_prompt)

        steps = max(10, min(60, int(getattr(self.config, "comfyui_steps", 24) or 24)))
        cfg = max(1.0, min(15.0, float(getattr(self.config, "comfyui_cfg", 6.5) or 6.5)))

        pref_face_mode = (
            face_mode_override
            or getattr(self.config, "comfyui_face_mode", "auto")
            or "auto"
        )
        face_mode = caps.recommended_face_mode(pref_face_mode) if caps.reachable else (
            "ipadapter_plus" if pref_face_mode == "auto" else pref_face_mode
        )
        default_weight = (
            float(getattr(self.config, "comfyui_face_weight", 0.70))
            if face_mode in ("faceid_plus_v2", "instantid")
            else float(getattr(self.config, "comfyui_ipadapter_weight", 0.50))
        )
        ipa_weight = (
            float(ipadapter_weight_override)
            if ipadapter_weight_override is not None
            else default_weight
        )
        ipa_weight = max(0.0, min(1.5, ipa_weight))

        try:
            checkpoints = caps.checkpoints or self.list_checkpoints(timeout=12)
        except requests.exceptions.RequestException as exc:
            raise RuntimeError(
                f"Không thể kết nối ComfyUI tại {self.base_url}. "
                "Hãy bật ComfyUI local hoặc Google Colab tunnel rồi thử lại.\n"
                f"Chi tiết: {exc}"
            ) from exc

        checkpoint = self.pick_checkpoint(checkpoints, style_preset_id=eff_style)
        if not checkpoint:
            raise RuntimeError(
                f"ComfyUI tại {self.base_url} chưa có checkpoint nào trong models/checkpoints/."
            )

        lora_name = (getattr(self.config, "comfyui_lora_name", "") or "").strip()
        if lora_name and caps.loras and lora_name not in caps.loras:
            logger.warning("Configured LoRA '%s' not found on ComfyUI; skipping.", lora_name)
            lora_name = ""
        lora_weight = max(0.0, min(1.5, float(getattr(self.config, "comfyui_lora_weight", 0.75))))

        enable_fd = bool(getattr(self.config, "comfyui_enable_facedetailer", False))
        if low_vram and enable_fd:
            enable_fd = False
            if on_progress:
                on_progress("GPU <6GB VRAM: tự tắt FaceDetailer & giảm size nhẹ để tránh tràn VRAM...")
        elif enable_fd and caps.reachable and not caps.has_facedetailer:
            enable_fd = False

        valid_refs: list[Path] = []
        seen_paths: set[str] = set()
        for raw_p in reference_images or []:
            if not raw_p:
                continue
            p = Path(raw_p)
            if p.is_file():
                resolved = str(p.resolve())
                if resolved not in seen_paths:
                    seen_paths.add(resolved)
                    valid_refs.append(p)

        ref_image_name: Optional[str] = None
        extra_ref_names: list[str] = []
        can_use_refs = bool(
            valid_refs
            and ipa_weight > 0.0
            and face_mode != "none"
            and (caps.has_ipadapter_plus or caps.has_ipadapter_faceid or caps.has_instantid or self.has_ipadapter(timeout=8))
        )
        if can_use_refs:
            if on_progress:
                on_progress(f"Đang tải ảnh tham chiếu ({face_mode}) lên ComfyUI...")
            try:
                ref_image_name = self._upload_reference_image(valid_refs[0])
                if not low_vram and len(valid_refs) > 1 and (caps.has_ipadapter_plus or self.has_ipadapter(timeout=5)):
                    extra_ref_names.append(self._upload_reference_image(valid_refs[1]))
            except Exception as exc:
                logger.warning("Failed uploading reference image to ComfyUI, using txt2img: %s", exc)
                ref_image_name = None
                extra_ref_names = []

        sampler = "dpmpp_2m" if eff_style in _REALISTIC_PRESETS else "euler_ancestral"
        scheduler = "karras" if eff_style in _REALISTIC_PRESETS else "normal"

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
            lora_name=lora_name,
            lora_weight=lora_weight,
            face_mode=face_mode,
            extra_ref_names=extra_ref_names,
            enable_facedetailer=enable_fd,
            sampler_name=sampler,
            scheduler=scheduler,
        )

        from app.services.comfyui_capability import is_comfyui_oom_error

        try:
            return self._execute_workflow(
                workflow=workflow,
                output_path=output_path,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
        except Exception as exc:
            if cancel_event and cancel_event.is_set():
                raise
            active_exc: Exception = exc
            if is_comfyui_oom_error(str(active_exc)):
                logger.warning("ComfyUI OOM detected; purging server memory and retrying once: %s", active_exc)
                if on_progress:
                    on_progress("Thiếu RAM/VRAM: đang dọn bộ nhớ ComfyUI và thử lại...")
                self._free_memory_best_effort(unload_models=True)
                if cancel_event is not None:
                    if cancel_event.wait(0.5):
                        raise RuntimeError("Đã hủy vẽ ảnh ComfyUI.") from active_exc
                else:
                    time.sleep(0.5)
                try:
                    return self._execute_workflow(
                        workflow=workflow,
                        output_path=output_path,
                        cancel_event=cancel_event,
                        on_progress=on_progress,
                    )
                except Exception as retry_exc:
                    if cancel_event and cancel_event.is_set():
                        raise
                    active_exc = retry_exc

            can_fallback = bool(
                (ref_image_name or lora_name or enable_fd)
                and (
                    self._is_ipadapter_error(str(active_exc))
                    or is_comfyui_oom_error(str(active_exc))
                )
            )
            if can_fallback:
                logger.warning(
                    "Advanced ComfyUI node failed or OOM (%s); falling back to clean txt2img.",
                    active_exc,
                )
                if is_comfyui_oom_error(str(active_exc)):
                    self._free_memory_best_effort(unload_models=True)
                if on_progress:
                    msg = (
                        "Bộ nhớ quá tải với IP-Adapter/LoRA: tự chuyển sang txt2img nhẹ hơn..."
                        if is_comfyui_oom_error(str(active_exc))
                        else "Thiếu node/model nâng cao trên ComfyUI, tự lùi về txt2img an toàn..."
                    )
                    on_progress(msg)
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
                    sampler_name=sampler,
                    scheduler=scheduler,
                )
                return self._execute_workflow(
                    workflow=fallback_wf,
                    output_path=output_path,
                    cancel_event=cancel_event,
                    on_progress=on_progress,
                )
            raise active_exc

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
            if idx > 0:
                self._free_memory_best_effort(unload_models=False)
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
                style_preset_id=style_preset_id,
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
            if idx > 0:
                self._free_memory_best_effort(unload_models=False)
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
                style_preset_id=style_preset_id,
            )
            saved_paths.append(saved)
            if idx == 0 and not anchor_ref:
                anchor_ref = saved

        return saved_paths
