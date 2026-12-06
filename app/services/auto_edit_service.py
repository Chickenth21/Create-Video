"""Auto-Edit rendering engine: Animatic / Final FFmpeg assembly, Ken Burns, HUD overlay, ASS/SRT subtitles, and BGM ducking."""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image, ImageDraw, ImageFont

from app.config import AppConfig, PROJECT_ROOT, resolve_ffprobe_path
from app.core.timeline import EditTimeline, TimelineClip
from app.providers.tts_provider import split_text_to_timed_segments
from app.services.ffmpeg_service import FFmpegService, escape_concat_path

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PROBE_CACHE: dict[tuple[str, int, int, str], dict[str, Any]] = {}
_PROBE_CACHE_LOCK = threading.Lock()


@functools.lru_cache(maxsize=1)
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


def _draw_hud_canvas(
    hud_text: str,
    width: int,
    height: int,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Build transparent RGBA HUD banner and return (canvas, tight_crop_bbox)."""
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

    for expand, alpha in ((6, 35), (3, 75)):
        draw.rounded_rectangle(
            [x1 - expand, y1 - expand, x2 + expand, y2 + expand],
            radius=radius + expand,
            outline=(56, 189, 248, alpha),
            width=3,
        )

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

    bar_w = min(box_w // 3, 140)
    bar_x1 = (width - bar_w) // 2
    draw.rectangle([bar_x1, y1 - 2, bar_x1 + bar_w, y1 + 2], fill=(250, 204, 21, 245))

    cur_y = y1 + pad_y
    for ln, lh in zip(lines, line_heights):
        bbox = draw.textbbox((0, 0), ln, font=font)
        lw = bbox[2] - bbox[0]
        tx = (width - lw) // 2
        draw.text((tx + 2, cur_y + 2), ln, font=font, fill=(0, 0, 0, 220))
        draw.text((tx, cur_y), ln, font=font, fill=(254, 240, 138, 255))
        cur_y += lh + line_gap

    crop_box = (
        max(0, x1 - 10),
        max(0, y1 - 10),
        min(width, x2 + 10),
        min(height, y2 + 10),
    )
    return canvas, crop_box


def render_hud_overlay_png(
    hud_text: str,
    width: int,
    height: int,
    output_path: Path,
) -> str:
    """Render a transparent RGBA PNG featuring a glowing System HUD banner."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas, _crop_box = _draw_hud_canvas(hud_text, width, height)
    canvas.save(output_path, format="PNG")
    return str(output_path)


def render_hud_overlay_cropped(
    hud_text: str,
    width: int,
    height: int,
    output_path: Path,
) -> tuple[str, int, int]:
    """Render tightly cropped HUD PNG and return (path, overlay_x, overlay_y)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas, crop_box = _draw_hud_canvas(hud_text, width, height)
    cropped = canvas.crop(crop_box)
    cropped.save(output_path, format="PNG")
    return str(output_path), crop_box[0], crop_box[1]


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
    schedule: Optional[list[tuple[float, float, float]]] = None,
) -> list[tuple[float, float, str]]:
    """Collect absolute (start_sec, end_sec, text) subtitle events across clips."""
    eff_schedule = schedule if schedule is not None else EditTimeline.compute_schedule_for(clips)
    events: list[tuple[float, float, str]] = []
    for clip, (clip_start, clip_dur, _trans) in zip(clips, eff_schedule):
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
    schedule: Optional[list[tuple[float, float, float]]] = None,
) -> bool:
    """Write styled UTF-8 ASS subtitles aligned to the timeline schedule."""
    target_clips = clips if clips is not None else timeline.clips
    events = _collect_timed_subtitles(target_clips, schedule=schedule)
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
        safe_txt = (
            text.replace("{", r"\{")
            .replace("}", r"\}")
            .replace("\r", " ")
            .replace("\n", "\\N")
        )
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
    schedule: Optional[list[tuple[float, float, float]]] = None,
) -> bool:
    """Write standard UTF-8 SRT subtitles aligned to the timeline schedule."""
    target_clips = clips if clips is not None else timeline.clips
    events = _collect_timed_subtitles(target_clips, schedule=schedule)
    if not events:
        return False

    blocks: list[str] = []
    for idx, (start_s, end_s, text) in enumerate(events, start=1):
        blocks.append(f"{idx}\n{_format_srt_time(start_s)} --> {_format_srt_time(end_s)}\n{text}\n")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(blocks), encoding="utf-8")
    return True


def _probe_media_info(media_path: str, config: AppConfig) -> dict[str, Any]:
    """Probe format duration, video stream duration, and audio presence in one cached call."""
    empty = {"format_duration": 0.0, "video_duration": 0.0, "has_audio": False}
    if not media_path:
        return empty
    p = Path(media_path)
    if not p.is_file():
        return empty

    try:
        st = p.stat()
        mtime_ns = st.st_mtime_ns
        fsize = st.st_size
    except OSError:
        return empty

    ffprobe = resolve_ffprobe_path(config) or ""
    cache_key = (str(p.resolve()), mtime_ns, fsize, ffprobe)
    with _PROBE_CACHE_LOCK:
        cached = _PROBE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    info = dict(empty)
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-show_format",
                    "-show_streams",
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
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                fmt = data.get("format") or {}
                try:
                    fd = float(fmt.get("duration") or 0.0)
                    if fd > 0:
                        info["format_duration"] = round(fd, 6)
                except (TypeError, ValueError):
                    pass
                for s in data.get("streams") or []:
                    ctype = str(s.get("codec_type") or "").lower()
                    if ctype == "video" and info["video_duration"] <= 0:
                        try:
                            vd = float(s.get("duration") or 0.0)
                            if vd > 0:
                                info["video_duration"] = round(vd, 6)
                        except (TypeError, ValueError):
                            pass
                    elif ctype == "audio":
                        info["has_audio"] = True
        except Exception:
            pass

    if info["format_duration"] <= 0:
        ffmpeg = FFmpegService(config).get_path()
        if ffmpeg:
            try:
                res = subprocess.run(
                    [ffmpeg, "-i", media_path],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                    creationflags=_CREATE_NO_WINDOW,
                )
                stderr = res.stderr or ""
                m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
                if m:
                    h, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
                    info["format_duration"] = round(h * 3600 + mins * 60 + secs, 3)
                if re.search(r"Stream\s+#\d+:\d+.*Audio:", stderr):
                    info["has_audio"] = True
            except Exception:
                pass

    if info["video_duration"] <= 0 and info["format_duration"] > 0:
        info["video_duration"] = info["format_duration"]

    with _PROBE_CACHE_LOCK:
        if len(_PROBE_CACHE) >= 512:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[cache_key] = info
    return info


def probe_media_duration(media_path: str, config: AppConfig) -> float:
    """Probe duration of a video or audio file in seconds."""
    return round(_probe_media_info(media_path, config)["format_duration"], 3)


def _probe_video_duration(media_path: str, config: AppConfig) -> float:
    """Probe the exact encoded video stream duration in seconds."""
    return _probe_media_info(media_path, config)["video_duration"]


def _media_has_audio(media_path: str, config: AppConfig) -> bool:
    return bool(_probe_media_info(media_path, config)["has_audio"])


class AutoEditService:
    """Renders an EditTimeline (Animatic or Final) into a complete MP4 + SRT via FFmpeg."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    @staticmethod
    def _build_atempo_chain(speed: float) -> list[str]:
        filters: list[str] = []
        rem = max(0.25, min(4.0, float(speed or 1.0)))
        while rem > 2.0:
            filters.append("atempo=2.0")
            rem /= 2.0
        while rem < 0.5:
            filters.append("atempo=0.5")
            rem /= 0.5
        if abs(rem - 1.0) > 0.005:
            filters.append(f"atempo={rem:.4f}")
        return filters

    @staticmethod
    def _run_ffmpeg(
        cmd: list[str],
        cwd: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        timeout: int = 900,
    ) -> tuple[int, str, bool]:
        """Execute an FFmpeg command via Popen with live stderr draining and cancel/timeout handling."""
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        err_chunks: list[str] = []

        def _drain_stderr() -> None:
            if not proc.stderr:
                return
            try:
                for line in proc.stderr:
                    err_chunks.append(line)
                    if len(err_chunks) > 250:
                        del err_chunks[: len(err_chunks) - 250]
            except Exception:
                pass

        reader = threading.Thread(target=_drain_stderr, daemon=True)
        reader.start()
        start_ts = time.monotonic()
        cancelled = False

        def _kill_proc() -> None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                else:
                    proc.kill()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    _kill_proc()
                    break
                if time.monotonic() - start_ts > timeout:
                    _kill_proc()
                    err_chunks.append(f"\nFFmpeg timeout after {timeout}s.")
                    return -1, "".join(err_chunks), False
                if cancel_event is not None:
                    cancel_event.wait(0.25)
                else:
                    time.sleep(0.25)
        finally:
            reader.join(timeout=2.0)
            if proc.stderr:
                try:
                    proc.stderr.close()
                except Exception:
                    pass

        return (proc.returncode if proc.returncode is not None else -1), "".join(err_chunks), cancelled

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
        work_dir = out_file.parent / f"_work_autoedit_{uuid.uuid4().hex[:10]}"
        work_dir.mkdir(parents=True, exist_ok=True)

        artifacts: dict[str, str] = {}
        try:
            total = len(clips)
            seg_paths: list[Path] = [work_dir / f"seg_{idx:03d}.mp4" for idx in range(total)]

            # Phase 1: Normalize every clip into uniform H.264/AAC MP4 segments (parallelized)
            local_cancel = threading.Event()
            if cancel_event and cancel_event.is_set():
                local_cancel.set()

            class _CombinedCancel:
                def is_set(self) -> bool:
                    return local_cancel.is_set() or bool(cancel_event and cancel_event.is_set())

                def wait(self, sec: float) -> bool:
                    deadline = time.monotonic() + sec
                    while time.monotonic() < deadline:
                        if self.is_set():
                            return True
                        time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
                    return self.is_set()

            seg_cancel: Any = _CombinedCancel()

            if total == 1:
                report("Đang xử lý cảnh 1/1...", 15)
                ok, err = self._render_segment(
                    ffmpeg, timeline, clips[0], seg_paths[0], work_dir, 0, cancel_event=seg_cancel
                )
                if check_cancelled():
                    return False, "Đã hủy quá trình dựng phim.", {}
                if not ok:
                    return False, err, {}
            else:
                max_workers = min(4, max(1, os.cpu_count() or 2), total)
                done_count = 0
                progress_lock = threading.Lock()
                report(f"Đang xử lý song song {total} cảnh ({max_workers} luồng)...", 10)
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = {
                        pool.submit(
                            self._render_segment,
                            ffmpeg,
                            timeline,
                            clip,
                            seg_paths[idx],
                            work_dir,
                            idx,
                            seg_cancel,
                        ): idx
                        for idx, clip in enumerate(clips)
                    }
                    first_error: Optional[str] = None
                    for fut in as_completed(futures):
                        ok, err = fut.result()
                        if not ok:
                            if first_error is None:
                                first_error = err
                            local_cancel.set()
                            for pending_fut in futures:
                                pending_fut.cancel()
                            break
                        with progress_lock:
                            done_count += 1
                            pct = 10 + int(50 * done_count / max(1, total))
                            report(f"Đã xử lý {done_count}/{total} cảnh...", pct)

                if check_cancelled():
                    return False, "Đã hủy quá trình dựng phim.", {}
                if first_error:
                    return False, first_error, {}

            if check_cancelled():
                return False, "Đã hủy quá trình dựng phim.", {}

            # Phase 2: Stitch segments with cut / fade / dissolve
            report("Đang ghép các cảnh & áp dụng chuyển cảnh...", 65)
            stitched = work_dir / "stitched.mp4"
            ok, err, actual_schedule = self._stitch_segments(
                ffmpeg,
                timeline,
                clips,
                seg_paths,
                stitched,
                work_dir,
                cancel_event=cancel_event,
            )
            if check_cancelled():
                return False, "Đã hủy quá trình dựng phim.", {}
            if not ok:
                return False, err, {}

            # Phase 3: Sidecar SRT + Burn ASS Subtitles + BGM Auto-Ducking
            report("Đang gắn phụ đề, nhạc nền & xuất file hoàn chỉnh...", 85)
            srt_path = out_file.with_suffix(".srt")
            if generate_srt_subtitles(timeline, srt_path, clips=clips, schedule=actual_schedule):
                artifacts["srt"] = str(srt_path)

            ass_path = work_dir / "subtitles.ass"
            has_ass = bool(
                timeline.burn_subtitles
                and generate_ass_subtitles(timeline, ass_path, clips=clips, schedule=actual_schedule)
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
                    cancel_event=cancel_event,
                )
                if check_cancelled():
                    return False, "Đã hủy quá trình dựng phim.", {}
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
        cancel_event: Optional[Any] = None,
    ) -> tuple[bool, str]:
        w, h, fps = timeline.width, timeline.height, timeline.fps
        dur = max(1.0, float(clip.duration or 4.0))
        frames = max(fps, int(round(dur * fps)))
        exact_dur = frames / float(fps)

        cmd: list[str] = [ffmpeg, "-y"]
        v_filters: list[str] = []
        speed = 1.0

        if clip.source_type == "keyframe":
            kb = clip.ken_burns if clip.ken_burns in ("none", "zoom_in", "zoom_out", "pan_left", "pan_right") else "zoom_in"
            if kb == "none":
                cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", clip.media_path])
                v_filters.append(
                    f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps}"
                )
            else:
                up_w, up_h = w * 2, h * 2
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
                else:
                    v_filters.append(
                        f"zoompan=z='1.12':"
                        f"x='(iw-iw/zoom)*(on/{frames})':y='ih/2-(ih/zoom/2)':"
                        f"d={frames}:s={w}x{h}:fps={fps}"
                    )
            v_filters.append(f"fps={fps},setsar=1,setpts=PTS-STARTPTS,format=yuv420p")
        else:
            trim_start = max(0.0, float(clip.trim_start or 0.0))
            trim_end = max(0.0, float(clip.trim_end or 0.0))
            if trim_start > 0:
                cmd.extend(["-ss", f"{trim_start:.3f}"])
            actual_dur = probe_media_duration(clip.media_path, self.config)
            if actual_dur > 0:
                effective_src = max(0.25, actual_dur - trim_start - trim_end)
                if trim_start > 0 or trim_end > 0:
                    cmd.extend(["-t", f"{effective_src:.6f}"])
            else:
                effective_src = exact_dur
            cmd.extend(["-i", clip.media_path])

            speed = max(0.25, min(4.0, float(clip.speed or 1.0)))
            played_src = effective_src / speed

            if abs(speed - 1.0) > 0.01:
                v_filters.append(f"setpts=PTS/{speed:.4f}")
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
        hud_x, hud_y = 0, 0
        if timeline.burn_hud and clip.hud_text.strip():
            hud_png = work_dir / f"hud_{idx:03d}.png"
            hud_path, hud_x, hud_y = render_hud_overlay_cropped(clip.hud_text, w, h, hud_png)
            cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", hud_path])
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
                f"[vbase][{hud_input_idx}:v]overlay={hud_x}:{hud_y}:enable='between(t,0.15,{hud_end:.3f})'[vout]"
            )
        else:
            fc_parts.append("[vbase]null[vout]")

        if has_tts and audio_input_idx is not None:
            fc_parts.append(
                f"[{audio_input_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad=whole_dur={exact_dur:.6f},atrim=0:{exact_dur:.6f},asetpts=PTS-STARTPTS[aout]"
            )
        elif has_src_audio:
            src_a_steps = self._build_atempo_chain(speed) if abs(speed - 1.0) > 0.01 else []
            src_a_steps.extend([
                "aresample=48000",
                "aformat=sample_fmts=fltp:channel_layouts=stereo",
                f"apad=whole_dur={exact_dur:.6f}",
                f"atrim=0:{exact_dur:.6f}",
                "asetpts=PTS-STARTPTS",
            ])
            fc_parts.append(f"[0:a]{','.join(src_a_steps)}[aout]")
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

        rc, err_txt, cancelled = self._run_ffmpeg(cmd, cancel_event=cancel_event)
        if cancelled:
            return False, "Đã hủy quá trình dựng phim."
        if rc != 0 or not seg_out.is_file() or seg_out.stat().st_size == 0:
            err = err_txt.strip()[-600:] or "Không rõ lỗi"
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
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, list[tuple[float, float, float]]]:
        schedule = EditTimeline.compute_schedule_for(clips)
        if len(seg_paths) == 1:
            shutil.copy2(seg_paths[0], stitched_out)
            d0 = max(0.5, _probe_video_duration(str(seg_paths[0]), self.config) or schedule[0][1])
            return True, "", [(0.0, d0, 0.0)]

        has_transitions = any(trans > 0.0 for _, _, trans in schedule[:-1])
        seg_v_durs = [
            max(0.5, _probe_video_duration(str(sp), self.config) or schedule[i][1])
            for i, sp in enumerate(seg_paths)
        ]

        if not has_transitions:
            list_file = work_dir / "concat_list.txt"
            list_lines = [
                f"file '{escape_concat_path(sp)}'\n"
                for sp in seg_paths
            ]
            list_file.write_text("".join(list_lines), encoding="utf-8")
            rc, err_txt, cancelled = self._run_ffmpeg(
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
                cancel_event=cancel_event,
            )
            if cancelled:
                return False, "Đã hủy quá trình dựng phim.", []
            if rc == 0 and stitched_out.is_file() and stitched_out.stat().st_size > 0:
                actual_sched: list[tuple[float, float, float]] = []
                cur_t = 0.0
                for d in seg_v_durs:
                    actual_sched.append((cur_t, d, 0.0))
                    cur_t += d
                return True, "", actual_sched
            err = err_txt.strip()[-500:] or "Lỗi ghép concat"
            return False, f"FFmpeg ghép video thất bại:\n{err}", []

        fps = max(1, int(timeline.fps or 24))
        tb = fps * 1000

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
                f"apad=whole_dur={seg_v_durs[idx_in]:.6f},atrim=0:{seg_v_durs[idx_in]:.6f},asetpts=PTS-STARTPTS[ain{idx_in}]"
            )

        cur_v = "[vin0]"
        cur_a = "[ain0]"
        accumulated_dur = seg_v_durs[0]
        cur_starts: list[float] = [0.0]
        actual_sched = []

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
                actual_sched.append((cur_starts[i - 1], seg_v_durs[i - 1], xf_dur))
                cur_starts.append(offset)
                accumulated_dur = offset + dur_i
            else:
                filter_lines.append(
                    f"{cur_v}{cur_a}[vin{i}][ain{i}]concat=n=2:v=1:a=1[vc{i}][ac{i}]"
                )
                filter_lines.append(f"[vc{i}]fps={fps},settb=1/{tb}{next_v}")
                filter_lines.append(f"[ac{i}]anull{next_a}")
                actual_sched.append((cur_starts[i - 1], seg_v_durs[i - 1], 0.0))
                cur_starts.append(accumulated_dur)
                accumulated_dur = accumulated_dur + dur_i

            cur_v = next_v
            cur_a = next_a

        actual_sched.append((cur_starts[-1], seg_v_durs[-1], 0.0))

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

        rc, err_txt, cancelled = self._run_ffmpeg(cmd, cwd=str(work_dir), cancel_event=cancel_event)
        if cancelled:
            return False, "Đã hủy quá trình dựng phim.", []
        if rc != 0 or not stitched_out.is_file() or stitched_out.stat().st_size == 0:
            err = err_txt.strip()[-600:] or "Không rõ lỗi"
            return False, f"Lỗi ghép chuyển cảnh (xfade):\n{err}", []
        return True, "", actual_sched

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
        cancel_event: Optional[threading.Event] = None,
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

        rc, err_txt, cancelled = self._run_ffmpeg(cmd, cwd=str(work_dir), cancel_event=cancel_event)
        if cancelled:
            return False, "Đã hủy quá trình dựng phim."
        if rc != 0 or not output_path.is_file() or output_path.stat().st_size == 0:
            err = err_txt.strip()[-600:] or "Không rõ lỗi"
            return False, f"Lỗi xuất file hoàn chỉnh (phụ đề / nhạc nền):\n{err}"
        return True, ""
