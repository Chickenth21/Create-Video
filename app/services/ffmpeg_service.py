"""FFmpeg wrapper for merging video clips and extracting frames."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional

from app.config import AppConfig, PROJECT_ROOT, resolve_ffmpeg_path, resolve_ffprobe_path

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def escape_concat_path(path: str | Path) -> str:
    """Format an absolute path safely for FFmpeg concat demuxer `file '...'` lines."""
    return str(Path(path).resolve()).replace("\\", "/").replace("'", "'\\''")


def stage_ascii_file(src_path: Path, dst_dir: Path, stem: str) -> Path:
    """Copy a file to an ASCII-safe filename inside dst_dir to avoid FFmpeg filter escaping bugs."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = "".join(ch if (ch.isascii() and (ch.isalnum() or ch in ("_", "-"))) else "_" for ch in stem) or "asset"
    dst = dst_dir / f"{safe_stem}{src_path.suffix.lower()}"
    if src_path.resolve() != dst.resolve():
        shutil.copy2(src_path, dst)
    return dst


def probe_stream_info(media_path: str, config: AppConfig) -> dict[str, Any]:
    """Probe duration, dimensions, fps, pix_fmt, codec, and audio presence in a single ffprobe call."""
    info: dict[str, Any] = {
        "duration": 0.0,
        "video_duration": 0.0,
        "has_video": False,
        "has_audio": False,
        "width": 0,
        "height": 0,
        "codec": "",
        "pix_fmt": "",
        "fps": "",
    }
    if not media_path or not Path(media_path).is_file():
        return info
    ffprobe = resolve_ffprobe_path(config)
    if not ffprobe:
        return info
    try:
        res = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,duration",
                "-of",
                "json",
                media_path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return info
        payload = json.loads(res.stdout)
        fmt = payload.get("format") or {}
        try:
            info["duration"] = max(0.0, float(fmt.get("duration") or 0.0))
        except (TypeError, ValueError):
            pass
        for st in payload.get("streams") or []:
            ctype = st.get("codec_type")
            if ctype == "video" and not info["has_video"]:
                info["has_video"] = True
                info["width"] = int(st.get("width") or 0)
                info["height"] = int(st.get("height") or 0)
                info["codec"] = str(st.get("codec_name") or "")
                info["pix_fmt"] = str(st.get("pix_fmt") or "")
                info["fps"] = str(st.get("r_frame_rate") or "")
                try:
                    vd = float(st.get("duration") or 0.0)
                    if vd > 0:
                        info["video_duration"] = vd
                except (TypeError, ValueError):
                    pass
            elif ctype == "audio":
                info["has_audio"] = True
        if info["video_duration"] <= 0.0:
            info["video_duration"] = info["duration"]
    except Exception:
        pass
    return info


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

    def merge_videos(
        self, video_paths: list[str], output_path: str, target_fps: Optional[int] = None
    ) -> tuple[bool, str]:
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
            infos = [probe_stream_info(str(vp), self.config) for vp in valid_paths]
            can_stream_copy = False
            if all(inf["has_video"] for inf in infos):
                sig0 = (
                    infos[0]["codec"],
                    infos[0]["width"],
                    infos[0]["height"],
                    infos[0]["pix_fmt"],
                    infos[0]["fps"],
                    infos[0]["has_audio"],
                )
                can_stream_copy = all(
                    (
                        inf["codec"],
                        inf["width"],
                        inf["height"],
                        inf["pix_fmt"],
                        inf["fps"],
                        inf["has_audio"],
                    )
                    == sig0
                    and sig0[1] > 0
                    for inf in infos
                )

            if can_stream_copy:
                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", encoding="utf-8", delete=False
                ) as tmp:
                    list_file_path = tmp.name
                    for vp in valid_paths:
                        tmp.write(f"file '{escape_concat_path(vp)}'\n")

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
                    timeout=180,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if res.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                    return True, f"Đã ghép nhanh {len(valid_paths)} video -> {out}"
            else:
                res = None

            # Normalized filter_complex concat for heterogeneous resolutions/codecs/audio layouts
            target_w = max((inf["width"] for inf in infos if inf["width"] > 0), default=1280)
            target_h = max((inf["height"] for inf in infos if inf["height"] > 0), default=720)
            if target_w % 2:
                target_w += 1
            if target_h % 2:
                target_h += 1

            eff_fps = target_fps
            if eff_fps is None and infos:
                raw_fps = str(infos[0].get("fps") or "24/1")
                try:
                    if "/" in raw_fps:
                        num, den = raw_fps.split("/", 1)
                        eff_fps = max(24, min(60, int(round(float(num) / max(1.0, float(den))))))
                    elif raw_fps:
                        eff_fps = max(24, min(60, int(round(float(raw_fps)))))
                except Exception:
                    eff_fps = 24
            eff_fps = eff_fps or 24

            reencode_cmd: list[str] = [ffmpeg, "-y"]
            for vp in valid_paths:
                reencode_cmd.extend(["-i", str(vp.resolve())])

            fc_parts: list[str] = []
            concat_inputs: list[str] = []
            for idx, inf in enumerate(infos):
                fc_parts.append(
                    f"[{idx}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                    f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,fps={eff_fps},setsar=1,format=yuv420p[v{idx}]"
                )
                if inf["has_audio"]:
                    fc_parts.append(
                        f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[a{idx}]"
                    )
                else:
                    dur_s = max(1.0, inf["duration"] or 4.0)
                    fc_parts.append(
                        f"anullsrc=r=48000:cl=stereo,atrim=0:{dur_s:.3f}[a{idx}]"
                    )
                concat_inputs.append(f"[v{idx}][a{idx}]")

            fc_parts.append(
                f"{''.join(concat_inputs)}concat=n={len(valid_paths)}:v=1:a=1[vout][aout]"
            )
            reencode_cmd.extend(
                [
                    "-filter_complex",
                    ";".join(fc_parts),
                    "-map",
                    "[vout]",
                    "-map",
                    "[aout]",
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
            )
            res2 = subprocess.run(
                reencode_cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res2.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return True, f"Đã ghép (chuẩn hóa luồng) {len(valid_paths)} video -> {out}"

            prev_err = res.stderr if res is not None else ""
            err_msg = (res2.stderr or prev_err or "Không rõ lỗi").strip()[-600:]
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

        info = probe_stream_info(str(src), self.config)
        dur = info["duration"]
        cmd = [ffmpeg, "-y"]
        if dur > 0.25:
            cmd.extend(["-ss", f"{max(0.0, dur - 0.12):.3f}"])
        elif dur <= 0.0:
            cmd.extend(["-sseof", "-0.1"])
        cmd.extend(["-i", str(src), "-frames:v", "1"])
        if out.suffix.lower() in (".jpg", ".jpeg"):
            cmd.extend(["-q:v", "2"])
        cmd.append(str(out))
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return True, str(out)
            err_msg = (res.stderr or "Không rõ lỗi").strip()[-400:]
            return False, f"Không thể trích xuất frame cuối:\n{err_msg}"
        except Exception as exc:
            return False, f"Lỗi khi chạy FFmpeg: {exc}"

    def convert_audio_to_wav(
        self, audio_path: str, output_wav_path: str, sample_rate: int = 16000
    ) -> tuple[bool, str]:
        """Convert arbitrary audio file (.mp3/.wav/.m4a) to 16kHz mono PCM WAV for Lip-Sync."""
        ffmpeg = self.get_path()
        if not ffmpeg:
            return False, "Không tìm thấy FFmpeg để chuyển đổi âm thanh WAV."
        src = Path(audio_path)
        if not src.is_file():
            return False, f"Không tìm thấy tệp âm thanh: {audio_path}"
        out = Path(output_wav_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            ffmpeg,
            "-y",
            "-i",
            str(src),
            "-ac",
            "1",
            "-ar",
            str(int(sample_rate)),
            "-c:a",
            "pcm_s16le",
            str(out),
        ]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return True, str(out)
            return False, (res.stderr or "FFmpeg lỗi chuyển đổi WAV").strip()[-400:]
        except Exception as exc:
            return False, f"Lỗi FFmpeg WAV: {exc}"

    def normalize_video_duration_for_lipsync(
        self, video_path: str, target_duration: float, output_path: str
    ) -> tuple[bool, str]:
        """Trim or ping-pong extend video smoothly to match dialogue duration for Lip-Sync."""
        ffmpeg = self.get_path()
        if not ffmpeg:
            return False, "Không tìm thấy FFmpeg để chuẩn hóa thời lượng video."
        src = Path(video_path)
        if not src.is_file():
            return False, f"Không tìm thấy video: {video_path}"
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        target_dur = max(0.5, float(target_duration))
        info = probe_stream_info(str(src), self.config)
        src_dur = float(info.get("video_duration") or info.get("duration") or 0.0)

        try:
            if src_dur >= target_dur - 0.05 or src_dur <= 0.1:
                cmd = [
                    ffmpeg,
                    "-y",
                    "-i",
                    str(src),
                    "-t",
                    f"{target_dur:.3f}",
                    "-an",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    str(out),
                ]
            else:
                repeats = min(10, max(2, int(math.ceil(target_dur / src_dur))))
                split_labels = "".join(f"[s{i}]" for i in range(repeats))
                fc = [f"[0:v]split={repeats}{split_labels}"]
                concat_ins = []
                for i in range(repeats):
                    if i % 2 == 1:
                        fc.append(f"[s{i}]reverse,setpts=PTS-STARTPTS[p{i}]")
                    else:
                        fc.append(f"[s{i}]setpts=PTS-STARTPTS[p{i}]")
                    concat_ins.append(f"[p{i}]")
                fc.append(
                    f"{''.join(concat_ins)}concat=n={repeats}:v=1:a=0,trim=duration={target_dur:.3f},setpts=PTS-STARTPTS[vout]"
                )
                cmd = [
                    ffmpeg,
                    "-y",
                    "-i",
                    str(src),
                    "-filter_complex",
                    ";".join(fc),
                    "-map",
                    "[vout]",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "18",
                    "-pix_fmt",
                    "yuv420p",
                    str(out),
                ]

            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and out.is_file() and out.stat().st_size > 0:
                return True, str(out)
            return False, (res.stderr or "FFmpeg lỗi chuẩn hóa thời lượng").strip()[-400:]
        except Exception as exc:
            return False, f"Lỗi chuẩn hóa thời lượng Lip-Sync: {exc}"

