"""Google Gemini API client for video generation, editing, and prompt enhancement."""

from __future__ import annotations

import base64
import logging
import mimetypes
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from google import genai
from google.genai import types

from app.config import AppConfig, get_effective_api_key
from app.models import VideoMode, VideoTask

logger = logging.getLogger(__name__)

DEFAULT_VIDEO_MODELS = [
    "gemini-omni-1.2-flash",
    "gemini-omni-1.1-flash",
    "gemini-omni-flash-preview",
    "veo-3.1-generate-001",
    "veo-3.1-fast-generate-001",
]


class TaskCancelledError(Exception):
    """Raised when a running generation task is cancelled by the user."""


def _detect_mime_type(image_path: str) -> str:
    """Detect image MIME type from file extension with JPEG fallback."""
    mime, _ = mimetypes.guess_type(image_path)
    if mime and mime.startswith("image/"):
        return mime
    suffix = Path(image_path).suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix == ".webp":
        return "image/webp"
    return "image/jpeg"


def _read_image_bytes(image_path: str) -> tuple[bytes, str]:
    """Read image bytes and detect MIME type."""
    cleaned = (image_path or "").strip()
    if not cleaned:
        raise FileNotFoundError("Đường dẫn ảnh đầu vào đang trống.")
    path = Path(cleaned)
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy ảnh đầu vào: {image_path}")
    return path.read_bytes(), _detect_mime_type(cleaned)


def _extract_file_name(uri: str) -> str:
    """Extract Gemini file ID from a URI or resource name."""
    cleaned = uri.strip().split("?")[0].rstrip("/")
    if "/files/" in cleaned:
        return "files/" + cleaned.split("/files/")[-1]
    if cleaned.startswith("files/"):
        return cleaned
    return f"files/{cleaned.split('/')[-1]}"


