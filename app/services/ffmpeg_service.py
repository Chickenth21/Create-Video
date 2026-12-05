"""FFmpeg wrapper for merging video clips and extracting frames."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from app.config import AppConfig, PROJECT_ROOT, resolve_ffmpeg_path

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class FFmpegService:
    """Provides local video post-processing via FFmpeg."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def get_path(self) -> Optional[str]:
        """Return resolved ffmpeg executable path or None if unavailable."""
        return resolve_ffmpeg_path(self.config)

    def is_available(self) -> bool:
        """Return True if an FFmpeg binary is found."""
        return self.get_path() is not None

    def merge_videos(self, video_paths: list[str], output_path: str) -> tuple[bool, str]:
        """Merge multiple MP4 clips sequentially into a single output file."""
        ffmpeg = self.get_path()
        if not ffmpeg:
            bin_hint = PROJECT_ROOT / "bin" / "ffmpeg.exe"
            return (
                False,
                f"Không tìm thấy FFmpeg. Vui lòng copy ffmpeg.exe vào {bin_hint} "
                "hoặc chọn đường dẫn trong tab Cài đặt.",
            )

        valid_paths = [Path(p) for p in video_paths if p and Path(p).is_file()]
        if len(valid_paths) < 2:
            return False, "Cần ít nhất 2 file video hợp lệ để ghép."

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        list_file_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", encoding="utf-8", delete=False
            ) as tmp:
                list_file_path = tmp.name
                for vp in valid_paths:
                    escaped = str(vp.resolve()).replace("\\", "/").replace("'", "'\\''")
                    tmp.write(f"file '{escaped}'\n")

            # Try fast lossless stream copy first
            fast_cmd = [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                list_file_path,
                "-c",
                "copy",
                str(out),
            ]
            res = subprocess.run(
                fast_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return True, f"Đã ghép nhanh {len(valid_paths)} video -> {out}"

            # Fall back to normalized re-encoding if streams differ
            reencode_cmd = [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                list_file_path,
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(out),
            ]
            res2 = subprocess.run(
                reencode_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            if res2.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return True, f"Đã ghép (re-encode chuẩn hóa) {len(valid_paths)} video -> {out}"

            err_msg = (res2.stderr or res.stderr or "Không rõ lỗi").strip()[-600:]
            return False, f"FFmpeg ghép video thất bại:\n{err_msg}"
        except Exception as exc:
            return False, f"Lỗi khi chạy FFmpeg: {exc}"
        finally:
            if list_file_path and os.path.exists(list_file_path):
                try:
                    os.remove(list_file_path)
                except OSError:
                    pass

    def extract_last_frame(self, video_path: str, output_image_path: str) -> tuple[bool, str]:
        """Extract the last frame from a video file as a JPEG image."""
        ffmpeg = self.get_path()
        if not ffmpeg:
            bin_hint = PROJECT_ROOT / "bin" / "ffmpeg.exe"
            return (
                False,
                f"Không tìm thấy FFmpeg. Vui lòng copy ffmpeg.exe vào {bin_hint} "
                "hoặc chọn đường dẫn trong tab Cài đặt.",
            )

        src = Path(video_path)
        if not src.is_file():
            return False, f"Không tìm thấy file video: {video_path}"

        out = Path(output_image_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        cmd = [
            ffmpeg,
            "-y",
            "-sseof",
            "-0.2",
            "-i",
            str(src),
            "-update",
            "1",
            "-q:v",
            "2",
            str(out),
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return True, str(out)
            err_msg = (res.stderr or "Không rõ lỗi").strip()[-400:]
            return False, f"Không thể trích xuất frame cuối:\n{err_msg}"
        except Exception as exc:
            return False, f"Lỗi khi chạy FFmpeg: {exc}"

