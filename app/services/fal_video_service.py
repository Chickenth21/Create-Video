"""fal.ai Cloud Queue API client for Kling / Wan video generation (pure HTTP requests)."""

from __future__ import annotations

import base64
import logging
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

import requests
from PIL import Image

from app.config import AppConfig, get_effective_fal_api_key
from app.models import VideoMode, VideoTask
from app.services.gemini_video_service import TaskCancelledError

logger = logging.getLogger(__name__)

_FAL_QUEUE_BASE = "https://queue.fal.run"


def _image_to_data_url(image_path: str) -> str:
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy ảnh đầu vào: {image_path}")
    buf = BytesIO()
    with Image.open(path) as img:
        img.convert("RGB").save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _media_to_data_url(media_path: str, mime: str) -> str:
    path = Path(media_path)
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy tệp đầu vào: {media_path}")
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


class FalVideoService:
    """REST queue client for queue.fal.run (Kling v2.1, Wan I2V, Start-End)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "GeminiVideoStudio/1.0"})

    def _headers(self) -> dict[str, str]:
        key = get_effective_fal_api_key(self.config)
        if not key:
            raise ValueError("Chưa có fal.ai API Key (Cài đặt hoặc biến FAL_KEY).")
        return {
            "Authorization": f"Key {key}",
            "Content-Type": "application/json",
            "User-Agent": "GeminiVideoStudio/1.0",
        }

    def run_queue_job(
        self,
        model_id: str,
        payload: dict[str, Any],
        on_progress: Callable[[str], None],
        cancel_event: threading.Event,
        timeout_sec: float = 900.0,
    ) -> dict[str, Any]:
        """Submit job to queue.fal.run, poll until COMPLETED, and return response JSON."""
        clean_model = model_id.strip().strip("/")
        submit_url = f"{_FAL_QUEUE_BASE}/{clean_model}"
        headers = self._headers()

        on_progress(f"Đang gửi tác vụ tới fal.ai ({clean_model})...")
        resp = self._session.post(submit_url, json=payload, headers=headers, timeout=45)
        if resp.status_code in (401, 403):
            raise RuntimeError("fal.ai API Key không hợp lệ hoặc hết quyền (HTTP 401/403).")
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"fal.ai từ chối tác vụ (HTTP {resp.status_code}): {resp.text[:300]}")

        submit_data = resp.json()
        if isinstance(submit_data, dict) and "video" in submit_data and isinstance(submit_data["video"], dict):
            return submit_data

        request_id = str(submit_data.get("request_id") or "").strip()
        status_url = str(
            submit_data.get("status_url")
            or f"{_FAL_QUEUE_BASE}/{clean_model}/requests/{request_id}/status"
        )
        response_url = str(
            submit_data.get("response_url")
            or f"{_FAL_QUEUE_BASE}/{clean_model}/requests/{request_id}"
        )

        start_ts = time.monotonic()
        poll_sec = max(2.0, min(15.0, float(getattr(self.config, "poll_interval", 5) or 5)))
        transient_errs = 0

        while (time.monotonic() - start_ts) < timeout_sec:
            if cancel_event.is_set():
                raise TaskCancelledError("Đã hủy tác vụ fal.ai.")

            elapsed = int(time.monotonic() - start_ts)
            try:
                sresp = self._session.get(status_url, headers=headers, timeout=20)
                transient_errs = 0
            except requests.exceptions.RequestException as exc:
                transient_errs += 1
                if transient_errs >= 5:
                    raise RuntimeError(f"Mất kết nối tới fal.ai queue: {exc}") from exc
                cancel_event.wait(min(3.0, poll_sec))
                continue

            if sresp.status_code in (401, 403):
                raise RuntimeError("fal.ai API Key bị từ chối khi kiểm tra tiến độ.")
            if sresp.status_code == 200:
                sjson = sresp.json()
                state = str(sjson.get("status") or "").upper()
                if state == "COMPLETED":
                    rresp = self._session.get(response_url, headers=headers, timeout=45)
                    if rresp.status_code != 200:
                        raise RuntimeError(
                            f"Không tải được kết quả fal.ai (HTTP {rresp.status_code}): {rresp.text[:250]}"
                        )
                    return rresp.json()
                if state in ("FAILED", "ERROR", "CANCELLED"):
                    raise RuntimeError(f"fal.ai xử lý thất bại: {sjson.get('error') or sjson}")
                on_progress(f"fal.ai ({clean_model.split('/')[-1]}) đang xử lý — {elapsed}s...")

            if cancel_event.wait(poll_sec):
                raise TaskCancelledError("Đã hủy tác vụ fal.ai.")

        raise RuntimeError(f"fal.ai quá thời gian chờ ({int(timeout_sec)}s).")

    def generate_video(
        self,
        task: VideoTask,
        output_dir: Path,
        on_progress: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> tuple[str, str]:
        """Execute Kling/Wan video generation on fal.ai and save MP4 locally."""
        if task.mode in (VideoMode.VIDEO_EDIT, VideoMode.CHARACTER_SYNC):
            raise ValueError(
                f"Engine fal.ai không hỗ trợ chế độ '{task.mode.label_vi}'. "
                "Vui lòng chuyển sang Gemini Interactions / Veo."
            )
        eng = (task.engine or "").strip().lower()
        if task.model and task.model.startswith("fal-ai/"):
            model_id = task.model.strip()
        elif task.mode == VideoMode.START_END_FRAME:
            model_id = (
                getattr(self.config, "fal_start_end_model", "")
                or "fal-ai/kling-video/v1.6/pro/image-to-video"
            ).strip()
        elif eng == "fal_wan":
            model_id = "fal-ai/wan-i2v"
        else:
            model_id = (
                getattr(self.config, "fal_video_model", "")
                or "fal-ai/kling-video/v2.1/standard/image-to-video"
            ).strip()

        dur = "10" if int(task.duration_seconds or 5) >= 8 else "5"
        payload: dict[str, Any] = {
            "prompt": (task.prompt or "Smooth cinematic motion").strip(),
            "aspect_ratio": task.aspect_ratio or "9:16",
            "duration": dur,
        }
        if task.negative_prompt.strip():
            payload["negative_prompt"] = task.negative_prompt.strip()

        if task.mode == VideoMode.START_END_FRAME and task.start_image and task.end_image:
            payload["image_url"] = _image_to_data_url(task.start_image)
            payload["tail_image_url"] = _image_to_data_url(task.end_image)
        elif task.start_image:
            payload["image_url"] = _image_to_data_url(task.start_image)
        elif task.mode == VideoMode.TEXT_TO_VIDEO and "image-to-video" in model_id:
            model_id = "fal-ai/kling-video/v2.1/standard/text-to-video"

        result = self.run_queue_job(model_id, payload, on_progress, cancel_event)
        video_info = result.get("video") if isinstance(result, dict) else None
        video_url = str(video_info.get("url") or "") if isinstance(video_info, dict) else ""
        if not video_url:
            raise RuntimeError(f"fal.ai không trả về URL video hợp lệ: {result}")

        on_progress("Đang tải video fal.ai về máy...")
        dl = self._session.get(video_url, timeout=180)
        if dl.status_code != 200 or not dl.content:
            raise RuntimeError(f"Tải video từ fal.ai thất bại (HTTP {dl.status_code}).")

        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out_path = output_dir / f"{task.mode.value}_{task.id}_{stamp}.mp4"
        out_path.write_bytes(dl.content)
        return str(out_path), str(result.get("request_id") or "")
