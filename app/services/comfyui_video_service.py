"""ComfyUI Wan 2.1 / Wan 2.2 local & remote Cloud video generation and RIFE interpolation service."""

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

from app.config import AppConfig, get_effective_comfyui_video_url
from app.models import VideoMode, VideoTask
from app.services.comfyui_capability import ComfyUICapabilityService, format_comfyui_error
from app.services.gemini_video_service import TaskCancelledError

logger = logging.getLogger(__name__)


def _stable_seed(seed_key: str) -> int:
    digest = hashlib.sha256((seed_key or "wan_seed").encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _wan_dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    """Return Wan2.1/2.2-friendly (width, height) multiples of 16."""
    ratio = (aspect_ratio or "16:9").strip()
    is_hd = (resolution or "480p").strip().lower() in ("720p", "1080p")
    if ratio == "9:16":
        return (720, 1280) if is_hd else (480, 832)
    if ratio == "1:1":
        return (768, 768) if is_hd else (640, 640)
    if ratio == "3:4":
        return (720, 960) if is_hd else (528, 704)
    if ratio == "4:3":
        return (960, 720) if is_hd else (704, 528)
    return (1280, 720) if is_hd else (832, 480)


class ComfyUIVideoService:
    """Video generation & RIFE upscaling via ComfyUI API (Local / Colab / RunPod GPU)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._client_id = uuid.uuid4().hex
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "GeminiVideoStudio/1.0"})
        self._upload_cache: dict[tuple[str, str, int, int], str] = {}

    @property
    def base_url(self) -> str:
        return get_effective_comfyui_video_url(self.config)

    def test_connection(self) -> tuple[bool, str]:
        """Probe ComfyUI video endpoint for Wan I2V / FLF2V / RIFE readiness."""
        caps = ComfyUICapabilityService.probe(self.base_url, timeout=10, force_refresh=True)
        if not caps.reachable:
            return False, (
                f"Không kết nối được ComfyUI Video tại {self.base_url}.\n"
                "Hãy dán URL RunPod/Colab ComfyUI hoặc bật ComfyUI local."
            )
        wan_msg = (
            "✅ Sẵn sàng Wan2.1/2.2 I2V"
            if caps.has_wan_i2v
            else "⚠️ Chưa thấy node WanImageToVideo / VHS_VideoCombine trên server"
        )
        flf_msg = "✅ Hỗ trợ First-Last Frame" if caps.has_wan_flf2v else "⚠️ Chưa thấy WanFirstLastFrameToVideo"
        rife_msg = "✅ Hỗ trợ RIFE 60fps" if caps.has_rife else "ℹ️ Chưa thấy RIFE VFI (sẽ dùng FFmpeg minterpolate)"
        return caps.has_wan_i2v, (
            f"Đã kết nối {self.base_url}\n"
            f"• {caps.summary_vi()}\n"
            f"• {wan_msg}\n• {flf_msg}\n• {rife_msg}"
        )

    def _upload_image(self, image_path: Path) -> str:
        resolved = image_path.resolve()
        st = resolved.stat()
        cache_key = (self.base_url, str(resolved), st.st_mtime_ns, st.st_size)
        cached = self._upload_cache.get(cache_key)
        if cached:
            return cached

        unique_name = f"vidref_{uuid.uuid4().hex[:10]}.png"
        buf = BytesIO()
        with Image.open(resolved) as img:
            img.convert("RGB").save(buf, format="PNG")
        buf.seek(0)
        resp = self._session.post(
            f"{self.base_url}/upload/image",
            files={"image": (unique_name, buf.getvalue(), "image/png")},
            data={"overwrite": "true"},
            timeout=45,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Upload ảnh lên ComfyUI thất bại (HTTP {resp.status_code}): {resp.text[:250]}")
        payload = resp.json()
        name = str(payload.get("name") or unique_name)
        subfolder = str(payload.get("subfolder") or "").strip("/")
        remote = f"{subfolder}/{name}" if subfolder else name
        self._upload_cache[cache_key] = remote
        return remote

    def _upload_file_raw(self, file_path: Path, prefix: str = "media") -> str:
        resolved = file_path.resolve()
        ext = resolved.suffix.lower() or ".mp4"
        unique_name = f"{prefix}_{uuid.uuid4().hex[:10]}{ext}"
        mime = "video/mp4" if ext == ".mp4" else "application/octet-stream"
        with resolved.open("rb") as f:
            resp = self._session.post(
                f"{self.base_url}/upload/image",
                files={"image": (unique_name, f, mime)},
                data={"overwrite": "true"},
                timeout=120,
            )
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Upload file '{resolved.name}' lên ComfyUI thất bại (HTTP {resp.status_code}).")
        payload = resp.json()
        name = str(payload.get("name") or unique_name)
        subfolder = str(payload.get("subfolder") or "").strip("/")
        return f"{subfolder}/{name}" if subfolder else name

    def _interrupt_best_effort(self) -> None:
        try:
            self._session.post(f"{self.base_url}/interrupt", timeout=5)
        except Exception:
            pass

    def _execute_video_workflow(
        self,
        workflow: dict[str, Any],
        output_path: Path,
        on_progress: Callable[[str], None],
        cancel_event: threading.Event,
        timeout_sec: float = 1200.0,
    ) -> str:
        on_progress(f"Đang gửi workflow ComfyUI Video tới {self.base_url}...")
        resp = self._session.post(
            f"{self.base_url}/prompt",
            json={"prompt": workflow, "client_id": self._client_id},
            timeout=45,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"ComfyUI Video từ chối workflow (HTTP {resp.status_code}): {resp.text[:350]}"
            )
        qdata = resp.json()
        if qdata.get("node_errors"):
            raise RuntimeError(f"ComfyUI Video node_errors: {qdata['node_errors']}")
        prompt_id = str(qdata.get("prompt_id") or "").strip()
        if not prompt_id:
            raise RuntimeError(f"ComfyUI không trả về prompt_id: {qdata}")

        deadline = time.monotonic() + timeout_sec
        start_ts = time.monotonic()
        consecutive_errs = 0
        poll_sec = max(2.0, min(15.0, float(getattr(self.config, "poll_interval", 5) or 5)))

        while time.monotonic() < deadline:
            if cancel_event.is_set():
                self._interrupt_best_effort()
                raise TaskCancelledError("Đã hủy tác vụ ComfyUI Video.")

            elapsed = int(time.monotonic() - start_ts)
            on_progress(f"ComfyUI Video đang render ({elapsed}s)...")
            try:
                hresp = self._session.get(f"{self.base_url}/history/{prompt_id}", timeout=20)
                consecutive_errs = 0
            except requests.exceptions.RequestException as exc:
                consecutive_errs += 1
                if consecutive_errs >= 6:
                    raise RuntimeError(f"Mất kết nối tới ComfyUI Video: {exc}") from exc
                cancel_event.wait(min(3.0, poll_sec))
                continue

            if hresp.status_code == 200:
                hjson = hresp.json()
                entry = hjson.get(prompt_id) if isinstance(hjson, dict) else None
                if isinstance(entry, dict):
                    status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
                    if str(status.get("status_str") or "") == "error":
                        raise RuntimeError(
                            format_comfyui_error(status.get("messages"), context="ComfyUI Video")
                        )

                    outputs = entry.get("outputs") if isinstance(entry.get("outputs"), dict) else {}
                    for node_out in outputs.values():
                        if not isinstance(node_out, dict):
                            continue
                        media_items = (
                            node_out.get("gifs")
                            or node_out.get("videos")
                            or node_out.get("images")
                        )
                        if isinstance(media_items, list) and media_items:
                            info = media_items[0]
                            on_progress("Đang tải video từ ComfyUI về máy...")
                            vresp = self._session.get(
                                f"{self.base_url}/view",
                                params={
                                    "filename": info.get("filename", ""),
                                    "subfolder": info.get("subfolder", ""),
                                    "type": info.get("type", "output"),
                                },
                                timeout=180,
                            )
                            if vresp.status_code != 200 or not vresp.content:
                                raise RuntimeError(
                                    f"Tải video ComfyUI thất bại (HTTP {vresp.status_code})."
                                )
                            output_path.parent.mkdir(parents=True, exist_ok=True)
                            output_path.write_bytes(vresp.content)
                            return str(output_path)

                    if status.get("completed"):
                        raise RuntimeError("ComfyUI Video hoàn tất nhưng không có file video đầu ra.")

            if cancel_event.wait(poll_sec):
                self._interrupt_best_effort()
                raise TaskCancelledError("Đã hủy tác vụ ComfyUI Video.")

        self._interrupt_best_effort()
        raise RuntimeError(f"ComfyUI Video quá thời gian chờ ({int(timeout_sec)}s).")

    @staticmethod
    def build_i2v_workflow(
        start_image_name: str,
        prompt: str,
        negative_prompt: str,
        width: int,
        height: int,
        length_frames: int,
        steps: int,
        cfg: float,
        shift: float,
        seed: int,
        model_name: str,
        preset: str = "wan21_i2v",
        fps: int = 16,
    ) -> dict[str, Any]:
        """Build Wan 2.1 / Wan 2.2 Image-to-Video ComfyUI API graph."""
        wf: dict[str, Any] = {
            "1": {
                "class_type": "UNETLoader",
                "inputs": {"unet_name": model_name, "weight_dtype": "fp8_e4m3fn"},
            },
            "2": {
                "class_type": "CLIPLoader",
                "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan"},
            },
            "3": {
                "class_type": "VAELoader",
                "inputs": {"vae_name": "wan_2.1_vae.safetensors"},
            },
            "4": {
                "class_type": "ModelSamplingSD3",
                "inputs": {"model": ["1", 0], "shift": float(shift)},
            },
            "5": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": prompt, "clip": ["2", 0]},
            },
            "6": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": negative_prompt, "clip": ["2", 0]},
            },
            "7": {
                "class_type": "LoadImage",
                "inputs": {"image": start_image_name},
            },
        }
        wan_inputs: dict[str, Any] = {
            "positive": ["5", 0],
            "negative": ["6", 0],
            "vae": ["3", 0],
            "start_image": ["7", 0],
            "width": int(width),
            "height": int(height),
            "length": int(length_frames),
            "batch_size": 1,
        }
        if (preset or "wan21_i2v").strip().lower() != "wan22_i2v":
            wf["8"] = {
                "class_type": "CLIPVisionLoader",
                "inputs": {"clip_name": "clip_vision_h.safetensors"},
            }
            wf["9"] = {
                "class_type": "CLIPVisionEncode",
                "inputs": {"clip_vision": ["8", 0], "image": ["7", 0], "crop": "center"},
            }
            wan_inputs["clip_vision_output"] = ["9", 0]

        wf["10"] = {"class_type": "WanImageToVideo", "inputs": wan_inputs}
        wf["11"] = {
            "class_type": "KSampler",
            "inputs": {
                "model": ["4", 0],
                "positive": ["10", 0],
                "negative": ["10", 1],
                "latent_image": ["10", 2],
                "seed": int(seed),
                "steps": int(steps),
                "cfg": float(cfg),
                "sampler_name": "uni_pc",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        }
        wf["12"] = {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["11", 0], "vae": ["3", 0]},
        }
        wf["13"] = {
            "class_type": "VHS_VideoCombine",
            "inputs": {
                "images": ["12", 0],
                "frame_rate": int(fps),
                "loop_count": 0,
                "filename_prefix": "wan_i2v",
                "format": "video/h264-mp4",
                "pingpong": False,
                "save_output": True,
            },
        }
        return wf

    @staticmethod
    def build_flf2v_workflow(
        start_image_name: str,
        end_image_name: str,
        prompt: str,
        negative_prompt: str,
        width: int,
        height: int,
        length_frames: int,
        steps: int,
        cfg: float,
        shift: float,
        seed: int,
        model_name: str,
        fps: int = 16,
    ) -> dict[str, Any]:
        """Build Wan First-Last Frame interpolation workflow."""
        wf = ComfyUIVideoService.build_i2v_workflow(
            start_image_name=start_image_name,
            prompt=prompt,
            negative_prompt=negative_prompt,
            width=width,
            height=height,
            length_frames=length_frames,
            steps=steps,
            cfg=cfg,
            shift=shift,
            seed=seed,
            model_name=model_name,
            preset="wan21_i2v",
            fps=fps,
        )
        wf["14"] = {"class_type": "LoadImage", "inputs": {"image": end_image_name}}
        wf["10"] = {
            "class_type": "WanFirstLastFrameToVideo",
            "inputs": {
                "positive": ["5", 0],
                "negative": ["6", 0],
                "vae": ["3", 0],
                "start_image": ["7", 0],
                "end_image": ["14", 0],
                "clip_vision_start_image": ["9", 0],
                "width": int(width),
                "height": int(height),
                "length": int(length_frames),
                "batch_size": 1,
            },
        }
        return wf

    @staticmethod
    def build_t2v_workflow(
        prompt: str,
        negative_prompt: str,
        width: int,
        height: int,
        length_frames: int,
        steps: int,
        cfg: float,
        shift: float,
        seed: int,
        model_name: str,
        fps: int = 16,
    ) -> dict[str, Any]:
        """Build Wan Text-to-Video workflow."""
        return {
            "1": {
                "class_type": "UNETLoader",
                "inputs": {"unet_name": model_name, "weight_dtype": "fp8_e4m3fn"},
            },
            "2": {
                "class_type": "CLIPLoader",
                "inputs": {"clip_name": "umt5_xxl_fp8_e4m3fn_scaled.safetensors", "type": "wan"},
            },
            "3": {
                "class_type": "VAELoader",
                "inputs": {"vae_name": "wan_2.1_vae.safetensors"},
            },
            "4": {
                "class_type": "ModelSamplingSD3",
                "inputs": {"model": ["1", 0], "shift": float(shift)},
            },
            "5": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": negative_prompt, "clip": ["2", 0]}},
            "10": {
                "class_type": "EmptyHunyuanLatentVideo",
                "inputs": {
                    "width": int(width),
                    "height": int(height),
                    "length": int(length_frames),
                    "batch_size": 1,
                },
            },
            "11": {
                "class_type": "KSampler",
                "inputs": {
                    "model": ["4", 0],
                    "positive": ["5", 0],
                    "negative": ["6", 0],
                    "latent_image": ["10", 0],
                    "seed": int(seed),
                    "steps": int(steps),
                    "cfg": float(cfg),
                    "sampler_name": "uni_pc",
                    "scheduler": "simple",
                    "denoise": 1.0,
                },
            },
            "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["3", 0]}},
            "13": {
                "class_type": "VHS_VideoCombine",
                "inputs": {
                    "images": ["12", 0],
                    "frame_rate": int(fps),
                    "loop_count": 0,
                    "filename_prefix": "wan_t2v",
                    "format": "video/h264-mp4",
                    "pingpong": False,
                    "save_output": True,
                },
            },
        }

    def upscale_rife(
        self,
        video_path: Path,
        output_path: Path,
        target_fps: int = 60,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Interpolate video frames on ComfyUI server via RIFE VFI."""
        ev = cancel_event or threading.Event()
        prog = on_progress or (lambda _m: None)
        remote_vid = self._upload_file_raw(video_path, prefix="rife_in")
        wf: dict[str, Any] = {
            "1": {
                "class_type": "VHS_LoadVideo",
                "inputs": {
                    "video": remote_vid,
                    "force_rate": 0,
                    "force_size": "Disabled",
                    "custom_width": 0,
                    "custom_height": 0,
                    "frame_load_cap": 0,
                    "skip_first_frames": 0,
                    "select_every_nth": 1,
                },
            },
            "2": {
                "class_type": "RIFE VFI",
                "inputs": {
                    "ckpt_name": "rife47.pth",
                    "frames": ["1", 0],
                    "clear_cache_after_n_frames": 10,
                    "multiplier": 2 if target_fps <= 60 else 4,
                    "fast_mode": True,
                    "ensemble": True,
                    "scale_factor": 1.0,
                },
            },
            "3": {
                "class_type": "VHS_VideoCombine",
                "inputs": {
                    "images": ["2", 0],
                    "frame_rate": int(target_fps),
                    "loop_count": 0,
                    "filename_prefix": "rife_out",
                    "format": "video/h264-mp4",
                    "pingpong": False,
                    "save_output": True,
                },
            },
        }
        return self._execute_video_workflow(wf, output_path, prog, ev, timeout_sec=600.0)

    def generate_video(
        self,
        task: VideoTask,
        output_dir: Path,
        on_progress: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> tuple[str, str]:
        """Generate video clip via ComfyUI Wan 2.1/2.2 and return (saved_path, '')."""
        if task.mode in (VideoMode.VIDEO_EDIT, VideoMode.CHARACTER_SYNC):
            raise ValueError(
                f"Engine ComfyUI Wan không hỗ trợ chế độ '{task.mode.label_vi}'. "
                "Vui lòng chuyển sang Gemini Interactions / Veo hoặc dùng Keyframe trước."
            )
        caps = ComfyUICapabilityService.probe(self.base_url, timeout=10)
        if not caps.reachable:
            raise RuntimeError(
                f"Không kết nối được ComfyUI Video tại {self.base_url}. "
                "Vui lòng bật ComfyUI Server hoặc dán URL Cloud mới trong Cài đặt."
            )
        if not caps.has_wan_i2v:
            raise RuntimeError(
                f"ComfyUI tại {self.base_url} chưa cài node WanImageToVideo / VideoHelperSuite (VHS_VideoCombine)."
            )

        width, height = _wan_dimensions(task.aspect_ratio, task.resolution)
        dur = max(3, min(10, int(task.duration_seconds or 5)))
        fps = 16
        # Wan expects length = 4k + 1
        length_frames = max(49, ((dur * fps) // 4) * 4 + 1)
        steps = max(4, min(60, int(getattr(self.config, "comfyui_wan_steps", 20) or 20)))
        cfg_val = max(1.0, min(15.0, float(getattr(self.config, "comfyui_wan_cfg", 6.0) or 6.0)))
        shift_val = max(1.0, min(20.0, float(getattr(self.config, "comfyui_wan_shift", 8.0) or 8.0)))
        model_name = (
            getattr(self.config, "comfyui_wan_model", "")
            or "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors"
        ).strip()
        preset = (getattr(self.config, "comfyui_wan_preset", "wan21_i2v") or "wan21_i2v").strip()
        prompt = (task.prompt or "Smooth cinematic motion").strip()
        neg = (task.negative_prompt or "low quality, blurry, jitter, static freeze, watermark").strip()
        seed = _stable_seed(f"{task.id}:{prompt}")

        if task.mode == VideoMode.START_END_FRAME and task.start_image and task.end_image:
            on_progress("Đang tải cặp ảnh Khung đầu/cuối lên ComfyUI...")
            s_ref = self._upload_image(Path(task.start_image))
            e_ref = self._upload_image(Path(task.end_image))
            if caps.has_wan_flf2v:
                wf = self.build_flf2v_workflow(
                    s_ref, e_ref, prompt, neg, width, height, length_frames, steps, cfg_val, shift_val, seed, model_name, fps
                )
            else:
                wf = self.build_i2v_workflow(
                    s_ref, prompt, neg, width, height, length_frames, steps, cfg_val, shift_val, seed, model_name, preset, fps
                )
        elif task.start_image and Path(task.start_image).is_file():
            on_progress("Đang tải ảnh Keyframe lên ComfyUI Wan...")
            s_ref = self._upload_image(Path(task.start_image))
            wf = self.build_i2v_workflow(
                s_ref, prompt, neg, width, height, length_frames, steps, cfg_val, shift_val, seed, model_name, preset, fps
            )
        else:
            wf = self.build_t2v_workflow(
                prompt, neg, width, height, length_frames, steps, cfg_val, shift_val, seed, model_name, fps
            )

        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out_path = output_dir / f"{task.mode.value}_{task.id}_{stamp}.mp4"
        saved = self._execute_video_workflow(wf, out_path, on_progress, cancel_event)
        return saved, ""