class GeminiVideoService:
    """Wrapper around google-genai SDK for Interactions (Omni) and Veo APIs."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def _create_client(self, timeout_ms: Optional[int] = None) -> genai.Client:
        api_key = get_effective_api_key(self.config)
        if not api_key:
            raise ValueError(
                "Chưa có Gemini API Key. Vui lòng vào tab Cài đặt để nhập API Key."
            )
        opts_kwargs: dict[str, Any] = {"api_version": "v1beta"}
        if timeout_ms is not None:
            opts_kwargs["timeout"] = timeout_ms
            opts_kwargs["retry_options"] = types.HttpRetryOptions(attempts=1)
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(**opts_kwargs),
        )

    def test_connection(self) -> tuple[bool, str]:
        """Verify API key validity by listing available models."""
        try:
            client = self._create_client()
            models = []
            for model in client.models.list():
                name = getattr(model, "name", "")
                if name:
                    models.append(name.replace("models/", ""))
                if len(models) >= 5:
                    break
            if models:
                return True, f"Kết nối thành công! Phát hiện model: {', '.join(models[:3])}..."
            return True, "Kết nối API thành công!"
        except Exception as exc:
            return False, f"Lỗi kết nối Gemini API: {exc}"

    def list_video_models(self) -> list[str]:
        """List available video-capable Gemini/Veo models from API."""
        try:
            client = self._create_client()
            found: list[str] = []
            for model in client.models.list():
                name = (getattr(model, "name", "") or "").replace("models/", "")
                lower = name.lower()
                if any(token in lower for token in ("omni", "veo", "video")):
                    if name not in found:
                        found.append(name)
            for fallback in DEFAULT_VIDEO_MODELS:
                if fallback not in found:
                    found.append(fallback)
            return found
        except Exception as exc:
            logger.warning("Failed to list video models: %s", exc)
            return list(DEFAULT_VIDEO_MODELS)

    def enhance_prompt(self, raw_prompt: str, extra_context: str = "") -> str:
        """Use Gemini text model to expand a short prompt into a detailed cinematic prompt."""
        raw_prompt = raw_prompt.strip()
        if not raw_prompt:
            raise ValueError("Vui lòng nhập ý tưởng hoặc prompt ban đầu trước khi tối ưu.")

        client = self._create_client(timeout_ms=45000)
        system_instruction = (
            "You are an expert AI video director. Rewrite the user's idea (which may be in Vietnamese "
            "or English) into one vivid, cinematic English video generation prompt. Include subject details, "
            "action/motion, camera angle & movement, lighting, atmosphere, and natural audio/sound cues. "
            "Return ONLY the final English prompt text with no markdown, quotes, or explanations."
        )
        user_content = raw_prompt
        if extra_context.strip():
            user_content += f"\n\nAdditional context:\n{extra_context.strip()}"

        configured = (self.config.prompt_helper_model or "gemini-3.5-flash").strip()
        candidates: list[str] = []
        for m in [configured, "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3-flash-preview"]:
            if m and m not in candidates:
                candidates.append(m)

        last_exc: Optional[Exception] = None
        for model_name in candidates:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=user_content,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=0.7,
                    ),
                )
                text = (getattr(response, "text", None) or "").strip()
                if text:
                    return text
            except Exception as exc:
                last_exc = exc
                err_str = str(exc)
                logger.warning("enhance_prompt failed on %s: %s", model_name, err_str[:180])

        if last_exc is not None:
            if "429" in str(last_exc) or "RESOURCE_EXHAUSTED" in str(last_exc):
                raise RuntimeError(
                    f"API Key đã hết hạn mức (429 RESOURCE_EXHAUSTED) cho '{candidates[-1]}'. "
                    "Vui lòng kiểm tra Billing tại https://aistudio.google.com/apikey."
                ) from last_exc
            raise RuntimeError(f"Không thể tối ưu prompt: {last_exc}") from last_exc
        raise RuntimeError("Gemini không trả về nội dung prompt tối ưu.")

    def generate_video(
        self,
        task: VideoTask,
        output_dir: Path,
        on_progress: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> tuple[str, str]:
        """Generate a video and return (saved_file_path, interaction_id)."""
        if cancel_event.is_set():
            raise TaskCancelledError("Đã hủy trước khi bắt đầu.")

        output_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        filename = f"{stamp}_{task.mode.value}_{task.id}.mp4"
        output_path = output_dir / filename

        client = self._create_client()
        engine = (task.engine or self.config.engine or "interactions").lower()

        if engine == "veo" and task.mode != VideoMode.VIDEO_EDIT:
            return self._generate_via_veo(client, task, output_path, on_progress, cancel_event)
        return self._generate_via_interactions(client, task, output_path, on_progress, cancel_event)

    def _generate_via_interactions(
        self,
        client: genai.Client,
        task: VideoTask,
        output_path: Path,
        on_progress: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> tuple[str, str]:
        """Generate or edit video using Gemini Interactions API (gemini-omni-1.2-flash)."""
        on_progress("Đang chuẩn bị dữ liệu gửi Gemini Interactions API...")
        prompt_text = task.prompt.strip()
        if task.negative_prompt.strip():
            prompt_text = f"{prompt_text}\nAvoid: {task.negative_prompt.strip()}"

        video_task_type = "text_to_video"
        input_payload: Any

        if task.mode == VideoMode.TEXT_TO_VIDEO:
            video_task_type = "text_to_video"
            input_payload = prompt_text

        elif task.mode == VideoMode.IMAGE_TO_VIDEO:
            video_task_type = "image_to_video"
            img_bytes, mime = _read_image_bytes(task.start_image)
            b64_img = base64.b64encode(img_bytes).decode("utf-8")
            input_payload = [
                {"type": "image", "data": b64_img, "mime_type": mime},
                {
                    "type": "text",
                    "text": (
                        "Animate this starting image smoothly while preserving subject appearance "
                        f"and composition. Scene action: {prompt_text}"
                    ),
                },
            ]

        elif task.mode == VideoMode.START_END_FRAME:
            video_task_type = "image_to_video"
            start_bytes, start_mime = _read_image_bytes(task.start_image)
            end_bytes, end_mime = _read_image_bytes(task.end_image)
            input_payload = [
                {
                    "type": "image",
                    "data": base64.b64encode(start_bytes).decode("utf-8"),
                    "mime_type": start_mime,
                },
                {
                    "type": "image",
                    "data": base64.b64encode(end_bytes).decode("utf-8"),
                    "mime_type": end_mime,
                },
                {
                    "type": "text",
                    "text": (
                        "Create a smooth, cinematic transition video starting exactly from the first "
                        "image and ending seamlessly on the second image. "
                        f"Transition description: {prompt_text}"
                    ),
                },
            ]

        elif task.mode == VideoMode.CHARACTER_SYNC:
            video_task_type = "reference_to_video"
            parts: list[dict[str, Any]] = []
            for img_path in task.reference_images[:6]:
                if not img_path:
                    continue
                img_bytes, mime = _read_image_bytes(img_path)
                parts.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(img_bytes).decode("utf-8"),
                        "mime_type": mime,
                    }
                )
            parts.append(
                {
                    "type": "text",
                    "text": (
                        "Keep the character appearance, face, hair, and outfit strictly consistent "
                        f"with the reference image(s). Scene: {prompt_text}"
                    ),
                }
            )
            input_payload = parts if len(parts) > 1 else prompt_text

        elif task.mode == VideoMode.VIDEO_EDIT:
            video_task_type = "edit"
            input_payload = prompt_text

        else:
            input_payload = prompt_text

        duration_val = max(3, min(15, int(task.duration_seconds or 8)))
        aspect_val = task.aspect_ratio if task.aspect_ratio in ("16:9", "9:16") else "16:9"
        resolution_val = task.resolution if task.resolution in ("360p", "720p", "1080p", "4k") else "720p"

        response_format: dict[str, Any] = {
            "type": "video",
            "aspect_ratio": aspect_val,
            "resolution": resolution_val,
            "duration": f"{duration_val}s",
            "delivery": "uri",
        }
        generation_config: dict[str, Any] = {
            "video_config": {"task": video_task_type}
        }

        create_kwargs: dict[str, Any] = {
            "model": task.model or "gemini-omni-1.2-flash",
            "input": input_payload,
            "response_format": response_format,
            "generation_config": generation_config,
            "background": True,
            "store": True,
        }
        if task.mode == VideoMode.VIDEO_EDIT and task.previous_interaction_id:
            create_kwargs["previous_interaction_id"] = task.previous_interaction_id

        on_progress("Đang gửi yêu cầu render lên Gemini...")
        interaction = client.interactions.create(api_version="v1beta", **create_kwargs)
        interaction_id = getattr(interaction, "id", "") or ""
        start_ts = time.monotonic()
        max_wait_sec = 900.0
        poll_errs = 0

        while getattr(interaction, "status", None) in (
            "in_progress",
            "queued",
            "requires_continuation",
        ):
            if cancel_event.is_set():
                if interaction_id:
                    try:
                        client.interactions.cancel(interaction_id, api_version="v1beta")
                    except Exception:
                        pass
                raise TaskCancelledError("Đã hủy bởi người dùng.")

            elapsed_sec = time.monotonic() - start_ts
            if elapsed_sec > max_wait_sec:
                raise RuntimeError("Quá thời gian chờ render video trên Gemini (900s).")
            status_str = getattr(interaction, "status", "in_progress")
            on_progress(f"Đang render ({status_str}) — {int(elapsed_sec)}s...")

            if cancel_event.wait(max(3, self.config.poll_interval)):
                if interaction_id:
                    try:
                        client.interactions.cancel(interaction_id, api_version="v1beta")
                    except Exception:
                        pass
                raise TaskCancelledError("Đã hủy bởi người dùng.")

            try:
                interaction = client.interactions.get(interaction_id, api_version="v1beta")
                poll_errs = 0
            except Exception as exc:
                poll_errs += 1
                logger.warning("Transient interactions.get error (%d/3): %s", poll_errs, exc)
                if poll_errs >= 3:
                    raise

        final_status = getattr(interaction, "status", None)
        if final_status in ("failed", "cancelled", "budget_exceeded", "incomplete"):
            errors = getattr(interaction, "errors", None)
            err_detail = str(errors) if errors else f"Trạng thái trả về: {final_status}"
            if "RESOURCE_EXHAUSTED" in err_detail or "429" in err_detail:
                raise RuntimeError(
                    "API Key hiện tại đã hết hạn mức / chưa bật Billing (RESOURCE_EXHAUSTED) khi tạo video. "
                    "Vui lòng bật Billing tại https://aistudio.google.com/apikey hoặc đổi API Key khác."
                )
            raise RuntimeError(f"Tạo video thất bại: {err_detail}")

        output_video = getattr(interaction, "output_video", None)
        if output_video is None:
            raise RuntimeError("API hoàn tất nhưng không có dữ liệu output_video.")

        on_progress("Đang tải video về máy...")
        video_data = getattr(output_video, "data", None)
        video_uri = getattr(output_video, "uri", None)

        if video_data:
            raw_bytes = (
                base64.b64decode(video_data)
                if isinstance(video_data, str)
                else bytes(video_data)
            )
            output_path.write_bytes(raw_bytes)
        elif video_uri:
            self._download_from_uri(client, video_uri, output_path, cancel_event, on_progress)
        else:
            raise RuntimeError("output_video không chứa data hay uri để tải.")

        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise RuntimeError("Tải video hoàn tất nhưng tệp đầu ra trống hoặc bị hỏng.")

        return str(output_path), interaction_id

    def _download_from_uri(
        self,
        client: genai.Client,
        video_uri: str,
        output_path: Path,
        cancel_event: threading.Event,
        on_progress: Callable[[str], None],
    ) -> None:
        """Poll Gemini File state if needed and download video bytes to output_path."""
        file_name = _extract_file_name(video_uri)
        last_state = ""
        for _ in range(30):
            if cancel_event.is_set():
                raise TaskCancelledError("Đã hủy khi đang tải video.")
            try:
                f_info = client.files.get(name=file_name)
                last_state = getattr(getattr(f_info, "state", None), "name", None) or str(
                    getattr(f_info, "state", "")
                )
            except Exception as exc:
                logger.debug("files.get skipped or failed (%s), trying direct download", exc)
                break
            if last_state in ("ACTIVE", ""):
                break
            if last_state == "FAILED":
                raise RuntimeError("Tệp video trên server Gemini bị lỗi (FAILED).")
            on_progress("Đang đợi tệp video sẵn sàng để tải...")
            if cancel_event.wait(3.0):
                raise TaskCancelledError("Đã hủy khi đang tải video.")
        else:
            if last_state == "PROCESSING":
                raise RuntimeError("Tệp video trên server Gemini vẫn đang PROCESSING quá lâu.")

        downloaded = client.files.download(file=video_uri, destination=str(output_path))
        if downloaded is not None and not output_path.exists():
            output_path.write_bytes(downloaded)
        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise RuntimeError("Không thể tải tệp video hợp lệ từ Gemini.")

    def _generate_via_veo(
        self,
        client: genai.Client,
        task: VideoTask,
        output_path: Path,
        on_progress: Callable[[str], None],
        cancel_event: threading.Event,
    ) -> tuple[str, str]:
        """Generate video using Veo models via client.models.generate_videos."""
        on_progress("Đang gửi yêu cầu tới Veo API...")

        duration_val = int(task.duration_seconds or 8)
        if task.mode in (VideoMode.START_END_FRAME, VideoMode.CHARACTER_SYNC):
            duration_val = 8

        config_kwargs: dict[str, Any] = {
            "aspect_ratio": task.aspect_ratio or "16:9",
            "resolution": task.resolution if task.resolution in ("720p", "1080p") else "720p",
            "duration_seconds": duration_val,
        }
        if task.negative_prompt.strip():
            config_kwargs["negative_prompt"] = task.negative_prompt.strip()

        call_kwargs: dict[str, Any] = {
            "model": task.model or "veo-3.1-generate-001",
            "prompt": task.prompt.strip(),
        }

        if task.mode == VideoMode.IMAGE_TO_VIDEO:
            img_bytes, mime = _read_image_bytes(task.start_image)
            call_kwargs["image"] = types.Image(image_bytes=img_bytes, mime_type=mime)

        elif task.mode == VideoMode.START_END_FRAME:
            start_bytes, start_mime = _read_image_bytes(task.start_image)
            end_bytes, end_mime = _read_image_bytes(task.end_image)
            call_kwargs["image"] = types.Image(image_bytes=start_bytes, mime_type=start_mime)
            config_kwargs["last_frame"] = types.Image(image_bytes=end_bytes, mime_type=end_mime)

        elif task.mode == VideoMode.CHARACTER_SYNC and task.reference_images:
            refs: list[types.VideoGenerationReferenceImage] = []
            for img_path in task.reference_images[:3]:
                if not img_path:
                    continue
                img_bytes, mime = _read_image_bytes(img_path)
                refs.append(
                    types.VideoGenerationReferenceImage(
                        image=types.Image(image_bytes=img_bytes, mime_type=mime),
                        reference_type="asset",
                    )
                )
            if refs:
                config_kwargs["reference_images"] = refs

        call_kwargs["config"] = types.GenerateVideosConfig(**config_kwargs)
        operation = client.models.generate_videos(**call_kwargs)
        start_ts = time.monotonic()
        poll_errs = 0

        while not operation.done:
            if cancel_event.is_set():
                raise TaskCancelledError("Đã hủy bởi người dùng.")
            elapsed_sec = time.monotonic() - start_ts
            if elapsed_sec > 900.0:
                raise RuntimeError("Veo xử lý quá thời gian chờ (900s).")
            on_progress(f"Veo đang xử lý — {int(elapsed_sec)}s...")

            if cancel_event.wait(max(3, self.config.poll_interval)):
                raise TaskCancelledError("Đã hủy bởi người dùng.")

            try:
                operation = client.operations.get(operation)
                poll_errs = 0
            except Exception as exc:
                poll_errs += 1
                logger.warning("Transient Veo poll error (%d/3): %s", poll_errs, exc)
                if poll_errs >= 3:
                    raise

        if getattr(operation, "error", None):
            raise RuntimeError(f"Veo báo lỗi: {operation.error}")

        response = getattr(operation, "response", None)
        videos = getattr(response, "generated_videos", None) if response else None
        if not videos:
            raise RuntimeError("Veo hoàn tất nhưng không trả về video nào.")

        generated_video = videos[0]
        on_progress("Đang tải video Veo về máy...")

        video_obj = getattr(generated_video, "video", None)
        video_bytes = getattr(video_obj, "video_bytes", None) if video_obj else None
        if video_bytes:
            output_path.write_bytes(video_bytes)
        else:
            downloaded = client.files.download(
                file=video_obj if video_obj is not None else generated_video,
                destination=str(output_path),
            )
            if downloaded is not None and not output_path.exists():
                output_path.write_bytes(downloaded)

        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise RuntimeError("Veo hoàn tất nhưng tệp video tải về trống.")

        return str(output_path), ""

