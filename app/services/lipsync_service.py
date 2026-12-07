"""Talking-head Lip-Sync service (ComfyUI LatentSync / LivePortrait free + fal.ai API)."""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from app.config import AppConfig, get_effective_comfyui_video_url
from app.core.project_store import get_project_lipsync_dir
from app.models import StoryboardShot
from app.services.comfyui_capability import ComfyUICapabilityService
from app.services.comfyui_video_service import ComfyUIVideoService
from app.services.fal_video_service import FalVideoService, _media_to_data_url
from app.services.ffmpeg_service import FFmpegService, probe_stream_info
from app.services.gemini_video_service import TaskCancelledError

logger = logging.getLogger(__name__)


class LipSyncService:
    """Synchronizes character lip movements in generated shots with Vietnamese dialogue audio."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._ffmpeg = FFmpegService(config)

    @staticmethod
    def build_comfyui_latentsync_workflow(
        video_name: str,
        audio_name: str,
        fps: int = 24,
        seed: int = 42,
        lips_expression: float = 1.5,
        inference_steps: int = 20,
    ) -> dict[str, Any]:
        """Build ComfyUI LatentSync 1.5 + VHS_VideoCombine workflow graph."""
        return {
            "1": {
                "class_type": "VHS_LoadVideo",
                "inputs": {
                    "video": video_name,
                    "force_rate": int(fps),
                    "force_size": "Disabled",
                    "custom_width": 0,
                    "custom_height": 0,
                    "frame_load_cap": 0,
                    "skip_first_frames": 0,
                    "select_every_nth": 1,
                },
            },
            "2": {
                "class_type": "LoadAudio",
                "inputs": {"audio": audio_name},
            },
            "3": {
                "class_type": "LatentSyncNode",
                "inputs": {
                    "images": ["1", 0],
                    "audio": ["2", 0],
                    "seed": int(seed),
                    "lips_expression": float(lips_expression),
                    "inference_steps": int(inference_steps),
                },
            },
            "4": {
                "class_type": "VHS_VideoCombine",
                "inputs": {
                    "images": ["3", 0],
                    "audio": ["2", 0],
                    "frame_rate": int(fps),
                    "loop_count": 0,
                    "filename_prefix": "lipsync_shot",
                    "format": "video/h264-mp4",
                    "pingpong": False,
                    "save_output": True,
                },
            },
        }

    def sync_shot(
        self,
        shot: StoryboardShot,
        project_id: str,
        on_progress: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> str:
        """Run lip-sync on a single StoryboardShot and update shot metadata."""
        ev = cancel_event or threading.Event()
        prog = on_progress or (lambda _m: None)

        if not shot.video_path or not Path(shot.video_path).is_file():
            raise FileNotFoundError(
                f"Cảnh #{shot.index} chưa có video gốc để chạy Lip-Sync."
            )
        if not shot.audio_path or not Path(shot.audio_path).is_file():
            raise FileNotFoundError(
                f"Cảnh #{shot.index} chưa có file âm thanh TTS để đồng bộ khẩu hình."
            )

        out_dir = get_project_lipsync_dir(project_id)
        out_path = out_dir / f"lipsync_{shot.index:03d}_{shot.id}.mp4"
        backend = (getattr(self.config, "lipsync_backend", "comfyui_latentsync") or "comfyui_latentsync").strip().lower()

        with tempfile.TemporaryDirectory(prefix="lipsync_prep_") as tmp_dir:
            tdir = Path(tmp_dir)
            wav_path = tdir / f"audio_{shot.id}.wav"
            norm_vid = tdir / f"video_{shot.id}.mp4"

            prog(f"Cảnh #{shot.index}: Đang chuẩn hóa âm thanh & thời lượng video...")
            ok_w, msg_w = self._ffmpeg.convert_audio_to_wav(shot.audio_path, str(wav_path), sample_rate=16000)
            audio_for_sync = Path(wav_path) if ok_w else Path(shot.audio_path)

            a_info = probe_stream_info(shot.audio_path, self.config)
            a_dur = float(shot.audio_duration or a_info.get("duration") or 0.0)
            video_for_sync = Path(shot.video_path)
            if a_dur > 0.4:
                ok_v, _msg_v = self._ffmpeg.normalize_video_duration_for_lipsync(
                    shot.video_path, a_dur + 0.15, str(norm_vid)
                )
                if ok_v and norm_vid.is_file():
                    video_for_sync = norm_vid

            if ev.is_set():
                raise TaskCancelledError("Đã hủy Lip-Sync.")

            if backend == "fal_latentsync":
                model_id = (getattr(self.config, "fal_lipsync_model", "fal-ai/latentsync") or "fal-ai/latentsync").strip()
                fal = FalVideoService(self.config)
                payload = {
                    "video_url": _media_to_data_url(str(video_for_sync), "video/mp4"),
                    "audio_url": _media_to_data_url(str(audio_for_sync), "audio/wav" if audio_for_sync.suffix.lower() == ".wav" else "audio/mpeg"),
                }
                result = fal.run_queue_job(model_id, payload, prog, ev, timeout_sec=600.0)
                vid_obj = result.get("video") if isinstance(result, dict) else None
                vid_url = str(vid_obj.get("url") or "") if isinstance(vid_obj, dict) else ""
                if not vid_url:
                    raise RuntimeError(f"fal.ai LatentSync không trả về URL video: {result}")
                prog(f"Cảnh #{shot.index}: Đang tải video Lip-Sync từ fal.ai...")
                dl = fal._session.get(vid_url, timeout=180)
                if dl.status_code != 200 or not dl.content:
                    raise RuntimeError(f"Tải video Lip-Sync fal.ai thất bại (HTTP {dl.status_code}).")
                out_dir.mkdir(parents=True, exist_ok=True)
                tmp_dl = tdir / "fal_ls_out.mp4"
                tmp_dl.write_bytes(dl.content)
                shutil.copy2(tmp_dl, out_path)
            else:
                base_url = get_effective_comfyui_video_url(self.config)
                caps = ComfyUICapabilityService.probe(base_url, timeout=10)
                if not caps.reachable:
                    raise RuntimeError(
                        f"Không kết nối được ComfyUI Lip-Sync tại {base_url}."
                    )
                if not caps.has_latentsync:
                    raise RuntimeError(
                        f"ComfyUI tại {base_url} chưa cài node LatentSync (LatentSyncNode). "
                        "Hãy cài ComfyUI-LatentSync hoặc chuyển sang fal_latentsync trong Cài đặt."
                    )
                cv = ComfyUIVideoService(self.config)
                prog(f"Cảnh #{shot.index}: Đang tải video & audio lên ComfyUI LatentSync...")
                remote_vid = cv._upload_file_raw(video_for_sync, prefix=f"ls_vid_{shot.index}")
                remote_aud = cv._upload_file_raw(audio_for_sync, prefix=f"ls_aud_{shot.index}")
                seed_val = int(uuid.uuid4().hex[:7], 16)
                wf = self.build_comfyui_latentsync_workflow(
                    video_name=remote_vid,
                    audio_name=remote_aud,
                    fps=24,
                    seed=seed_val,
                )
                cv._execute_video_workflow(wf, out_path, prog, ev, timeout_sec=900.0)

        if not out_path.is_file() or out_path.stat().st_size == 0:
            raise RuntimeError(f"Lip-Sync hoàn tất nhưng thiếu file đầu ra: {out_path}")

        shot.lipsync_video_path = str(out_path)
        shot.lipsync_enabled = True
        shot.lipsync_audio_sig = shot.compute_audio_sig()
        return str(out_path)
