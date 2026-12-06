"""Export EditTimeline into a self-contained CapCut / Jianying Draft project folder."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from app.config import AppConfig, load_config
from app.core.timeline import EditTimeline
from app.providers.tts_provider import split_text_to_timed_segments
from app.services.auto_edit_service import generate_srt_subtitles
from app.services.ffmpeg_service import probe_stream_info


def _uid() -> str:
    return uuid.uuid4().hex.upper()


def _to_us(seconds: float) -> int:
    return max(0, int(round(seconds * 1_000_000)))


def _safe_folder_name(title: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", (title or "Drama_Draft").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned[:48] or "Drama_Draft"


def detect_capcut_drafts_dir() -> Optional[Path]:
    """Detect local CapCut or JianyingPro Drafts root directory on Windows."""
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    candidates = [
        Path(local_app) / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft",
        Path(local_app) / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft",
    ]
    for path in candidates:
        if path.is_dir():
            return path
    return None


def _make_text_material(
    text: str,
    font_size: float = 8.0,
    fill_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0),
    alignment: int = 1,
    has_bg: bool = False,
) -> dict[str, Any]:
    mat_id = _uid()
    style_obj: dict[str, Any] = {
        "fill": {"alpha": 1.0, "content": {"solid": {"color": list(fill_rgb)}}},
        "font": {"id": "", "path": ""},
        "size": font_size,
        "bold": True,
        "strokes": [
            {
                "content": {"solid": {"color": [0.0, 0.0, 0.0]}},
                "width": 0.08,
            }
        ],
        "range": [0, len(text)],
    }
    content_json = json.dumps(
        {
            "styles": [style_obj],
            "text": text,
        },
        ensure_ascii=False,
    )
    r_int, g_int, b_int = (
        max(0, min(255, int(round(c * 255)))) for c in fill_rgb
    )
    text_hex = f"#{r_int:02x}{g_int:02x}{b_int:02x}"
    mat: dict[str, Any] = {
        "id": mat_id,
        "type": "subtitle" if not has_bg else "text",
        "content": content_json,
        "alignment": alignment,
        "font_size": font_size,
        "text_color": text_hex,
        "border_color": "#000000",
        "border_width": 0.08,
        "background_alpha": 0.72 if has_bg else 0.0,
        "background_color": "#0B162C" if has_bg else "",
        "background_round_radius": 0.12 if has_bg else 0.0,
        "check_flag": 7,
    }
    return mat


class CapCutExportService:
    """Exports an EditTimeline into CapCut / Jianying draft_content.json + draft_meta_info.json."""

    def export_timeline(
        self,
        timeline: EditTimeline,
        target_parent_dir: str,
        copy_media: bool = True,
    ) -> tuple[bool, str, str]:
        """Create a CapCut draft folder and return (ok, message, draft_dir_path)."""
        clips = timeline.playable_clips()
        if not clips:
            return (
                False,
                "Không có cảnh nào có file Keyframe hoặc Video hợp lệ để xuất sang CapCut.",
                "",
            )

        parent = Path(target_parent_dir)
        parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        draft_name = f"{_safe_folder_name(timeline.project_title)}_{stamp}_{uuid.uuid4().hex[:4]}"
        draft_dir = parent / draft_name
        resources_dir = draft_dir / "Resources"
        resources_dir.mkdir(parents=True, exist_ok=True)

        draft_id = _uid()
        now_us = int(time.time() * 1_000_000)
        cfg = load_config()

        def stage_media(src_path: str, prefix: str) -> str:
            src = Path(src_path)
            if not copy_media:
                return str(src.resolve())
            dest_name = f"{prefix}_{src.name}"
            dest = resources_dir / dest_name
            shutil.copy2(src, dest)
            return str(dest.resolve())

        # CapCut main video track requires contiguous non-overlapping target_timerange segments
        schedule: list[tuple[float, float, float]] = []
        cursor = 0.0
        for idx, clip in enumerate(clips):
            dur_s = max(1.0, float(clip.duration or 4.0))
            if idx < len(clips) - 1 and clip.transition in ("fade", "dissolve"):
                next_dur = max(1.0, float(clips[idx + 1].duration or 4.0))
                trans_s = round(max(0.15, min(float(clip.transition_duration or 0.45), min(dur_s, next_dur) * 0.35)), 3)
            else:
                trans_s = 0.0
            schedule.append((round(cursor, 3), round(dur_s, 3), trans_s))
            cursor += dur_s
        total_sec = round(cursor, 3)
        total_us = _to_us(total_sec)

        materials_videos: list[dict[str, Any]] = []
        materials_audios: list[dict[str, Any]] = []
        materials_texts: list[dict[str, Any]] = []
        materials_speeds: list[dict[str, Any]] = []
        materials_canvases: list[dict[str, Any]] = []
        materials_sound_maps: list[dict[str, Any]] = []
        materials_vocal_seps: list[dict[str, Any]] = []
        materials_transitions: list[dict[str, Any]] = []

        video_segments: list[dict[str, Any]] = []
        tts_segments: list[dict[str, Any]] = []
        bgm_segments: list[dict[str, Any]] = []
        subtitle_segments: list[dict[str, Any]] = []
        hud_segments: list[dict[str, Any]] = []
        meta_materials: list[dict[str, Any]] = []

        for idx, (clip, (start_s, dur_s, trans_s)) in enumerate(zip(clips, schedule)):
            staged_media = stage_media(clip.media_path, f"s{idx + 1:03d}")
            vid_id = _uid()
            spd_id = _uid()
            cvs_id = _uid()
            is_photo = clip.source_type == "keyframe"
            dur_us = _to_us(dur_s)
            start_us = _to_us(start_s)
            src_info = probe_stream_info(clip.media_path, cfg) if not is_photo else {}
            mat_w = src_info.get("width") or timeline.width
            mat_h = src_info.get("height") or timeline.height
            spd = max(0.5, min(2.0, float(clip.speed or 1.0)))
            src_trim_start_us = _to_us(clip.trim_start)
            if is_photo:
                src_dur_us = dur_us
                mat_dur_us = dur_us
                has_src_audio = False
            else:
                real_dur_s = float(src_info.get("duration") or dur_s)
                mat_dur_us = max(dur_us, _to_us(real_dur_s))
                avail_us = max(0, mat_dur_us - src_trim_start_us)
                src_dur_us = min(avail_us, _to_us(dur_s * spd)) if avail_us > 0 else dur_us
                has_src_audio = bool(src_info.get("has_audio", True))

            materials_videos.append(
                {
                    "id": vid_id,
                    "type": "photo" if is_photo else "video",
                    "path": staged_media,
                    "material_name": Path(staged_media).name,
                    "duration": mat_dur_us,
                    "width": mat_w,
                    "height": mat_h,
                    "has_audio": has_src_audio,
                }
            )
            materials_speeds.append({"id": spd_id, "mode": 0, "speed": spd, "type": "speed"})
            materials_canvases.append(
                {
                    "id": cvs_id,
                    "type": "canvas_color",
                    "color": "#000000",
                    "album_image": "",
                    "blur": 0.0,
                }
            )
            meta_materials.append(
                {
                    "create_time": int(time.time()),
                    "duration": mat_dur_us,
                    "extra_info": Path(staged_media).name,
                    "file_Path": staged_media,
                    "height": mat_h,
                    "id": vid_id,
                    "metetype": "photo" if is_photo else "video",
                    "type": 0,
                    "width": mat_w,
                }
            )

            extra_refs = [spd_id, cvs_id]
            if trans_s > 0.0 and idx < len(clips) - 1:
                tr_id = _uid()
                materials_transitions.append(
                    {
                        "id": tr_id,
                        "name": "Dissolve" if clip.transition == "dissolve" else "Fade",
                        "duration": _to_us(trans_s),
                        "is_overlap": True,
                        "type": "transition",
                    }
                )
                extra_refs.append(tr_id)

            video_segments.append(
                {
                    "id": _uid(),
                    "material_id": vid_id,
                    "extra_material_refs": extra_refs,
                    "source_timerange": {"start": src_trim_start_us, "duration": src_dur_us},
                    "target_timerange": {"start": start_us, "duration": dur_us},
                    "speed": spd,
                    "volume": 0.0 if (clip.audio_path and Path(clip.audio_path).is_file()) else 1.0,
                    "visible": True,
                    "clip": {
                        "alpha": 1.0,
                        "flip": {"horizontal": False, "vertical": False},
                        "rotation": 0.0,
                        "scale": {"x": 1.0, "y": 1.0},
                        "transform": {"x": 0.0, "y": 0.0},
                    },
                }
            )

            # TTS audio track
            if clip.audio_path and Path(clip.audio_path).is_file():
                staged_aud = stage_media(clip.audio_path, f"a{idx + 1:03d}")
                aud_id = _uid()
                aud_spd_id = _uid()
                smap_id = _uid()
                vsep_id = _uid()
                aud_dur = clip.audio_duration if clip.audio_duration > 0 else dur_s
                aud_us = min(dur_us, _to_us(aud_dur))
                materials_audios.append(
                    {
                        "id": aud_id,
                        "type": "extract_music",
                        "path": staged_aud,
                        "name": Path(staged_aud).name,
                        "duration": aud_us,
                    }
                )
                materials_speeds.append({"id": aud_spd_id, "mode": 0, "speed": 1.0, "type": "speed"})
                materials_sound_maps.append(
                    {"id": smap_id, "type": "none", "audio_channel_mapping": 0}
                )
                materials_vocal_seps.append({"id": vsep_id, "choice": 0, "type": "vocal_separation"})
                tts_segments.append(
                    {
                        "id": _uid(),
                        "material_id": aud_id,
                        "extra_material_refs": [aud_spd_id, smap_id, vsep_id],
                        "source_timerange": {"start": 0, "duration": aud_us},
                        "target_timerange": {"start": start_us, "duration": aud_us},
                        "speed": 1.0,
                        "volume": 1.0,
                        "visible": True,
                    }
                )

            # Subtitles track
            cues = clip.subtitle_cues
            if not cues and clip.dialogue.strip():
                raw_segs = split_text_to_timed_segments(clip.dialogue, max(1.0, dur_s - 0.2))
                cue_tuples = [(float(s["start"]), float(s["end"]), str(s["text"])) for s in raw_segs]
            else:
                cue_tuples = [(c.start, c.end, c.text) for c in cues]

            for c_start, c_end, c_text in cue_tuples:
                txt = c_text.strip()
                if not txt:
                    continue
                abs_s = start_s + max(0.0, c_start)
                abs_e = min(start_s + dur_s - 0.04, start_s + max(c_start + 0.2, c_end))
                if abs_e <= abs_s + 0.08:
                    continue
                t_mat = _make_text_material(txt, font_size=8.0, fill_rgb=(1.0, 1.0, 1.0), has_bg=False)
                materials_texts.append(t_mat)
                subtitle_segments.append(
                    {
                        "id": _uid(),
                        "material_id": t_mat["id"],
                        "extra_material_refs": [],
                        "target_timerange": {"start": _to_us(abs_s), "duration": _to_us(abs_e - abs_s)},
                        "visible": True,
                        "clip": {
                            "alpha": 1.0,
                            "scale": {"x": 1.0, "y": 1.0},
                            "transform": {"x": 0.0, "y": -0.78},
                        },
                    }
                )

            # System HUD text track
            if clip.hud_text.strip():
                hud_mat = _make_text_material(
                    clip.hud_text.strip(),
                    font_size=7.5,
                    fill_rgb=(0.99, 0.94, 0.54),
                    has_bg=True,
                )
                materials_texts.append(hud_mat)
                hud_dur = max(0.5, dur_s - 0.3)
                hud_segments.append(
                    {
                        "id": _uid(),
                        "material_id": hud_mat["id"],
                        "extra_material_refs": [],
                        "target_timerange": {"start": _to_us(start_s + 0.15), "duration": _to_us(hud_dur)},
                        "visible": True,
                        "clip": {
                            "alpha": 1.0,
                            "scale": {"x": 1.0, "y": 1.0},
                            "transform": {"x": 0.0, "y": 0.76},
                        },
                    }
                )

        # BGM track (loop short BGM tracks cleanly to cover total_us)
        if timeline.bgm_path and Path(timeline.bgm_path).is_file():
            staged_bgm = stage_media(timeline.bgm_path, "bgm")
            bgm_info = probe_stream_info(staged_bgm, cfg)
            bgm_real_us = _to_us(bgm_info.get("duration") or total_sec) or total_us
            bgm_cursor_us = 0
            bgm_vol = round(max(0.0, min(1.0, timeline.bgm_volume)), 2)
            while bgm_cursor_us < total_us:
                seg_len_us = min(bgm_real_us, total_us - bgm_cursor_us)
                if seg_len_us <= 0:
                    break
                bgm_id = _uid()
                bgm_spd_id = _uid()
                smap_id = _uid()
                vsep_id = _uid()
                materials_audios.append(
                    {
                        "id": bgm_id,
                        "type": "music",
                        "path": staged_bgm,
                        "name": Path(staged_bgm).name,
                        "duration": bgm_real_us,
                    }
                )
                materials_speeds.append({"id": bgm_spd_id, "mode": 0, "speed": 1.0, "type": "speed"})
                materials_sound_maps.append({"id": smap_id, "type": "none", "audio_channel_mapping": 0})
                materials_vocal_seps.append({"id": vsep_id, "choice": 0, "type": "vocal_separation"})
                bgm_segments.append(
                    {
                        "id": _uid(),
                        "material_id": bgm_id,
                        "extra_material_refs": [bgm_spd_id, smap_id, vsep_id],
                        "source_timerange": {"start": 0, "duration": seg_len_us},
                        "target_timerange": {"start": bgm_cursor_us, "duration": seg_len_us},
                        "speed": 1.0,
                        "volume": bgm_vol,
                        "visible": True,
                    }
                )
                bgm_cursor_us += seg_len_us

        tracks: list[dict[str, Any]] = [
            {"id": _uid(), "type": "video", "attribute": 0, "flag": 0, "segments": video_segments}
        ]
        if tts_segments:
            tracks.append({"id": _uid(), "type": "audio", "attribute": 0, "flag": 0, "segments": tts_segments})
        if bgm_segments:
            tracks.append({"id": _uid(), "type": "audio", "attribute": 0, "flag": 0, "segments": bgm_segments})
        if subtitle_segments:
            tracks.append({"id": _uid(), "type": "text", "attribute": 0, "flag": 0, "segments": subtitle_segments})
        if hud_segments:
            tracks.append({"id": _uid(), "type": "text", "attribute": 0, "flag": 0, "segments": hud_segments})

        draft_content = {
            "id": draft_id,
            "name": draft_name,
            "version": 360000,
            "new_version": "110.0.0",
            "fps": float(timeline.fps),
            "duration": total_us,
            "canvas_config": {
                "width": timeline.width,
                "height": timeline.height,
                "ratio": "16:9" if timeline.width >= timeline.height else "9:16",
            },
            "materials": {
                "videos": materials_videos,
                "audios": materials_audios,
                "texts": materials_texts,
                "speeds": materials_speeds,
                "canvases": materials_canvases,
                "sound_channel_mappings": materials_sound_maps,
                "vocal_separations": materials_vocal_seps,
                "transitions": materials_transitions,
            },
            "tracks": tracks,
        }

        meta_audios = [
            {
                "create_time": int(time.time()),
                "duration": aud.get("duration", total_us),
                "extra_info": aud.get("name", ""),
                "file_Path": aud.get("path", ""),
                "id": aud["id"],
                "metetype": "music",
                "type": 1,
            }
            for aud in materials_audios
        ]
        draft_meta = {
            "draft_id": draft_id,
            "draft_name": draft_name,
            "draft_fold_path": str(draft_dir.resolve()),
            "draft_root_path": str(parent.resolve()),
            "tm_duration": total_us,
            "tm_draft_create": now_us,
            "tm_draft_modified": now_us,
            "draft_materials": [
                {"type": 0, "value": meta_materials},
                {"type": 1, "value": meta_audios},
            ],
        }

        (draft_dir / "draft_content.json").write_text(
            json.dumps(draft_content, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        (draft_dir / "draft_meta_info.json").write_text(
            json.dumps(draft_meta, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        srt_file = draft_dir / f"{_safe_folder_name(timeline.project_title)}.srt"
        generate_srt_subtitles(timeline, srt_file, clips=clips)

        return (
            True,
            f"Đã xuất CapCut Draft ({len(clips)} cảnh, {len(tracks)} track) -> {draft_dir}",
            str(draft_dir),
        )
