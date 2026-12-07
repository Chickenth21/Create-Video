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
from app.services.comfyui_capability import ComfyUICapabilityService
from app.services.comfyui_video_service import ComfyUIVideoService
from app.services.ffmpeg_service import FFmpegService, escape_concat_path, stage_ascii_file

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


def render_character_intro_png(
    name: str,
    title: str,
    width: int,
    height: int,
    output_path: Path,
) -> tuple[str, int, int]:
    """Render ornate lower-left character intro card PNG and return (path, overlay_x, overlay_y)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    clean_name = (name or "").strip()
    clean_title = (title or "").strip()

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    font_path = _find_vietnamese_font()
    name_size = max(24, int(round(height * 0.030)))
    title_size = max(16, int(round(height * 0.019)))
    if font_path:
        name_font: ImageFont.ImageFont = ImageFont.truetype(font_path, name_size)
        title_font: ImageFont.ImageFont = ImageFont.truetype(font_path, title_size)
    else:
        name_font = ImageFont.load_default()
        title_font = ImageFont.load_default()

    max_text_w = max(240, int(width * 0.62))
    name_lines = _wrap_text_for_width(draw, clean_name, name_font, max_text_w)[:2] or [clean_name]
    title_lines = _wrap_text_for_width(draw, clean_title, title_font, max_text_w)[:2] if clean_title else []

    pad_x = max(18, int(width * 0.025))
    pad_y = max(14, int(height * 0.015))
    line_gap = 6
    bar_w = max(5, int(width * 0.006))

    text_w = 0
    total_text_h = 0
    for ln in name_lines:
        bb = draw.textbbox((0, 0), ln, font=name_font)
        text_w = max(text_w, bb[2] - bb[0])
        total_text_h += (bb[3] - bb[1]) + line_gap
    for ln in title_lines:
        bb = draw.textbbox((0, 0), ln, font=title_font)
        text_w = max(text_w, bb[2] - bb[0])
        total_text_h += (bb[3] - bb[1]) + line_gap

    box_w = min(width - 32, text_w + pad_x * 2 + bar_w + 14)
    box_h = max(48, total_text_h + pad_y * 2 - line_gap)
    box_x = max(18, int(width * 0.06))
    box_y = max(24, min(height - box_h - 24, int(height * (0.58 if height > width else 0.72))))

    draw.rounded_rectangle(
        (box_x, box_y, box_x + box_w, box_y + box_h),
        radius=10,
        fill=(10, 14, 24, 215),
        outline=(245, 158, 11, 220),
        width=2,
    )
    draw.rectangle(
        (box_x + 8, box_y + 10, box_x + 8 + bar_w, box_y + box_h - 10),
        fill=(245, 158, 11, 255),
    )

    cur_y = box_y + pad_y
    cur_x = box_x + 12 + bar_w + 8
    for ln in name_lines:
        bb = draw.textbbox((0, 0), ln, font=name_font)
        draw.text((cur_x + 1, cur_y + 1), ln, font=name_font, fill=(0, 0, 0, 180))
        draw.text((cur_x, cur_y), ln, font=name_font, fill=(253, 224, 71, 255))
        cur_y += (bb[3] - bb[1]) + line_gap
    for ln in title_lines:
        bb = draw.textbbox((0, 0), ln, font=title_font)
        draw.text((cur_x, cur_y), ln, font=title_font, fill=(226, 232, 240, 245))
        cur_y += (bb[3] - bb[1]) + line_gap

    crop_box = (box_x, box_y, box_x + box_w + 2, box_y + box_h + 2)
    cropped = canvas.crop(crop_box)
    cropped.save(output_path, format="PNG")
    return str(output_path), box_x, box_y


def _render_outro_png(outro_text: str, width: int, height: int, output_path: Path) -> str:
    """Render clean dark outro end-card PNG at exact canvas dimensions."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (width, height), (9, 12, 20))
    draw = ImageDraw.Draw(img)
    font_path = _find_vietnamese_font()
    fsize = max(32, int(round(height * 0.045)))
    font: ImageFont.ImageFont = ImageFont.truetype(font_path, fsize) if font_path else ImageFont.load_default()

    pad = max(24, int(min(width, height) * 0.06))
    draw.rounded_rectangle(
        (pad, pad, width - pad, height - pad),
        radius=16,
        outline=(217, 119, 6),
        width=3,
    )
    lines = _wrap_text_for_width(draw, (outro_text or "Còn tiếp...").strip(), font, int(width * 0.78))
    if not lines:
        lines = ["Còn tiếp..."]
    total_h = 0
    line_heights: list[int] = []
    for ln in lines:
        bb = draw.textbbox((0, 0), ln, font=font)
        lh = max(20, bb[3] - bb[1])
        line_heights.append(lh)
        total_h += lh + 12
    cur_y = max(pad, (height - total_h) // 2)
    for ln, lh in zip(lines, line_heights):
        bb = draw.textbbox((0, 0), ln, font=font)
        tw = bb[2] - bb[0]
        cur_x = max(pad, (width - tw) // 2)
        draw.text((cur_x + 2, cur_y + 2), ln, font=font, fill=(0, 0, 0))
        draw.text((cur_x, cur_y), ln, font=font, fill=(250, 204, 21))
        cur_y += lh + 12
    img.save(output_path, format="PNG")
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
    schedule: Optional[list[tuple[float, float, float]]] = None,
) -> list[tuple[float, float, str, list[dict[str, Any]]]]:
    """Collect absolute (start_sec, end_sec, text, word_timings) events across clips."""
    eff_schedule = schedule if schedule is not None else EditTimeline.compute_schedule_for(clips)
    events: list[tuple[float, float, str, list[dict[str, Any]]]] = []
    for clip, (clip_start, clip_dur, _trans) in zip(clips, eff_schedule):
        cues = clip.subtitle_cues
        if not cues and clip.dialogue.strip():
            raw_segs = split_text_to_timed_segments(clip.dialogue, max(1.0, clip_dur - 0.2))
            for seg in raw_segs:
                s = clip_start + float(seg["start"])
                e = min(clip_start + clip_dur - 0.05, clip_start + float(seg["end"]))
                txt = str(seg["text"]).strip()
                if txt and e > s + 0.08:
                    events.append((s, e, txt, []))
            continue

        for cue in cues:
            txt = cue.text.strip()
            if not txt:
                continue
            s = clip_start + max(0.0, cue.start)
            e = min(clip_start + clip_dur - 0.04, clip_start + max(cue.start + 0.2, cue.end))
            if e > s + 0.08:
                words = list(getattr(cue, "words", []) or [])
                events.append((s, e, txt, words))
    return events


def _escape_ass_text(text: str) -> str:
    return (
        text.replace("{", r"\{")
        .replace("}", r"\}")
        .replace("\r", " ")
        .replace("\n", "\\N")
    )


def _format_karaoke_ass_text(
    text: str,
    start_s: float,
    end_s: float,
    word_timings: list[dict[str, Any]],
) -> str:
    """Format ASS karaoke tags `{\\kf<cs>}` with real word timestamps or weighted fallback."""
    tokens = [w for w in text.replace("\r", " ").replace("\n", " ").split() if w]
    if not tokens:
        return _escape_ass_text(text)

    if word_timings and len(word_timings) == len(tokens):
        parts: list[str] = []
        for wt in word_timings:
            w_txt = _escape_ass_text(str(wt.get("text") or "").strip())
            if not w_txt:
                continue
            cs = max(8, int(round((float(wt.get("end", 0.0)) - float(wt.get("start", 0.0))) * 100)))
            parts.append(f"{{\\kf{cs}}}{w_txt}")
        if parts:
            return " ".join(parts)

    total_cs = max(20, int(round((end_s - start_s) * 100)))
    weights = [max(2, len(t)) for t in tokens]
    sum_w = max(1, sum(weights))
    allocated = 0
    parts = []
    for idx, (tok, wt) in enumerate(zip(tokens, weights)):
        if idx == len(tokens) - 1:
            cs = max(8, total_cs - allocated)
        else:
            cs = max(8, int(round(total_cs * wt / sum_w)))
            allocated += cs
        parts.append(f"{{\\kf{cs}}}{_escape_ass_text(tok)}")
    return " ".join(parts)


def generate_ass_subtitles(
    timeline: EditTimeline,
    output_path: Path,
    clips: Optional[list[TimelineClip]] = None,
    schedule: Optional[list[tuple[float, float, float]]] = None,
) -> bool:
    """Write styled UTF-8 ASS subtitles with Cinema Glow, Karaoke \\kf, and 9:16 Safe-Zone."""
    target_clips = clips if clips is not None else timeline.clips
    events = _collect_timed_subtitles(target_clips, schedule=schedule)
    if not events:
        return False

    w = timeline.width
    h = timeline.height
    font_size = max(24, int(round(timeline.subtitle_font_size * (h / 720.0))))
    safe_zone = (getattr(timeline, "safe_zone_profile", "none") or "none").strip().lower()
    if safe_zone == "vertical_social_9x16" and h > w:
        margin_v = max(48, int(round(h * 0.24)))
        margin_l = max(24, int(round(w * 0.08)))
        margin_r = max(48, int(round(w * 0.16)))
    else:
        margin_v = max(28, int(h * 0.065))
        margin_l = max(28, int(w * 0.05))
        margin_r = margin_l

    sub_style = (getattr(timeline, "subtitle_style", "cinema_glow") or "cinema_glow").strip().lower()
    if sub_style == "karaoke_word":
        primary_col = "&H0024BFFF"
        secondary_col = "&H00FFFFFF"
        outline_w, shadow_d = 3.2, 2.0
    elif sub_style == "cinema_glow":
        primary_col = "&H00F8FAFC"
        secondary_col = "&H0038D9F5"
        outline_w, shadow_d = 3.5, 2.5
    else:
        primary_col = "&H00FFFFFF"
        secondary_col = "&H0000FFFF"
        outline_w, shadow_d = 3.0, 1.5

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
        f"Style: Default,Segoe UI,{font_size},{primary_col},{secondary_col},&H0008080C,&H90000000,"
        f"-1,0,0,0,100,100,0,0,1,{outline_w},{shadow_d},2,{margin_l},{margin_r},{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [header]
    for start_s, end_s, text, word_timings in events:
        if sub_style == "karaoke_word":
            body = _format_karaoke_ass_text(text, start_s, end_s, word_timings)
        else:
            body = _escape_ass_text(text)
        lines.append(
            f"Dialogue: 0,{_format_ass_time(start_s)},{_format_ass_time(end_s)},Default,,0,0,0,,{body}\n"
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
    for idx, (start_s, end_s, text, _words) in enumerate(events, start=1):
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
                upscale_m = (getattr(timeline, "upscale_mode", "none") or "none").strip().lower()
                cap_workers = 2 if upscale_m in ("ffmpeg_hq", "comfyui_rife") else 4
                max_workers = min(cap_workers, max(1, os.cpu_count() or 2), total)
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

            stitch_clips = list(clips)
            stitch_segs = list(seg_paths)
            if getattr(timeline, "outro_enabled", False) and str(getattr(timeline, "outro_text", "") or "").strip():
                outro_seg = work_dir / "seg_outro.mp4"
                ok_outro, err_outro = self._render_outro_segment(
                    ffmpeg, timeline, outro_seg, work_dir, cancel_event=seg_cancel
                )
                if ok_outro and outro_seg.is_file():
                    if stitch_clips:
                        stitch_clips[-1] = TimelineClip.from_dict(stitch_clips[-1].to_dict())
                        stitch_clips[-1].transition = "fade"
                        stitch_clips[-1].transition_duration = 0.4
                    outro_dur = max(0.8, float(getattr(timeline, "outro_duration", 2.0) or 2.0))
                    stitch_clips.append(
                        TimelineClip(shot_id="outro", index=total + 1, source_type="keyframe", duration=outro_dur)
                    )
                    stitch_segs.append(outro_seg)
                elif err_outro:
                    logger.warning("Outro segment skipped: %s", err_outro)

            # Phase 2: Stitch segments with chunking + -filter_complex_script
            report("Đang ghép các cảnh & áp dụng chuyển cảnh...", 65)
            stitched = work_dir / "stitched.mp4"
            ok, err, full_schedule = self._stitch_segments(
                ffmpeg,
                timeline,
                stitch_clips,
                stitch_segs,
                stitched,
                work_dir,
                cancel_event=cancel_event,
            )
            actual_schedule = full_schedule[: len(clips)]
            if check_cancelled():
                return False, "Đã hủy quá trình dựng phim.", {}
            if not ok:
                return False, err, {}

            # Phase 3: Sidecar SRT + Burn ASS Subtitles + LUT + BGM Auto-Ducking
            report("Đang gắn phụ đề, chỉnh màu LUT, nhạc nền & xuất file...", 85)
            srt_path = out_file.with_suffix(".srt")
            if generate_srt_subtitles(timeline, srt_path, clips=clips, schedule=actual_schedule):
                artifacts["srt"] = str(srt_path)

            ass_path = work_dir / "subtitles.ass"
            has_ass = bool(
                timeline.burn_subtitles
                and generate_ass_subtitles(timeline, ass_path, clips=clips, schedule=actual_schedule)
            )
            has_bgm = bool(timeline.bgm_path and Path(timeline.bgm_path).is_file())
            has_lut = bool(getattr(timeline, "lut_path", "") and Path(timeline.lut_path).is_file())

            if has_ass or has_bgm or has_lut:
                ok, err = self._master_final(
                    ffmpeg=ffmpeg,
                    timeline=timeline,
                    clips=clips,
                    stitched_path=stitched,
                    output_path=out_file,
                    work_dir=work_dir,
                    has_ass=has_ass,
                    has_bgm=has_bgm,
                    has_lut=has_lut,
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

    def _render_outro_segment(
        self,
        ffmpeg: str,
        timeline: EditTimeline,
        seg_out: Path,
        work_dir: Path,
        cancel_event: Optional[Any] = None,
    ) -> tuple[bool, str]:
        w, h, fps = timeline.width, timeline.height, timeline.fps
        dur = max(0.8, min(6.0, float(getattr(timeline, "outro_duration", 2.0) or 2.0)))
        outro_png = _render_outro_png(
            getattr(timeline, "outro_text", "Còn tiếp..."),
            w,
            h,
            work_dir / "outro_card.png",
        )
        cmd = [
            ffmpeg,
            "-y",
            "-loop",
            "1",
            "-t",
            f"{dur:.3f}",
            "-i",
            outro_png,
            "-f",
            "lavfi",
            "-t",
            f"{dur:.3f}",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-filter_complex",
            f"[0:v]fps={fps},setsar=1,fade=t=in:st=0:d=0.35,format=yuv420p[vout];"
            f"[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo,atrim=0:{dur:.3f}[aout]",
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-r",
            str(fps),
            "-t",
            f"{dur:.3f}",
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
        rc, err_txt, cancelled = self._run_ffmpeg(cmd, cancel_event=cancel_event)
        if cancelled:
            return False, "Đã hủy Outro."
        if rc != 0 or not seg_out.is_file() or seg_out.stat().st_size == 0:
            return False, (err_txt or "").strip()[-400:]
        return True, ""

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

        upscale_mode = (getattr(timeline, "upscale_mode", "none") or "none").strip().lower()
        effective_media = clip.media_path

        # Optional ComfyUI RIFE 60fps upscale for AI video clips
        if clip.source_type == "video" and upscale_mode == "comfyui_rife":
            try:
                base_vid_url = self.config.comfyui_video_url or self.config.comfyui_url
                caps = ComfyUICapabilityService.probe(base_vid_url, timeout=5)
                if caps.reachable and caps.has_rife:
                    rife_out = work_dir / f"rife_{idx:03d}.mp4"
                    ComfyUIVideoService(self.config).upscale_rife(
                        Path(clip.media_path), rife_out, target_fps=fps, cancel_event=cancel_event
                    )
                    if rife_out.is_file() and rife_out.stat().st_size > 0:
                        effective_media = str(rife_out)
                else:
                    upscale_mode = "ffmpeg_hq"
            except Exception as exc:
                logger.warning("ComfyUI RIFE skipped for clip #%s (%s); using ffmpeg_hq.", clip.index, exc)
                upscale_mode = "ffmpeg_hq"

        staged_media = stage_ascii_file(Path(effective_media), work_dir, f"src_{idx:03d}")
        media_input_str = str(staged_media)

        cmd: list[str] = [ffmpeg, "-y"]
        v_filters: list[str] = []
        speed = 1.0

        if clip.source_type == "keyframe":
            kb = clip.ken_burns if clip.ken_burns in ("none", "zoom_in", "zoom_out", "pan_left", "pan_right") else "zoom_in"
            if kb == "none":
                cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", media_input_str])
                v_filters.append(
                    f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps}"
                )
            else:
                up_w, up_h = w * 2, h * 2
                cmd.extend(["-i", media_input_str])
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
            actual_dur = probe_media_duration(str(staged_media), self.config)
            if actual_dur > 0:
                effective_src = max(0.25, actual_dur - trim_start - trim_end)
                if trim_start > 0 or trim_end > 0:
                    cmd.extend(["-t", f"{effective_src:.6f}"])
            else:
                effective_src = exact_dur
            cmd.extend(["-i", media_input_str])

            speed = max(0.25, min(4.0, float(clip.speed or 1.0)))
            played_src = effective_src / speed

            if abs(speed - 1.0) > 0.01:
                v_filters.append(f"setpts=PTS/{speed:.4f}")
            v_filters.append(
                f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
            )
            if upscale_mode == "ffmpeg_hq":
                v_filters.append(
                    f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
                )
            else:
                v_filters.append(f"fps={fps}")
            if played_src < exact_dur - 0.05:
                pad_d = round(exact_dur - played_src + 0.1, 3)
                v_filters.append(f"tpad=stop_mode=clone:stop_duration={pad_d:.3f}")
            v_filters.append(f"fps={fps},setpts=PTS-STARTPTS,format=yuv420p")

        has_tts = bool(clip.audio_path and Path(clip.audio_path).is_file())
        has_src_audio = (
            not has_tts
            and clip.source_type == "video"
            and _media_has_audio(str(staged_media), self.config)
        )

        # Input index tracking
        next_input_idx = 1

        vfx_input_idx: Optional[int] = None
        vfx_raw = str(getattr(clip, "vfx_overlay_path", "") or "")
        if vfx_raw and Path(vfx_raw).is_file():
            staged_vfx = stage_ascii_file(Path(vfx_raw), work_dir, f"vfx_{idx:03d}")
            vfx_ext = staged_vfx.suffix.lower()
            if vfx_ext in (".png", ".jpg", ".jpeg", ".webp"):
                cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", str(staged_vfx)])
            else:
                cmd.extend(["-stream_loop", "-1", "-t", f"{exact_dur:.6f}", "-i", str(staged_vfx)])
            vfx_input_idx = next_input_idx
            next_input_idx += 1

        hud_input_idx: Optional[int] = None
        hud_x, hud_y = 0, 0
        if timeline.burn_hud and clip.hud_text.strip():
            hud_png = work_dir / f"hud_{idx:03d}.png"
            hud_path, hud_x, hud_y = render_hud_overlay_cropped(clip.hud_text, w, h, hud_png)
            cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", hud_path])
            hud_input_idx = next_input_idx
            next_input_idx += 1

        intro_input_idx: Optional[int] = None
        intro_x, intro_y = 0, 0
        intro_name = str(getattr(clip, "intro_card_name", "") or "").strip()
        if intro_name:
            intro_png = work_dir / f"intro_{idx:03d}.png"
            intro_path, intro_x, intro_y = render_character_intro_png(
                intro_name,
                str(getattr(clip, "intro_card_title", "") or ""),
                w,
                h,
                intro_png,
            )
            cmd.extend(["-loop", "1", "-t", f"{exact_dur:.6f}", "-i", intro_path])
            intro_input_idx = next_input_idx
            next_input_idx += 1

        audio_input_idx: Optional[int] = None
        if has_tts:
            staged_tts = stage_ascii_file(Path(clip.audio_path), work_dir, f"tts_{idx:03d}")
            cmd.extend(["-i", str(staged_tts)])
            audio_input_idx = next_input_idx
            next_input_idx += 1
        elif not has_src_audio:
            cmd.extend(["-f", "lavfi", "-t", f"{exact_dur:.6f}", "-i", "anullsrc=r=48000:cl=stereo"])
            audio_input_idx = next_input_idx
            next_input_idx += 1

        sfx_input_idx: Optional[int] = None
        sfx_raw = str(getattr(clip, "sfx_path", "") or "")
        if sfx_raw and Path(sfx_raw).is_file():
            staged_sfx = stage_ascii_file(Path(sfx_raw), work_dir, f"sfx_{idx:03d}")
            cmd.extend(["-i", str(staged_sfx)])
            sfx_input_idx = next_input_idx
            next_input_idx += 1

        # Build filter_complex
        fc_parts: list[str] = [f"[0:v]{','.join(v_filters)}[v0]"]
        cur_v = "[v0]"

        if vfx_input_idx is not None:
            bmode = getattr(clip, "vfx_blend_mode", "screen") or "screen"
            if bmode not in ("screen", "lighten", "overlay"):
                bmode = "screen"
            bop = max(0.0, min(1.0, float(getattr(clip, "vfx_opacity", 0.70))))
            fc_parts.append(
                f"[{vfx_input_idx}:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
                f"crop={w}:{h},fps={fps},setsar=1,format=yuv420p[vvfx]"
            )
            fc_parts.append(
                f"{cur_v}[vvfx]blend=all_mode={bmode}:all_opacity={bop:.2f},format=yuv420p[vb]"
            )
            cur_v = "[vb]"

        if hud_input_idx is not None:
            hud_end = max(0.5, exact_dur - 0.15)
            fc_parts.append(
                f"{cur_v}[{hud_input_idx}:v]overlay={hud_x}:{hud_y}:enable='between(t,0.15,{hud_end:.3f})'[vhud]"
            )
            cur_v = "[vhud]"

        if intro_input_idx is not None:
            intro_end = max(0.6, min(2.8, exact_dur * 0.75))
            fc_parts.append(
                f"{cur_v}[{intro_input_idx}:v]overlay={intro_x}:{intro_y}:enable='between(t,0.10,{intro_end:.3f})'[vintro]"
            )
            cur_v = "[vintro]"

        fc_parts.append(f"{cur_v}null[vout]")

        base_a_label = "[amain]"
        if has_tts and audio_input_idx is not None:
            fc_parts.append(
                f"[{audio_input_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"apad=whole_dur={exact_dur:.6f},atrim=0:{exact_dur:.6f},asetpts=PTS-STARTPTS{base_a_label}"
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
            fc_parts.append(f"[0:a]{','.join(src_a_steps)}{base_a_label}")
        else:
            fc_parts.append(
                f"[{audio_input_idx}:a]aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{exact_dur:.6f},asetpts=PTS-STARTPTS{base_a_label}"
            )

        if sfx_input_idx is not None:
            sfx_vol = max(0.0, min(1.5, float(getattr(clip, "sfx_volume", 0.65))))
            sfx_off_ms = max(0, int(round(float(getattr(clip, "sfx_offset", 0.0)) * 1000)))
            sfx_steps = [
                "aresample=48000",
                "aformat=sample_fmts=fltp:channel_layouts=stereo",
                f"volume={sfx_vol:.2f}",
            ]
            if sfx_off_ms > 0:
                sfx_steps.append(f"adelay={sfx_off_ms}|{sfx_off_ms}")
            sfx_steps.extend([
                f"apad=whole_dur={exact_dur:.6f}",
                f"atrim=0:{exact_dur:.6f}",
                "asetpts=PTS-STARTPTS",
            ])
            fc_parts.append(f"[{sfx_input_idx}:a]{','.join(sfx_steps)}[asfx]")
            fc_parts.append(f"{base_a_label}[asfx]amix=inputs=2:duration=first:normalize=0[aout]")
        else:
            fc_parts.append(f"{base_a_label}anull[aout]")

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

    def _stitch_single_chunk(
        self,
        ffmpeg: str,
        fps: int,
        clips: list[TimelineClip],
        seg_paths: list[Path],
        schedule: list[tuple[float, float, float]],
        out_path: Path,
        work_dir: Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, list[tuple[float, float, float]]]:
        """Stitch <= 16 uniform segments via fast concat or chunked inline -filter_complex."""
        if len(seg_paths) == 1:
            shutil.copy2(seg_paths[0], out_path)
            d0 = max(0.5, _probe_video_duration(str(seg_paths[0]), self.config) or schedule[0][1])
            return True, "", [(0.0, d0, 0.0)]

        has_transitions = any(trans > 0.0 for _, _, trans in schedule[:-1])
        seg_v_durs = [
            max(0.5, _probe_video_duration(str(sp), self.config) or schedule[i][1])
            for i, sp in enumerate(seg_paths)
        ]

        if not has_transitions:
            list_file = work_dir / f"{out_path.stem}_concat.txt"
            list_lines = [f"file '{escape_concat_path(sp)}'\n" for sp in seg_paths]
            list_file.write_text("".join(list_lines), encoding="utf-8")
            rc, err_txt, cancelled = self._run_ffmpeg(
                [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(out_path)],
                cancel_event=cancel_event,
            )
            if cancelled:
                return False, "Đã hủy quá trình dựng phim.", []
            if rc == 0 and out_path.is_file() and out_path.stat().st_size > 0:
                actual_sched: list[tuple[float, float, float]] = []
                cur_t = 0.0
                for d in seg_v_durs:
                    actual_sched.append((cur_t, d, 0.0))
                    cur_t += d
                return True, "", actual_sched
            err = err_txt.strip()[-500:] or "Lỗi ghép concat"
            return False, f"FFmpeg ghép video thất bại:\n{err}", []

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
                out_path.name,
            ]
        )

        rc, err_txt, cancelled = self._run_ffmpeg(cmd, cwd=str(work_dir), cancel_event=cancel_event)
        if cancelled:
            return False, "Đã hủy quá trình dựng phim.", []
        if rc != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
            err = err_txt.strip()[-600:] or "Không rõ lỗi"
            return False, f"Lỗi ghép chuyển cảnh ({out_path.name}):\n{err}", []
        return True, "", actual_sched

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
        fps = max(1, int(timeline.fps or 24))
        chunk_size = 16

        if len(seg_paths) <= chunk_size or not any(t > 0.0 for _, _, t in schedule[:-1]):
            return self._stitch_single_chunk(
                ffmpeg, fps, clips, seg_paths, schedule, stitched_out, work_dir, cancel_event
            )

        # Hierarchically stitch chunks of 16 segments so 120-shot timelines never overflow RAM or CLI length
        chunk_files: list[Path] = []
        chunk_virtual_clips: list[TimelineClip] = []
        chunk_rel_schedules: list[list[tuple[float, float, float]]] = []

        for c_idx, start_i in enumerate(range(0, len(seg_paths), chunk_size)):
            end_i = min(len(seg_paths), start_i + chunk_size)
            sub_clips = clips[start_i:end_i]
            sub_segs = seg_paths[start_i:end_i]
            sub_sched = EditTimeline.compute_schedule_for(sub_clips)
            c_out = work_dir / f"chunk_{c_idx:03d}.mp4"
            ok, err, rel_sched = self._stitch_single_chunk(
                ffmpeg,
                fps,
                sub_clips,
                sub_segs,
                sub_sched,
                c_out,
                work_dir,
                cancel_event,
            )
            if not ok:
                return False, err, []
            chunk_files.append(c_out)
            chunk_rel_schedules.append(rel_sched)
            chunk_dur = rel_sched[-1][0] + rel_sched[-1][1]
            seam_clip = TimelineClip.from_dict(sub_clips[-1].to_dict())
            chunk_virtual_clips.append(
                TimelineClip(
                    shot_id=f"chunk_{c_idx}",
                    index=c_idx + 1,
                    source_type="video",
                    duration=round(chunk_dur, 3),
                    transition=seam_clip.transition if end_i < len(seg_paths) else "cut",
                    transition_duration=seam_clip.transition_duration if end_i < len(seg_paths) else 0.0,
                )
            )

        seam_sched_in = EditTimeline.compute_schedule_for(chunk_virtual_clips)
        ok, err, seam_actual = self._stitch_single_chunk(
            ffmpeg,
            fps,
            chunk_virtual_clips,
            chunk_files,
            seam_sched_in,
            stitched_out,
            work_dir,
            cancel_event,
        )
        if not ok:
            return False, err, []

        merged_sched: list[tuple[float, float, float]] = []
        for c_idx, rel_sched in enumerate(chunk_rel_schedules):
            chunk_offset = seam_actual[c_idx][0]
            chunk_seam_trans = seam_actual[c_idx][2]
            for r_idx, (r_start, r_dur, r_trans) in enumerate(rel_sched):
                eff_trans = chunk_seam_trans if r_idx == len(rel_sched) - 1 else r_trans
                merged_sched.append((round(chunk_offset + r_start, 3), r_dur, eff_trans))
        return True, "", merged_sched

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
        has_lut: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str]:
        total_dur = max(1.0, _probe_video_duration(str(stitched_path), self.config) or EditTimeline.compute_schedule_for(clips)[-1][0] + clips[-1].duration)
        cmd: list[str] = [ffmpeg, "-y", "-i", stitched_path.name]
        if has_bgm:
            cmd.extend(["-stream_loop", "-1", "-i", str(Path(timeline.bgm_path).resolve())])

        fc_parts: list[str] = []
        cur_v = "[0:v]"
        reencode_video = bool(has_ass or has_lut)

        if has_lut:
            staged_lut = stage_ascii_file(Path(timeline.lut_path), work_dir, "grade_lut")
            lut_intensity = max(0.0, min(1.0, float(getattr(timeline, "lut_intensity", 0.85))))
            if lut_intensity >= 0.99:
                fc_parts.append(f"{cur_v}lut3d=file='{staged_lut.name}',format=yuv420p[vlut]")
                cur_v = "[vlut]"
            elif lut_intensity > 0.01:
                fc_parts.append(f"{cur_v}split[v_orig][v_grade_in]")
                fc_parts.append(f"[v_grade_in]lut3d=file='{staged_lut.name}',format=yuv420p[v_graded]")
                fc_parts.append(
                    f"[v_orig][v_graded]blend=all_expr='A*(1-{lut_intensity:.2f})+B*{lut_intensity:.2f}',format=yuv420p[vlut]"
                )
                cur_v = "[vlut]"

        if has_ass:
            fc_parts.append(f"{cur_v}ass=subtitles.ass[vout]")
            v_map = "[vout]"
        elif reencode_video:
            fc_parts.append(f"{cur_v}null[vout]")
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
        if reencode_video:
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
            return False, f"Lỗi xuất file hoàn chỉnh (phụ đề / LUT / nhạc nền):\n{err}"
        return True, ""
