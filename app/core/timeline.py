"""Decoupled Edit Timeline JSON schema and project-to-timeline builder."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.models import DramaProject, safe_float, safe_int
from app.providers.tts_provider import split_text_to_timed_segments

KEN_BURNS_MODES = ("none", "zoom_in", "zoom_out", "pan_left", "pan_right")
TRANSITION_MODES = ("cut", "fade", "dissolve")
_DEFAULT_KEN_BURNS_CYCLE = ("zoom_in", "pan_right", "zoom_out", "pan_left")
_SUPPORTED_FPS = (24, 25, 30, 60)


def resolve_dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    """Resolve pixel (width, height) from aspect ratio and resolution tier."""
    is_vertical = (aspect_ratio or "16:9").strip() == "9:16"
    res = (resolution or "720p").strip().lower()
    if res == "1080p":
        return (1080, 1920) if is_vertical else (1920, 1080)
    if res == "4k":
        return (2160, 3840) if is_vertical else (3840, 2160)
    return (720, 1280) if is_vertical else (1280, 720)


@dataclass
class SubtitleCue:
    """Relative subtitle timing cue inside a single TimelineClip."""

    start: float
    end: float
    text: str
    speaker: str = ""
    words: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SubtitleCue:
        start = max(0.0, safe_float(data.get("start"), 0.0))
        end = max(start + 0.1, safe_float(data.get("end"), start + 1.0))
        raw_words = data.get("words") or []
        words = [
            {
                "text": str(w.get("text") or "").strip(),
                "start": max(0.0, safe_float(w.get("start"), start)),
                "end": max(0.0, safe_float(w.get("end"), end)),
            }
            for w in raw_words
            if isinstance(w, dict) and str(w.get("text") or "").strip()
        ]
        return cls(
            start=round(start, 3),
            end=round(end, 3),
            text=str(data.get("text") or "").strip(),
            speaker=str(data.get("speaker") or "").strip(),
            words=words,
        )


@dataclass
class TimelineClip:
    """Single timeline segment representing either a rendered video clip or a keyframe animatic."""

    shot_id: str
    index: int
    source_type: str = "keyframe"  # "video" | "keyframe"
    media_path: str = ""
    duration: float = 4.0
    trim_start: float = 0.0
    trim_end: float = 0.0
    speed: float = 1.0
    ken_burns: str = "zoom_in"
    transition: str = "cut"
    transition_duration: float = 0.45
    audio_path: str = ""
    audio_duration: float = 0.0
    dialogue: str = ""
    speaker: str = ""
    emotion: str = ""
    hud_text: str = ""
    subtitle_cues: list[SubtitleCue] = field(default_factory=list)
    sfx_path: str = ""
    sfx_volume: float = 0.65
    sfx_offset: float = 0.0
    vfx_overlay_path: str = ""
    vfx_blend_mode: str = "screen"  # "screen" | "lighten" | "overlay"
    vfx_opacity: float = 0.70
    intro_card_name: str = ""
    intro_card_title: str = ""
    using_lipsync: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["subtitle_cues"] = [c.to_dict() for c in self.subtitle_cues]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TimelineClip:
        src_type = str(data.get("source_type") or "keyframe").strip().lower()
        if src_type not in ("video", "keyframe"):
            src_type = "keyframe"

        kb = str(data.get("ken_burns") or "zoom_in").strip().lower()
        if kb not in KEN_BURNS_MODES:
            kb = "zoom_in" if src_type == "keyframe" else "none"

        trans = str(data.get("transition") or "cut").strip().lower()
        if trans not in TRANSITION_MODES:
            trans = "cut"

        dur = max(1.0, min(600.0, safe_float(data.get("duration"), 4.0)))
        tdur = max(0.0, min(2.0, safe_float(data.get("transition_duration"), 0.45)))
        spd = max(0.5, min(2.0, safe_float(data.get("speed"), 1.0)))
        adur = max(0.0, safe_float(data.get("audio_duration"), 0.0))
        t_start = max(0.0, safe_float(data.get("trim_start"), 0.0))
        t_end = max(0.0, safe_float(data.get("trim_end"), 0.0))

        raw_cues = data.get("subtitle_cues") or []
        cues: list[SubtitleCue] = []
        for item in raw_cues:
            if not isinstance(item, dict) or not str(item.get("text") or "").strip():
                continue
            cue = SubtitleCue.from_dict(item)
            cue.start = max(0.0, min(dur, cue.start))
            cue.end = max(cue.start, min(dur, cue.end))
            cues.append(cue)

        return cls(
            shot_id=str(data.get("shot_id") or ""),
            index=max(1, safe_int(data.get("index"), 1)),
            source_type=src_type,
            media_path=str(data.get("media_path") or ""),
            duration=round(dur, 2),
            trim_start=round(t_start, 3),
            trim_end=round(t_end, 3),
            speed=round(spd, 2),
            ken_burns=kb,
            transition=trans,
            transition_duration=round(tdur, 2),
            audio_path=str(data.get("audio_path") or ""),
            audio_duration=round(adur, 3),
            dialogue=str(data.get("dialogue") or ""),
            speaker=str(data.get("speaker") or ""),
            emotion=str(data.get("emotion") or ""),
            hud_text=str(data.get("hud_text") or ""),
            subtitle_cues=cues,
            sfx_path=str(data.get("sfx_path") or ""),
            sfx_volume=max(0.0, min(1.5, safe_float(data.get("sfx_volume"), 0.65))),
            sfx_offset=max(0.0, safe_float(data.get("sfx_offset"), 0.0)),
            vfx_overlay_path=str(data.get("vfx_overlay_path") or ""),
            vfx_blend_mode=(
                str(data.get("vfx_blend_mode") or "screen").strip().lower()
                if str(data.get("vfx_blend_mode") or "screen").strip().lower()
                in ("screen", "lighten", "overlay")
                else "screen"
            ),
            vfx_opacity=max(0.0, min(1.0, safe_float(data.get("vfx_opacity"), 0.70))),
            intro_card_name=str(data.get("intro_card_name") or ""),
            intro_card_title=str(data.get("intro_card_title") or ""),
            using_lipsync=bool(data.get("using_lipsync", False)),
        )


@dataclass
class EditTimeline:
    """Decoupled post-production Edit Plan JSON driving FFmpeg and CapCut export."""

    version: str = "1.0"
    project_id: str = ""
    project_title: str = ""
    mode: str = "final"  # "animatic" | "final"
    aspect_ratio: str = "16:9"
    width: int = 1280
    height: int = 720
    fps: int = 24
    bgm_path: str = ""
    bgm_volume: float = 0.18
    enable_ducking: bool = True
    audio_driven_pacing: bool = True
    pad_seconds: float = 0.35
    burn_subtitles: bool = True
    burn_hud: bool = True
    subtitle_font_size: int = 42
    lut_path: str = ""
    lut_intensity: float = 0.85
    upscale_mode: str = "none"  # "none" | "ffmpeg_hq" | "comfyui_rife"
    subtitle_style: str = "cinema_glow"  # "classic" | "cinema_glow" | "karaoke_word"
    safe_zone_profile: str = "vertical_social_9x16"  # "none" | "vertical_social_9x16"
    outro_enabled: bool = False
    outro_text: str = "Còn tiếp..."
    outro_duration: float = 2.0
    clips: list[TimelineClip] = field(default_factory=list)

    def playable_clips(self) -> list[TimelineClip]:
        """Return clips whose media_path points to an existing file on disk."""
        return [c for c in self.clips if c.media_path and Path(c.media_path).is_file()]

    @staticmethod
    def compute_schedule_for(clips: list[TimelineClip]) -> list[tuple[float, float, float]]:
        """Compute (start_sec, duration_sec, transition_after_sec) for a list of clips."""
        if not clips:
            return []

        schedule: list[tuple[float, float, float]] = []
        cursor = 0.0
        for idx, clip in enumerate(clips):
            dur = max(1.0, float(clip.duration or 4.0))
            if idx < len(clips) - 1 and clip.transition in ("fade", "dissolve"):
                next_dur = max(1.0, float(clips[idx + 1].duration or 4.0))
                max_overlap = min(dur, next_dur) * 0.35
                trans_dur = max(0.15, min(float(clip.transition_duration or 0.45), max_overlap))
                trans_dur = round(trans_dur, 3)
            else:
                trans_dur = 0.0

            schedule.append((round(cursor, 3), round(dur, 3), trans_dur))
            cursor = max(0.0, cursor + dur - trans_dur)
        return schedule

    def compute_clip_schedule(self) -> list[tuple[float, float, float]]:
        """Compute (start_sec, duration_sec, effective_transition_after_sec) across all clips."""
        return self.compute_schedule_for(self.clips)

    def total_duration(self) -> float:
        """Compute total playable timeline duration in seconds accounting for transition overlaps."""
        playable = self.playable_clips()
        target = playable if playable else self.clips
        sched = self.compute_schedule_for(target)
        if not sched:
            return 0.0
        last_start, last_dur, _ = sched[-1]
        return round(last_start + last_dur, 3)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["clips"] = [c.to_dict() for c in self.clips]
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EditTimeline:
        mode = str(data.get("mode") or "final").strip().lower()
        if mode not in ("animatic", "final"):
            mode = "final"
        aspect = str(data.get("aspect_ratio") or "16:9").strip()
        width = max(360, safe_int(data.get("width"), 1280))
        height = max(360, safe_int(data.get("height"), 720))
        raw_fps = safe_int(data.get("fps"), 24)
        fps = raw_fps if raw_fps in _SUPPORTED_FPS else 24
        bgm_vol = max(0.0, min(1.0, safe_float(data.get("bgm_volume"), 0.18)))
        pad_s = max(0.0, min(3.0, safe_float(data.get("pad_seconds"), 0.35)))

        raw_clips = data.get("clips") or []
        clips = [
            TimelineClip.from_dict(item)
            for item in raw_clips
            if isinstance(item, dict)
        ]

        return cls(
            version=str(data.get("version") or "1.0"),
            project_id=str(data.get("project_id") or ""),
            project_title=str(data.get("project_title") or ""),
            mode=mode,
            aspect_ratio=aspect,
            width=width,
            height=height,
            fps=fps,
            bgm_path=str(data.get("bgm_path") or ""),
            bgm_volume=round(bgm_vol, 2),
            enable_ducking=bool(data.get("enable_ducking", True)),
            audio_driven_pacing=bool(data.get("audio_driven_pacing", True)),
            pad_seconds=round(pad_s, 2),
            burn_subtitles=bool(data.get("burn_subtitles", True)),
            burn_hud=bool(data.get("burn_hud", True)),
            subtitle_font_size=max(20, min(90, safe_int(data.get("subtitle_font_size"), 42))),
            lut_path=str(data.get("lut_path") or ""),
            lut_intensity=max(0.0, min(1.0, safe_float(data.get("lut_intensity"), 0.85))),
            upscale_mode=(
                str(data.get("upscale_mode") or "none").strip().lower()
                if str(data.get("upscale_mode") or "none").strip().lower()
                in ("none", "ffmpeg_hq", "comfyui_rife")
                else "none"
            ),
            subtitle_style=(
                str(data.get("subtitle_style") or "cinema_glow").strip().lower()
                if str(data.get("subtitle_style") or "cinema_glow").strip().lower()
                in ("classic", "cinema_glow", "karaoke_word")
                else "cinema_glow"
            ),
            safe_zone_profile=(
                str(data.get("safe_zone_profile") or ("vertical_social_9x16" if aspect == "9:16" else "none"))
                .strip()
                .lower()
            ),
            outro_enabled=bool(data.get("outro_enabled", False)),
            outro_text=str(data.get("outro_text") or "Còn tiếp..."),
            outro_duration=max(0.5, min(6.0, safe_float(data.get("outro_duration"), 2.0))),
            clips=clips,
        )

    @classmethod
    def from_json(cls, raw_json: str) -> EditTimeline:
        data = json.loads(raw_json)
        if not isinstance(data, dict):
            raise ValueError("Edit Timeline JSON phải là một object hợp lệ.")
        return cls.from_dict(data)


def build_timeline_from_project(
    project: DramaProject,
    mode: str = "final",
    resolution: str = "720p",
    fps: int = 24,
    audio_driven_pacing: bool = True,
    pad_seconds: float = 0.35,
    enable_ducking: bool = True,
    burn_subtitles: bool = True,
    burn_hud: bool = True,
) -> EditTimeline:
    """Build an EditTimeline from a DramaProject's shots, keyframes, videos, and TTS audio."""
    clean_mode = "animatic" if mode == "animatic" else "final"
    width, height = resolve_dimensions(project.aspect_ratio, resolution or project.resolution)
    clips: list[TimelineClip] = []

    for idx, shot in enumerate(project.shots):
        has_lipsync = bool(
            getattr(shot, "lipsync_enabled", True)
            and getattr(shot, "lipsync_video_path", "")
            and Path(shot.lipsync_video_path).is_file()
        )
        has_video = bool(shot.video_path and Path(shot.video_path).is_file())
        has_kf = bool(shot.keyframe_path and Path(shot.keyframe_path).is_file())
        using_lipsync = False

        if clean_mode == "animatic":
            source_type = "keyframe"
            media_path = shot.keyframe_path if has_kf else ""
        else:
            if has_lipsync:
                source_type = "video"
                media_path = shot.lipsync_video_path
                using_lipsync = True
            elif has_video:
                source_type = "video"
                media_path = shot.video_path
            else:
                source_type = "keyframe"
                media_path = shot.keyframe_path if has_kf else ""

        has_audio = bool(shot.audio_path and Path(shot.audio_path).is_file())
        audio_dur = float(shot.audio_duration or 0.0) if has_audio else 0.0

        if audio_driven_pacing and has_audio and audio_dur > 0:
            dur = round(max(2.0, audio_dur + pad_seconds), 2)
        else:
            dur = float(max(2, int(shot.duration_seconds or 4)))

        kb = _DEFAULT_KEN_BURNS_CYCLE[idx % len(_DEFAULT_KEN_BURNS_CYCLE)] if source_type == "keyframe" else "none"
        trans = shot.transition if shot.transition in TRANSITION_MODES else "cut"

        cues: list[SubtitleCue] = []
        if shot.subtitle_segments:
            for seg in shot.subtitle_segments:
                if not isinstance(seg, dict):
                    continue
                txt = str(seg.get("text") or "").strip()
                if not txt:
                    continue
                seg_start = max(0.0, min(dur - 0.1, safe_float(seg.get("start"), 0.0)))
                seg_end = min(dur, max(seg_start + 0.1, safe_float(seg.get("end"), dur)))
                cues.append(
                    SubtitleCue(
                        start=round(seg_start, 3),
                        end=round(seg_end, 3),
                        text=txt,
                        speaker=shot.speaker,
                        words=list(seg.get("words") or []) if isinstance(seg.get("words"), list) else [],
                    )
                )
        elif shot.dialogue.strip():
            cue_dur = audio_dur if audio_dur > 0 else max(1.0, dur - 0.3)
            for seg in split_text_to_timed_segments(shot.dialogue, cue_dur):
                cues.append(
                    SubtitleCue(
                        start=float(seg["start"]),
                        end=float(seg["end"]),
                        text=str(seg["text"]),
                        speaker=shot.speaker,
                    )
                )

        clips.append(
            TimelineClip(
                shot_id=shot.id,
                index=shot.index,
                source_type=source_type,
                media_path=media_path,
                duration=dur,
                ken_burns=kb,
                transition=trans,
                transition_duration=0.45 if trans in ("fade", "dissolve") else 0.0,
                audio_path=shot.audio_path if has_audio else "",
                audio_duration=round(audio_dur, 3),
                dialogue=shot.dialogue,
                speaker=shot.speaker,
                emotion=shot.emotion,
                hud_text=shot.hud_text,
                subtitle_cues=cues,
                intro_card_name=getattr(shot, "intro_card_name", ""),
                intro_card_title=getattr(shot, "intro_card_title", ""),
                using_lipsync=using_lipsync,
            )
        )

    eff_aspect = project.aspect_ratio or "16:9"
    return EditTimeline(
        project_id=project.id,
        project_title=project.title,
        mode=clean_mode,
        aspect_ratio=eff_aspect,
        width=width,
        height=height,
        fps=fps if fps in _SUPPORTED_FPS else 24,
        bgm_path=project.bgm_path,
        bgm_volume=project.bgm_volume,
        enable_ducking=enable_ducking,
        audio_driven_pacing=audio_driven_pacing,
        pad_seconds=pad_seconds,
        burn_subtitles=burn_subtitles,
        burn_hud=burn_hud,
        safe_zone_profile="vertical_social_9x16" if eff_aspect == "9:16" else "none",
        clips=clips,
    )
