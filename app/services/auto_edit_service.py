"""Auto-Edit rendering engine: Animatic / Final FFmpeg assembly, Ken Burns, HUD overlay, ASS/SRT subtitles, and BGM ducking."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageFont

from app.config import AppConfig, PROJECT_ROOT, resolve_ffprobe_path
from app.core.timeline import EditTimeline, TimelineClip
from app.providers.tts_provider import split_text_to_timed_segments
from app.services.ffmpeg_service import FFmpegService

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_vietnamese_font() -> Optional[str]:
    """Locate a Windows TrueType font with full Vietnamese diacritic support."""
    candidates = [
        Path(os.environ.get("WINDIR", "C:\\Windows")) / "Fonts" / name
        for name in (
            "segoeuib.ttf",
            "segoeui.ttf",
            "arialbd.ttf",
            "arial.ttf",
            "tahomabd.ttf",
            "tahoma.ttf",
        )
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def _wrap_text_for_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    words = text.strip().split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        bbox = draw.textbbox((0, 0), cand, font=font)
        if bbox[2] - bbox[0] <= max_width or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def render_hud_overlay_png(
    hud_text: str,
    width: int,
    height: int,
    output_path: Path,
) -> str:
    """Render a transparent RGBA PNG featuring a glowing System HUD banner."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    font_size = max(18, int(min(width, height) * 0.032))
    font_path = _find_vietnamese_font()
    if font_path:
        font = ImageFont.truetype(font_path, font_size)
    else:
        font = ImageFont.load_default()

    pad_x = max(24, int(width * 0.032))
    pad_y = max(14, int(height * 0.02))
    max_box_w = int(width * 0.84)
    lines = _wrap_text_for_width(draw, hud_text.strip(), font, max_box_w - pad_x * 2)
    if not lines:
        lines = [hud_text.strip()]

    line_heights: list[int] = []
    max_line_w = 0
    for ln in lines:
        bbox = draw.textbbox((0, 0), ln, font=font)
        max_line_w = max(max_line_w, bbox[2] - bbox[0])
        line_heights.append(max(font_size, bbox[3] - bbox[1]))

    line_gap = max(6, int(font_size * 0.3))
    box_w = min(max_box_w, max(int(width * 0.42), max_line_w + pad_x * 2))
    box_h = sum(line_heights) + line_gap * (len(lines) - 1) + pad_y * 2

    x1 = (width - box_w) // 2
    y1 = max(20, int(height * 0.06))
    x2 = x1 + box_w
    y2 = y1 + box_h
    radius = max(10, int(min(width, height) * 0.014))

    # Outer glow halo
    for expand, alpha in ((6, 35), (3, 75)):
        draw.rounded_rectangle(
            [x1 - expand, y1 - expand, x2 + expand, y2 + expand],
            radius=radius + expand,
            outline=(56, 189, 248, alpha),
            width=3,
        )

    # Dark translucent sci-fi panel + cyan/gold borders
    draw.rounded_rectangle(
        [x1, y1, x2, y2],
        radius=radius,
        fill=(10, 18, 36, 218),
        outline=(56, 189, 248, 240),
        width=2,
    )
    draw.rounded_rectangle(
        [x1 + 4, y1 + 4, x2 - 4, y2 - 4],
        radius=max(6, radius - 3),
        outline=(250, 204, 21, 185),
        width=1,
    )

    # Top accent bar
    bar_w = min(box_w // 3, 140)
    bar_x1 = (width - bar_w) // 2
    draw.rectangle([bar_x1, y1 - 2, bar_x1 + bar_w, y1 + 2], fill=(250, 204, 21, 245))

    # Draw centered Vietnamese text with crisp shadow
    cur_y = y1 + pad_y
    for ln, lh in zip(lines, line_heights):
        bbox = draw.textbbox((0, 0), ln, font=font)
        lw = bbox[2] - bbox[0]
        tx = (width - lw) // 2
        draw.text((tx + 2, cur_y + 2), ln, font=font, fill=(0, 0, 0, 220))
        draw.text((tx, cur_y), ln, font=font, fill=(254, 240, 138, 255))
        cur_y += lh + line_gap

    canvas.save(output_path, format="PNG")
    return str(output_path)


def _format_ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _collect_timed_subtitles(
    clips: list[TimelineClip],
) -> list[tuple[float, float, str]]:
    """Collect absolute (start_sec, end_sec, text) subtitle events across clips."""
    schedule = EditTimeline.compute_schedule_for(clips)
    events: list[tuple[float, float, str]] = []
    for clip, (clip_start, clip_dur, _trans) in zip(clips, schedule):
        cues = clip.subtitle_cues
        if not cues and clip.dialogue.strip():
            raw_segs = split_text_to_timed_segments(clip.dialogue, max(1.0, clip_dur - 0.2))
            for seg in raw_segs:
                s = clip_start + float(seg["start"])
                e = min(clip_start + clip_dur - 0.05, clip_start + float(seg["end"]))
                txt = str(seg["text"]).strip()
                if txt and e > s + 0.08:
                    events.append((s, e, txt))
            continue

        for cue in cues:
            txt = cue.text.strip()
            if not txt:
                continue
            s = clip_start + max(0.0, cue.start)
            e = min(clip_start + clip_dur - 0.04, clip_start + max(cue.start + 0.2, cue.end))
            if e > s + 0.08:
                events.append((s, e, txt))
    return events


def generate_ass_subtitles(
    timeline: EditTimeline,
    output_path: Path,
    clips: Optional[list[TimelineClip]] = None,
) -> bool:
    """Write styled UTF-8 ASS subtitles aligned to the timeline schedule."""
    target_clips = clips if clips is not None else timeline.clips
    events = _collect_timed_subtitles(target_clips)
    if not events:
        return False

    w = timeline.width
    h = timeline.height
    font_size = max(24, int(round(timeline.subtitle_font_size * (h / 720.0))))
    margin_v = max(28, int(h * 0.065))
    margin_lr = max(28, int(w * 0.05))

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {w}\n"
        f"PlayResY: {h}\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,Segoe UI,{font_size},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,"
        f"-1,0,0,0,100,100,0,0,1,3,1.5,2,{margin_lr},{margin_lr},{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for start_s, end_s, text in events:
        safe_txt = text.replace("\r", " ").replace("\n", "\\N")
        lines.append(
            f"Dialogue: 0,{_format_ass_time(start_s)},{_format_ass_time(end_s)},Default,,0,0,0,,{safe_txt}\n"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("".join(lines), encoding="utf-8-sig")
    return True


def generate_srt_subtitles(
    timeline: EditTimeline,
    output_path: Path,
    clips: Optional[list[TimelineClip]] = None,
) -> bool:
    """Write standard UTF-8 SRT subtitles aligned to the timeline schedule."""
    target_clips = clips if clips is not None else timeline.clips
    events = _collect_timed_subtitles(target_clips)
    if not events:
        return False

    blocks: list[str] = []
    for idx, (start_s, end_s, text) in enumerate(events, start=1):
        blocks.append(f"{idx}\n{_format_srt_time(start_s)} --> {_format_srt_time(end_s)}\n{text}\n")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(blocks), encoding="utf-8")
    return True


def probe_media_duration(media_path: str, config: AppConfig) -> float:
    """Probe duration of a video or audio file in seconds."""
    if not media_path or not Path(media_path).is_file():
        return 0.0

    ffprobe = resolve_ffprobe_path(config)
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    media_path,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and res.stdout.strip():
                val = float(res.stdout.strip())
                if val > 0:
                    return round(val, 3)
        except Exception:
            pass

    ffmpeg = FFmpegService(config).get_path()
    if ffmpeg:
        try:
            res = subprocess.run(
                [ffmpeg, "-i", media_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr or "")
            if m:
                h, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
                return round(h * 3600 + mins * 60 + secs, 3)
        except Exception:
            pass
    return 0.0


def _probe_video_duration(media_path: str, config: AppConfig) -> float:
    """Probe the exact encoded video stream duration in seconds."""
    if not media_path or not Path(media_path).is_file():
        return 0.0

    ffprobe = resolve_ffprobe_path(config)
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    media_path,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            val_str = (res.stdout or "").strip()
            if res.returncode == 0 and val_str and val_str.upper() != "N/A":
                val = float(val_str)
                if val > 0:
                    return round(val, 6)
        except Exception:
            pass

    return probe_media_duration(media_path, config)


def _media_has_audio(media_path: str, config: AppConfig) -> bool:
    ffprobe = resolve_ffprobe_path(config)
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=codec_type",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    media_path,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0:
                return "audio" in (res.stdout or "").lower()
        except Exception:
            pass

    ffmpeg = FFmpegService(config).get_path()
    if ffmpeg:
        try:
            res = subprocess.run(
                [ffmpeg, "-i", media_path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            return bool(re.search(r"Stream\s+#\d+:\d+.*Audio:", res.stderr or ""))
        except Exception:
            pass
    return False


class AutoEditService:
    """Renders an EditTimeline (Animatic or Final) into a complete MP4 + SRT via FFmpeg."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def render_timeline(
        self,
        timeline: EditTimeline,
        output_path: str,
        on_progress: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, dict[str, str]]:
        """Render timeline to `output_path` and return (ok, message, artifact_paths)."""
        ffmpeg = FFmpegService(self.config).get_path()
        if not ffmpeg:
            bin_hint = PROJECT_ROOT / "bin" / "ffmpeg.exe"
            return (
                False,
                f"Không tìm thấy FFmpeg. Vui lòng copy ffmpeg.exe vào {bin_hint} "
                "hoặc chọn đường dẫn trong tab Cài đặt.",
                {},
            )

        clips = timeline.playable_clips()
        if not clips:
            return (
                False,
                "Không có cảnh nào có ảnh Keyframe hoặc file Video hợp lệ để dựng phim.",
                {},
            )

        def report(msg: str, pct: int) -> None:
            if on_progress:
                on_progress(msg, pct)

        def check_cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        out_file = Path(output_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        work_dir = out_file.parent / f"_work_autoedit_{int(time.time())}"
        work_dir.mkdir(parents=True, exist_ok=True)

        artifacts: dict[str, str] = {}
        try:
            seg_paths: list[Path] = []
            total = len(clips)

            # Phase 1: Normalize every clip into uniform H.264/AAC MP4 segments
            for idx, clip in enumerate(clips):
                if check_cancelled():
                    return False, "Đã hủy quá trình dựng phim.", {}

                pct = 10 + int(50 * idx / max(1, total))
                report(f"Đang xử lý cảnh {idx + 1}/{total} ({clip.source_type})...", pct)

                seg_out = work_dir / f"seg_{idx:03d}.mp4"
                ok, err = self._render_segment(ffmpeg, timeline, clip, seg_out, work_dir, idx)
                if not ok:
                    return False, err, {}
                seg_paths.append(seg_out)

            if check_cancelled():
                return False, "Đã hủy quá trình dựng phim.", {}

            # Phase 2: Stitch segments with cut / fade / dissolve
            report("Đang ghép các cảnh & áp dụng chuyển cảnh...", 65)
            stitched = work_dir / "stitched.mp4"
            ok, err = self._stitch_segments(ffmpeg, timeline, clips, seg_paths, stitched, work_dir)
            if not ok:
                return False, err, {}

            if check_cancelled():
                return False, "Đã hủy quá trình dựng phim.", {}

            # Phase 3: Sidecar SRT + Burn ASS Subtitles + BGM Auto-Ducking
            report("Đang gắn phụ đề, nhạc nền & xuất file hoàn chỉnh...", 85)
            srt_path = out_file.with_suffix(".srt")
            if generate_srt_subtitles(timeline, srt_path, clips=clips):
                artifacts["srt"] = str(srt_path)

            ass_path = work_dir / "subtitles.ass"
            has_ass = bool(
                timeline.burn_subtitles and generate_ass_subtitles(timeline, ass_path, clips=clips)
            )
            has_bgm = bool(timeline.bgm_path and Path(timeline.bgm_path).is_file())

            if has_ass or has_bgm:
                ok, err = self._master_final(
                    ffmpeg=ffmpeg,
                    timeline=timeline,
                    clips=clips,
                    stitched_path=stitched,
                    output_path=out_file,
                    work_dir=work_dir,
                    has_ass=has_ass,
                    has_bgm=has_bgm,
                )
                if not ok:
                    return False, err, {}
            else:
                shutil.copy2(stitched, out_file)

            if not out_file.is_file() or out_file.stat().st_size == 0:
                return False, "Xuất video thất bại: file đầu ra trống.", {}

            artifacts["video"] = str(out_file)
            report("Hoàn tất dựng phim!", 100)
            return True, f"Đã dựng xong video ({len(clips)} cảnh) -> {out_file}", artifacts
        except Exception as exc:
            logger.exception("AutoEdit render failed")
            return False, f"Lỗi khi Auto-Edit: {exc}", {}
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def _render_segment(
        self,
        ffmpeg: str,
        timeline: EditTimeline,
        clip: TimelineClip,
        seg_out: Path,
        work_dir: Path,
        idx: int,
    ) -> tuple[bool, str]:
        w, h, fps = timeline.width, timeline.height, timeline.fps
        dur = max(1.0, float(clip.duration or 4.0))
        frames = max(fps, int(round(dur * fps)))
        exact_dur = frames / float(fps)

        cmd: list[str] = [ffmpeg, "-y"]
        v_filters: list[str] = []

        if clip.source_type == "keyframe":
            up_w, up_h = w * 2, h * 2
            kb = clip.ken_burns if clip.ken_burns in ("none", "zoom_in", "zoom_out", "pan_left", "pan_right") else "zoom_in"
            if kb == "none":
                cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", clip.media_path])
            else:
                # Single image input avoids re-reading looped frames; zoompan emits exact `frames` frames
                cmd.extend(["-i", clip.media_path])

            v_filters.append(
                f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,crop={up_w}:{up_h}"
            )
            if kb == "zoom_in":
                v_filters.append(
                    f"zoompan=z='min(1.16,1.0+0.16*on/{frames})':"
                    f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d={frames}:s={w}x{h}:fps={fps}"
                )
            elif kb == "zoom_out":
                v_filters.append(
                    f"zoompan=z='max(1.0,1.16-0.16*on/{frames})':"
                    f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d={frames}:s={w}x{h}:fps={fps}"
                )
            elif kb == "pan_left":
                v_filters.append(
                    f"zoompan=z='1.12':"
                    f"x='(iw-iw/zoom)*(1-on/{frames})':y='ih/2-(ih/zoom/2)':"
                    f"d={frames}:s={w}x{h}:fps={fps}"
                )
            elif kb == "pan_right":
                v_filters.append(
                    f"zoompan=z='1.12':"
                    f"x='(iw-iw/zoom)*(on/{frames})':y='ih/2-(ih/zoom/2)':"
                    f"d={frames}:s={w}x{h}:fps={fps}"
                )
            else:
                v_filters.append(
                    f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps}"
                )
            v_filters.append(f"fps={fps},setsar=1,setpts=PTS-STARTPTS,format=yuv420p")
        else:
            if clip.trim_start > 0:
                cmd.extend(["-ss", f"{clip.trim_start:.3f}"])
            cmd.extend(["-i", clip.media_path])

            actual_dur = probe_media_duration(clip.media_path, self.config)
            effective_src = max(0.5, actual_dur - clip.trim_start - clip.trim_end) if actual_dur > 0 else exact_dur
            speed = max(0.5, min(2.0, float(clip.speed or 1.0)))
            played_src = effective_src / speed

            if abs(speed - 1.0) > 0.01:
                v_filters.append(f"setpts=PTS/{speed:.3f}")
            v_filters.append(
                f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},setsar=1"
            )
            if played_src < exact_dur - 0.05:
                pad_d = round(exact_dur - played_src + 0.1, 3)
                v_filters.append(f"tpad=stop_mode=clone:stop_duration={pad_d:.3f}")
            v_filters.append(f"fps={fps},setpts=PTS-STARTPTS,format=yuv420p")

        has_tts = bool(clip.audio_path and Path(clip.audio_path).is_file())
        has_src_audio = (
            not has_tts
            and clip.source_type == "video"
            and _media_has_audio(clip.media_path, self.config)
        )

        # Input index tracking
        next_input_idx = 1
        hud_input_idx: Optional[int] = None
        if timeline.burn_hud and clip.hud_text.strip():
            hud_png = work_dir / f"hud_{idx:03d}.png"
            render_hud_overlay_png(clip.hud_text, w, h, hud_png)
            cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", str(hud_png)])
            hud_input_idx = next_input_idx
            next_input_idx += 1

        audio_input_idx: Optional[int] = None
        if has_tts:
            cmd.extend(["-i", clip.audio_path])
            audio_input_idx = next_input_idx
            next_input_idx += 1
        elif not has_src_audio:
            cmd.extend(["-f", "lavfi", "-t", f"{exact_dur:.6f}", "-i", "anullsrc=r=48000:cl=stereo"])
            audio_input_idx = next_input_idx
            next_input_idx += 1

        # Build filter_complex
        fc_parts: list[str] = [f"[0:v]{','.join(v_filters)}[vbase]"]
        if hud_input_idx is not None:
            hud_end = max(0.5, exact_dur - 0.15)
            fc_parts.append(
                f"[vbase][{hud_input_idx}:v]overlay=0:0:enable='between(t,0.15,{hud_end:.3f})'[vout]"
            )
        else:
            fc_parts.append("[vbase]null[vout]")

        if has_tts and audio_input_idx is not None:
            fc_parts.append(
                f"[{audio_input_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad=whole_dur={exact_dur:.6f},atrim=0:{exact_dur:.6f},asetpts=PTS-STARTPTS[aout]"
            )
        elif has_src_audio:
            fc_parts.append(
                f"[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad=whole_dur={exact_dur:.6f},atrim=0:{exact_dur:.6f},asetpts=PTS-STARTPTS[aout]"
            )
        else:
            fc_parts.append(
                f"[{audio_input_idx}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{exact_dur:.6f},asetpts=PTS-STARTPTS[aout]"
            )

        cmd.extend(
            [
                "-filter_complex",
                ";".join(fc_parts),
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-r",
                str(fps),
                "-t",
                f"{exact_dur:.6f}",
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
                "-ar",
                "48000",
                "-ac",
                "2",
                str(seg_out),
            ]
        )

        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not seg_out.is_file() or seg_out.stat().st_size == 0:
            err = (res.stderr or "Không rõ lỗi").strip()[-600:]
            return False, f"Lỗi render cảnh #{clip.index}:\n{err}"
        return True, ""

    def _stitch_segments(
        self,
        ffmpeg: str,
        timeline: EditTimeline,
        clips: list[TimelineClip],
        seg_paths: list[Path],
        stitched_out: Path,
        work_dir: Path,
    ) -> tuple[bool, str]:
        if len(seg_paths) == 1:
            shutil.copy2(seg_paths[0], stitched_out)
            return True, ""

        schedule = EditTimeline.compute_schedule_for(clips)
        has_transitions = any(trans > 0.0 for _, _, trans in schedule[:-1])

        if not has_transitions:
            list_file = work_dir / "concat_list.txt"
            list_lines = [
                f"file '{sp.resolve().as_posix()}'\n"
                for sp in seg_paths
            ]
            list_file.write_text("".join(list_lines), encoding="utf-8")
            res = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_file),
                    "-c",
                    "copy",
                    str(stitched_out),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and stitched_out.is_file() and stitched_out.stat().st_size > 0:
                return True, ""
            err = (res.stderr or "Lỗi ghép concat").strip()[-500:]
            return False, f"FFmpeg ghép video thất bại:\n{err}"

        # Build concat + xfade/acrossfade filter graph using actual encoded video durations
        fps = max(1, int(timeline.fps or 24))
        tb = fps * 1000
        seg_v_durs = [
            max(0.5, _probe_video_duration(str(sp), self.config) or schedule[i][1])
            for i, sp in enumerate(seg_paths)
        ]

        cmd: list[str] = [ffmpeg, "-y"]
        for sp in seg_paths:
            cmd.extend(["-i", sp.name])

        filter_lines: list[str] = []
        for idx_in in range(len(seg_paths)):
            filter_lines.append(
                f"[{idx_in}:v]fps={fps},settb=1/{tb},setpts=PTS-STARTPTS[vin{idx_in}]"
            )
            filter_lines.append(
                f"[{idx_in}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{seg_v_durs[idx_in]:.6f},asetpts=PTS-STARTPTS[ain{idx_in}]"
            )

        cur_v = "[vin0]"
        cur_a = "[ain0]"
        accumulated_dur = seg_v_durs[0]

        for i in range(1, len(seg_paths)):
            prev_clip = clips[i - 1]
            dur_i = seg_v_durs[i]
            _, _, trans_after_prev = schedule[i - 1]
            is_last = i == len(seg_paths) - 1
            next_v = "[vout]" if is_last else f"[vx{i}]"
            next_a = "[aout]" if is_last else f"[ax{i}]"

            if prev_clip.transition in ("fade", "dissolve") and trans_after_prev > 0.0:
                xf_name = prev_clip.transition
                min_xf = max(0.08, 2.0 / fps)
                max_xf = max(min_xf, min(accumulated_dur * 0.45, dur_i * 0.45))
                xf_dur = max(min_xf, min(trans_after_prev, max_xf))
                offset = max(0.05, min(accumulated_dur - xf_dur, accumulated_dur - (2.0 / fps)))

                filter_lines.append(
                    f"{cur_v}[vin{i}]xfade=transition={xf_name}:duration={xf_dur:.3f}:"
                    f"offset={offset:.3f},settb=1/{tb}{next_v}"
                )
                filter_lines.append(
                    f"{cur_a}[ain{i}]acrossfade=d={xf_dur:.3f}:c1=tri:c2=tri{next_a}"
                )
                accumulated_dur = offset + dur_i
            else:
                filter_lines.append(
                    f"{cur_v}{cur_a}[vin{i}][ain{i}]concat=n=2:v=1:a=1[vc{i}][ac{i}]"
                )
                filter_lines.append(f"[vc{i}]fps={fps},settb=1/{tb}{next_v}")
                filter_lines.append(f"[ac{i}]anull{next_a}")
                accumulated_dur = accumulated_dur + dur_i

            cur_v = next_v
            cur_a = next_a

        cmd.extend(
            [
                "-filter_complex",
                ";".join(filter_lines),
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
                stitched_out.name,
            ]
        )

        res = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not stitched_out.is_file() or stitched_out.stat().st_size == 0:
            err = (res.stderr or "Không rõ lỗi").strip()[-600:]
            return False, f"Lỗi ghép chuyển cảnh (xfade):\n{err}"
        return True, ""

    def _master_final(
        self,
        ffmpeg: str,
        timeline: EditTimeline,
        clips: list[TimelineClip],
        stitched_path: Path,
        output_path: Path,
        work_dir: Path,
        has_ass: bool,
        has_bgm: bool,
    ) -> tuple[bool, str]:
        total_dur = max(1.0, _probe_video_duration(str(stitched_path), self.config) or EditTimeline.compute_schedule_for(clips)[-1][0] + clips[-1].duration)
        cmd: list[str] = [ffmpeg, "-y", "-i", stitched_path.name]
        if has_bgm:
            cmd.extend(["-stream_loop", "-1", "-i", str(Path(timeline.bgm_path).resolve())])

        fc_parts: list[str] = []
        if has_ass:
            fc_parts.append("[0:v]ass=subtitles.ass[vout]")
            v_map = "[vout]"
        else:
            v_map = "0:v"

        if has_bgm:
            vol = max(0.0, min(1.0, float(timeline.bgm_volume)))
            fade_st = max(0.0, total_dur - 1.5)
            bgm_chain = (
                f"[1:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{total_dur:.3f},volume={vol:.2f},"
                f"afade=t=out:st={fade_st:.3f}:d=1.5[bgm]"
            )
            fc_parts.append(bgm_chain)

            if timeline.enable_ducking:
                fc_parts.append("[0:a]asplit=2[voice_main][voice_sc]")
                fc_parts.append(
                    "[bgm][voice_sc]sidechaincompress=threshold=0.02:ratio=5:attack=60:release=450[bgm_duck]"
                )
                fc_parts.append("[voice_main][bgm_duck]amix=inputs=2:duration=first:normalize=0[aout]")
            else:
                fc_parts.append("[0:a][bgm]amix=inputs=2:duration=first:normalize=0[aout]")
            a_map = "[aout]"
        else:
            a_map = "0:a"

        if fc_parts:
            cmd.extend(["-filter_complex", ";".join(fc_parts)])

        cmd.extend(["-map", v_map, "-map", a_map])
        if has_ass:
            cmd.extend(["-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p"])
        else:
            cmd.extend(["-c:v", "copy"])

        if has_bgm:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-t", f"{total_dur:.3f}"])
        else:
            cmd.extend(["-c:a", "copy"])

        cmd.extend(["-movflags", "+faststart", str(output_path.resolve())])

        res = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode != 0 or not output_path.is_file() or output_path.stat().st_size == 0:
            err = (res.stderr or "Không rõ lỗi").strip()[-600:]
            return False, f"Lỗi xuất file hoàn chỉnh (phụ đề / nhạc nền):\n{err}"
        return True, ""
