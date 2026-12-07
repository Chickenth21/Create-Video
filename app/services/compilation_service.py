"""Multi-episode compilation service: merge episodes + divider title cards + chapter markers."""

from __future__ import annotations

import logging
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageFont

from app.config import AppConfig, resolve_ffmpeg_path
from app.core.project_store import get_compilations_dir, load_project, load_timeline, save_project
from app.core.timeline import build_timeline_from_project
from app.services.auto_edit_service import (
    _collect_timed_subtitles,
    _find_vietnamese_font,
    _format_srt_time,
    _wrap_text_for_width,
)
from app.services.ffmpeg_service import FFmpegService, probe_stream_info

logger = logging.getLogger(__name__)
_CREATE_NO_WINDOW = getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0)
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def _parse_srt_blocks(srt_text: str) -> list[tuple[float, float, str]]:
    """Parse standard SRT blocks into (start_sec, end_sec, text) tuples."""
    blocks = re.split(r"\r?\n\s*\r?\n", (srt_text or "").strip())
    parsed: list[tuple[float, float, str]] = []
    for blk in blocks:
        lines = [ln.rstrip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = 0
        if "-->" not in lines[0] and len(lines) > 1 and "-->" in lines[1]:
            ts_idx = 1
        if ts_idx >= len(lines):
            continue
        m = _SRT_TIME_RE.search(lines[ts_idx])
        if not m:
            continue
        sh, sm, ss, sms, eh, em, es, ems = [int(g) for g in m.groups()]
        start_s = sh * 3600 + sm * 60 + ss + sms / 1000.0
        end_s = eh * 3600 + em * 60 + es + ems / 1000.0
        body = "\n".join(lines[ts_idx + 1 :]).strip()
        if body and end_s > start_s:
            parsed.append((start_s, end_s, body))
    return parsed


def _format_chapter_ts(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _render_episode_card_png(title: str, subtitle: str, width: int, height: int, out_path: Path) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (width, height), (11, 15, 25))
    draw = ImageDraw.Draw(img)
    font_path = _find_vietnamese_font()
    title_font = (
        ImageFont.truetype(font_path, max(30, int(round(height * 0.042))))
        if font_path
        else ImageFont.load_default()
    )
    sub_font = (
        ImageFont.truetype(font_path, max(20, int(round(height * 0.025))))
        if font_path
        else ImageFont.load_default()
    )

    pad = max(24, int(min(width, height) * 0.07))
    draw.rounded_rectangle((pad, pad, width - pad, height - pad), radius=14, outline=(245, 158, 11), width=3)

    lines = _wrap_text_for_width(draw, title, title_font, int(width * 0.78)) or [title]
    sub_lines = _wrap_text_for_width(draw, subtitle, sub_font, int(width * 0.72)) if subtitle else []
    cur_y = int(height * 0.38)
    for ln in lines:
        bb = draw.textbbox((0, 0), ln, font=title_font)
        tw = bb[2] - bb[0]
        draw.text((max(pad, (width - tw) // 2), cur_y), ln, font=title_font, fill=(253, 224, 71))
        cur_y += max(26, bb[3] - bb[1]) + 12
    cur_y += 8
    for ln in sub_lines[:2]:
        bb = draw.textbbox((0, 0), ln, font=sub_font)
        tw = bb[2] - bb[0]
        draw.text((max(pad, (width - tw) // 2), cur_y), ln, font=sub_font, fill=(203, 213, 225))
        cur_y += max(18, bb[3] - bb[1]) + 8
    img.save(out_path, format="PNG")
    return str(out_path)


class CompilationService:
    """Concatenates rendered DramaProject episodes into one long feature video with chapters."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._ffmpeg_svc = FFmpegService(config)

    def _render_card_clip(
        self,
        ffmpeg: str,
        title: str,
        subtitle: str,
        width: int,
        height: int,
        fps: int,
        dur: float,
        out_mp4: Path,
    ) -> tuple[bool, str]:
        import subprocess

        png = out_mp4.with_suffix(".png")
        _render_episode_card_png(title, subtitle, width, height, png)
        cmd = [
            ffmpeg,
            "-y",
            "-loop",
            "1",
            "-t",
            f"{dur:.2f}",
            "-i",
            str(png),
            "-f",
            "lavfi",
            "-t",
            f"{dur:.2f}",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-filter_complex",
            f"[0:v]fps={fps},setsar=1,fade=t=in:st=0:d=0.3,fade=t=out:st={max(0.1, dur - 0.3):.2f}:d=0.3,format=yuv420p[v];"
            f"[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo,atrim=0:{dur:.2f}[a]",
            "-map",
            "[v]",
            "-map",
            "[a]",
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
            str(out_mp4),
        ]
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=_CREATE_NO_WINDOW,
        )
        if res.returncode == 0 and out_mp4.is_file() and out_mp4.stat().st_size > 0:
            return True, str(out_mp4)
        return False, (res.stderr or "").strip()[-400:]

    def compile_episodes(
        self,
        project_ids: list[str],
        title: str = "Tuyen_Tap_AI_Drama",
        insert_episode_cards: bool = True,
        on_progress: Optional[Callable[[str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str, dict[str, str]]:
        """Compile multiple exported episode MP4 files into one compilation + .chapters.txt."""
        def report(msg: str, pct: int) -> None:
            if on_progress:
                on_progress(msg, pct)

        ffmpeg = resolve_ffmpeg_path(self.config)
        if not ffmpeg:
            return False, "Không tìm thấy FFmpeg để ghép nhiều tập.", {}

        episodes: list[tuple[object, str, Path]] = []
        skipped_names: list[str] = []
        for pid in project_ids:
            proj = load_project(pid)
            if proj is None:
                skipped_names.append(str(pid))
                continue
            cand = ""
            for p_str in (proj.last_export_path, proj.last_animatic_path):
                if p_str and Path(p_str).is_file():
                    cand = p_str
                    break
            if cand:
                episodes.append((proj, proj.title or f"Tập {len(episodes) + 1}", Path(cand)))
            else:
                skipped_names.append(proj.title or proj.id)

        if len(episodes) < 2:
            skip_note = (
                f"\nCác tập chưa xuất MP4: {', '.join(skipped_names)}."
                if skipped_names
                else ""
            )
            return (
                False,
                f"Cần ít nhất 2 tập đã xuất video (.mp4) để ghép thành phim dài.{skip_note}",
                {},
            )

        info0 = probe_stream_info(str(episodes[0][2]), self.config)
        w = int(info0.get("width") or 1080)
        h = int(info0.get("height") or 1920)
        if w % 2:
            w += 1
        if h % 2:
            h += 1
        fps = 24
        try:
            raw_fps = str(info0.get("fps") or "24/1")
            if "/" in raw_fps:
                num, den = raw_fps.split("/", 1)
                fps = max(24, min(60, int(round(float(num) / max(1.0, float(den))))))
            elif raw_fps:
                fps = max(24, min(60, int(round(float(raw_fps)))))
        except Exception:
            fps = 24

        comp_dir = get_compilations_dir()
        safe_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", (title or "compilation").strip())[:48] or "compilation"
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out_mp4 = comp_dir / f"{safe_slug}_{stamp}.mp4"
        chapters_txt = out_mp4.with_suffix(".chapters.txt")
        out_srt = out_mp4.with_suffix(".srt")

        with tempfile.TemporaryDirectory(prefix="compile_eps_") as tmp:
            tdir = Path(tmp)
            sequence: list[Path] = []
            chapters: list[str] = []
            merged_subtitles: list[tuple[float, float, str]] = []
            cursor_sec = 0.0

            for idx, (proj, ep_title, ep_path) in enumerate(episodes, start=1):
                if cancel_event and cancel_event.is_set():
                    return False, "Đã hủy ghép nhiều tập.", {}
                report(f"Đang chuẩn bị {ep_title} ({idx}/{len(episodes)})...", 10 + int(45 * idx / len(episodes)))
                chapters.append(f"{_format_chapter_ts(cursor_sec)} {ep_title}")
                if insert_episode_cards:
                    card_mp4 = tdir / f"card_{idx:03d}.mp4"
                    ok_c, _ = self._render_card_clip(
                        ffmpeg,
                        f"Tập {idx}",
                        ep_title,
                        w,
                        h,
                        fps,
                        2.0,
                        card_mp4,
                    )
                    if ok_c and card_mp4.is_file():
                        sequence.append(card_mp4)
                        cursor_sec += float(probe_stream_info(str(card_mp4), self.config).get("duration") or 2.0)

                sidecar_srt = ep_path.with_suffix(".srt")
                ep_cues: list[tuple[float, float, str]] = []
                if sidecar_srt.is_file():
                    ep_cues = _parse_srt_blocks(sidecar_srt.read_text(encoding="utf-8", errors="replace"))
                if not ep_cues:
                    tl = load_timeline(proj.id) or build_timeline_from_project(proj)
                    ep_cues = [
                        (s, e, txt)
                        for s, e, txt, _w in _collect_timed_subtitles(tl.clips)
                    ]
                for s_t, e_t, s_txt in ep_cues:
                    merged_subtitles.append((cursor_sec + s_t, cursor_sec + e_t, s_txt))

                sequence.append(ep_path)
                ep_dur = float(probe_stream_info(str(ep_path), self.config).get("duration") or 0.0)
                cursor_sec += ep_dur

            report("Đang ghép các tập thành video hoàn chỉnh...", 68)
            ok_merge, msg_merge = self._ffmpeg_svc.merge_videos(
                [str(p) for p in sequence], str(out_mp4), target_fps=fps
            )
            if not ok_merge:
                return False, msg_merge, {}

        chapters_txt.write_text("\n".join(chapters) + "\n", encoding="utf-8")
        artifacts: dict[str, str] = {"video": str(out_mp4), "chapters": str(chapters_txt)}
        if merged_subtitles:
            srt_blocks = [
                f"{idx}\n{_format_srt_time(s_t)} --> {_format_srt_time(e_t)}\n{s_txt}\n"
                for idx, (s_t, e_t, s_txt) in enumerate(merged_subtitles, start=1)
            ]
            out_srt.write_text("\n".join(srt_blocks), encoding="utf-8")
            artifacts["srt"] = str(out_srt)

        for proj, _t, _p in episodes:
            proj.last_compilation_path = str(out_mp4)
            save_project(proj)

        skip_warn = f" (Bỏ qua {len(skipped_names)} tập chưa xuất: {', '.join(skipped_names)})" if skipped_names else ""
        report("Hoàn tất ghép Tuyển tập!", 100)
        return (
            True,
            f"Đã ghép {len(episodes)} tập -> {out_mp4}{skip_warn}",
            artifacts,
        )
