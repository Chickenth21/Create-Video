"""Data models and JSON persistence for video tasks, characters, and drama projects."""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from app.config import (
    CHARACTERS_FILE,
    DATA_DIR,
    HISTORY_FILE,
    LOCATIONS_FILE,
    atomic_write_text,
    backup_corrupt_file,
)


def safe_int(val: Any, default: int) -> int:
    """Parse integer safely from arbitrary JSON values."""
    if val is None or isinstance(val, bool):
        return default
    try:
        num = float(val)
        if not math.isfinite(num):
            return default
        return int(num)
    except (TypeError, ValueError):
        return default


def safe_float(val: Any, default: float) -> float:
    """Parse finite float safely from arbitrary JSON values."""
    if val is None or isinstance(val, bool):
        return default
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


class VideoMode(str, Enum):
    """Supported video generation modes."""

    TEXT_TO_VIDEO = "text_to_video"
    IMAGE_TO_VIDEO = "image_to_video"
    START_END_FRAME = "start_end_frame"
    CHARACTER_SYNC = "character_sync"
    VIDEO_EDIT = "video_edit"

    @property
    def label_vi(self) -> str:
        """Human-readable Vietnamese label."""
        labels = {
            VideoMode.TEXT_TO_VIDEO: "Văn bản → Video",
            VideoMode.IMAGE_TO_VIDEO: "Ảnh → Video",
            VideoMode.START_END_FRAME: "Khung đầu/cuối",
            VideoMode.CHARACTER_SYNC: "Đồng bộ nhân vật",
            VideoMode.VIDEO_EDIT: "Sửa / Nối tiếp",
        }
        return labels[self]


class TaskStatus(str, Enum):
    """Lifecycle status of a video generation task."""

    PENDING = "pending"
    RUNNING = "running"
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def label_vi(self) -> str:
        """Human-readable Vietnamese label."""
        labels = {
            TaskStatus.PENDING: "Chờ xử lý",
            TaskStatus.RUNNING: "Đang tạo...",
            TaskStatus.DOWNLOADING: "Đang lưu...",
            TaskStatus.COMPLETED: "Hoàn thành",
            TaskStatus.FAILED: "Lỗi",
            TaskStatus.CANCELLED: "Đã hủy",
        }
        return labels[self]


def now_iso() -> str:
    """Return local ISO-8601 timestamp without microseconds."""
    return datetime.now().replace(microsecond=0).isoformat()


@dataclass
class VideoTask:
    """Represents one queued or completed video generation job."""

    mode: VideoMode
    prompt: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    negative_prompt: str = ""
    engine: str = "interactions"
    model: str = "gemini-omni-flash-preview"
    aspect_ratio: str = "16:9"
    duration_seconds: int = 8
    resolution: str = "720p"
    start_image: str = ""
    end_image: str = ""
    reference_images: list[str] = field(default_factory=list)
    previous_interaction_id: str = ""
    project_id: str = ""
    shot_id: str = ""
    status: TaskStatus = TaskStatus.PENDING
    progress_message: str = ""
    output_path: str = ""
    interaction_id: str = ""
    error_message: str = ""
    created_at: str = field(default_factory=now_iso)
    completed_at: str = ""
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize task to a JSON-compatible dict."""
        data = asdict(self)
        data["mode"] = self.mode.value
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VideoTask:
        """Deserialize task from a dict."""
        raw_mode = data.get("mode", VideoMode.TEXT_TO_VIDEO.value)
        raw_status = data.get("status", TaskStatus.PENDING.value)
        try:
            mode = VideoMode(raw_mode)
        except ValueError:
            mode = VideoMode.TEXT_TO_VIDEO
        try:
            status = TaskStatus(raw_status)
        except ValueError:
            status = TaskStatus.PENDING

        # Recover interrupted running jobs as failed/cancelled on restart
        if status in (TaskStatus.RUNNING, TaskStatus.DOWNLOADING):
            status = TaskStatus.FAILED
            err = data.get("error_message") or "Bị gián đoạn do ứng dụng đóng trước khi hoàn tất."
        else:
            err = data.get("error_message", "")

        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            mode=mode,
            prompt=str(data.get("prompt", "")),
            negative_prompt=str(data.get("negative_prompt", "")),
            engine=str(data.get("engine") or "interactions"),
            model=str(data.get("model") or "gemini-omni-flash-preview"),
            aspect_ratio=str(data.get("aspect_ratio") or "16:9"),
            duration_seconds=max(1, safe_int(data.get("duration_seconds"), 8)),
            resolution=str(data.get("resolution") or "720p"),
            start_image=str(data.get("start_image") or ""),
            end_image=str(data.get("end_image") or ""),
            reference_images=list(data.get("reference_images") or []),
            previous_interaction_id=str(data.get("previous_interaction_id") or ""),
            project_id=str(data.get("project_id") or ""),
            shot_id=str(data.get("shot_id") or ""),
            status=status,
            progress_message=str(data.get("progress_message") or ""),
            output_path=str(data.get("output_path") or ""),
            interaction_id=str(data.get("interaction_id") or ""),
            error_message=str(err or ""),
            created_at=str(data.get("created_at") or now_iso()),
            completed_at=str(data.get("completed_at") or ""),
            elapsed_seconds=max(0.0, safe_float(data.get("elapsed_seconds"), 0.0)),
        )


@dataclass
class CharacterVariant:
    """Alternate outfit, state, or age variant for an existing character."""

    label: str = ""
    description: str = ""
    ref_images: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize variant to a JSON-compatible dict."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CharacterVariant:
        """Deserialize variant from a dict."""
        return cls(
            label=str(data.get("label", "")),
            description=str(data.get("description", "")),
            ref_images=[str(p) for p in (data.get("ref_images") or []) if str(p).strip()],
        )


@dataclass
class CharacterProfile:
    """Saved character profile for Character Sync and Storyboard generation."""

    name: str
    description: str = ""
    image_paths: list[str] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    role: str = ""
    style_preset: str = "donghua_3d"
    voice_id: str = "vi-VN-NamMinhNeural"
    voice_rate: str = "+0%"
    face_anchor_paths: list[str] = field(default_factory=list)
    face_features: str = ""
    variants: dict[str, CharacterVariant] = field(default_factory=dict)
    ref_audio_path: str = ""
    ref_audio_text: str = ""

    def effective_face_anchors(self) -> list[str]:
        """Return valid face anchor paths, falling back to first sheet angle if absent."""
        anchors = [str(p) for p in self.face_anchor_paths if str(p).strip() and Path(str(p)).is_file()]
        if anchors:
            return anchors
        fallback = [str(p) for p in self.image_paths if str(p).strip() and Path(str(p)).is_file()]
        return fallback[:1]

    def get_variant(self, variant_key: str) -> Optional[CharacterVariant]:
        """Return named outfit/state variant (case-insensitive match by key or label)."""
        key = (variant_key or "").strip().casefold()
        if not key:
            return None
        for k, var in self.variants.items():
            if k.strip().casefold() == key or var.label.strip().casefold() == key:
                return var
        return None

    def to_dict(self) -> dict[str, Any]:
        """Serialize profile to a JSON-compatible dict."""
        data = asdict(self)
        data["variants"] = {k: v.to_dict() for k, v in self.variants.items()}
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CharacterProfile:
        """Deserialize profile from a dict."""
        raw_variants = data.get("variants") or {}
        variants: dict[str, CharacterVariant] = {}
        if isinstance(raw_variants, dict):
            for k, v in raw_variants.items():
                if isinstance(v, dict) and str(k).strip():
                    variants[str(k).strip()] = CharacterVariant.from_dict(v)
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=str(data.get("name", "Nhân vật")),
            description=str(data.get("description", "")),
            image_paths=list(data.get("image_paths") or []),
            role=str(data.get("role", "")),
            style_preset=str(data.get("style_preset") or "donghua_3d"),
            voice_id=str(data.get("voice_id") or "vi-VN-NamMinhNeural"),
            voice_rate=str(data.get("voice_rate") or "+0%"),
            face_anchor_paths=[
                str(p) for p in (data.get("face_anchor_paths") or []) if str(p).strip()
            ],
            face_features=str(data.get("face_features", "")),
            variants=variants,
            ref_audio_path=str(data.get("ref_audio_path", "")),
            ref_audio_text=str(data.get("ref_audio_text", "")),
        )


@dataclass
class LocationProfile:
    """Saved location/setting profile for consistent backgrounds across storyboard shots."""

    name: str
    description: str = ""
    image_paths: list[str] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    time_of_day: str = ""
    style_preset: str = "donghua_3d"

    def to_dict(self) -> dict[str, Any]:
        """Serialize location profile to a JSON-compatible dict."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LocationProfile:
        """Deserialize location profile from a dict."""
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=str(data.get("name", "Bối cảnh")),
            description=str(data.get("description", "")),
            image_paths=list(data.get("image_paths") or []),
            time_of_day=str(data.get("time_of_day", "")),
            style_preset=str(data.get("style_preset") or "donghua_3d"),
        )


@dataclass
class StoryboardShot:
    """Represents a single storyboard shot within a DramaProject episode."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    index: int = 1
    camera: str = "Medium Shot"
    characters: list[str] = field(default_factory=list)
    location: str = ""
    image_prompt: str = ""
    motion_prompt: str = ""
    dialogue: str = ""
    speaker: str = ""
    emotion: str = ""
    duration_seconds: int = 4
    transition: str = "cut"
    hud_text: str = ""
    keyframe_path: str = ""
    end_keyframe_path: str = ""
    video_path: str = ""
    audio_path: str = ""
    audio_duration: float = 0.0
    subtitle_segments: list[dict[str, Any]] = field(default_factory=list)
    video_task_id: str = ""
    status: str = "draft"  # draft | keyframe_ready | video_queued | video_done | error
    character_variants: dict[str, str] = field(default_factory=dict)
    lipsync_video_path: str = ""
    lipsync_enabled: bool = True
    lipsync_audio_sig: str = ""
    intro_card_name: str = ""
    intro_card_title: str = ""

    def compute_audio_sig(self) -> str:
        """Compute deterministic hash of source video and audio files for stale-lipsync check."""
        parts: list[str] = [str(bool(self.lipsync_enabled)), self.video_path, self.audio_path]
        for path_str in (self.video_path, self.audio_path):
            if path_str and Path(path_str).is_file():
                try:
                    st = Path(path_str).stat()
                    parts.append(f"{st.st_mtime_ns}:{st.st_size}")
                except OSError:
                    parts.append("stat_err")
            else:
                parts.append("missing")
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]

    def is_lipsync_stale(self) -> bool:
        """Return True if lip-sync file is missing or source video/audio changed after synthesis."""
        if not self.lipsync_video_path or not Path(self.lipsync_video_path).is_file():
            return True
        if not self.lipsync_audio_sig:
            return True
        return self.lipsync_audio_sig != self.compute_audio_sig()

    def to_dict(self) -> dict[str, Any]:
        """Serialize shot to a JSON-compatible dict."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StoryboardShot:
        """Deserialize shot from a dict."""
        raw_subs = data.get("subtitle_segments") or []
        sub_segs = [dict(item) for item in raw_subs if isinstance(item, dict)]
        audio_dur = max(0.0, safe_float(data.get("audio_duration"), 0.0))
        raw_char_vars = data.get("character_variants") or {}
        char_variants = (
            {str(k): str(v) for k, v in raw_char_vars.items() if str(k).strip() and str(v).strip()}
            if isinstance(raw_char_vars, dict)
            else {}
        )
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            index=max(1, safe_int(data.get("index"), 1)),
            camera=str(data.get("camera") or "Medium Shot"),
            characters=[str(c) for c in (data.get("characters") or []) if str(c).strip()],
            location=str(data.get("location") or ""),
            image_prompt=str(data.get("image_prompt") or ""),
            motion_prompt=str(data.get("motion_prompt") or ""),
            dialogue=str(data.get("dialogue") or ""),
            speaker=str(data.get("speaker") or ""),
            emotion=str(data.get("emotion") or ""),
            duration_seconds=max(3, min(15, safe_int(data.get("duration_seconds"), 4))),
            transition=str(data.get("transition") or "cut"),
            hud_text=str(data.get("hud_text", "")),
            keyframe_path=str(data.get("keyframe_path", "")),
            end_keyframe_path=str(data.get("end_keyframe_path", "")),
            video_path=str(data.get("video_path", "")),
            audio_path=str(data.get("audio_path", "")),
            audio_duration=audio_dur,
            subtitle_segments=sub_segs,
            video_task_id=str(data.get("video_task_id", "")),
            status=str(data.get("status") or "draft"),
            character_variants=char_variants,
            lipsync_video_path=str(data.get("lipsync_video_path", "")),
            lipsync_enabled=bool(data.get("lipsync_enabled", True)),
            lipsync_audio_sig=str(data.get("lipsync_audio_sig", "")),
            intro_card_name=str(data.get("intro_card_name", "")),
            intro_card_title=str(data.get("intro_card_title", "")),
        )


@dataclass
class DramaProject:
    """Represents an AI Short Drama episode project with storyboard shots."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    title: str = "Tập 1 — Chưa đặt tên"
    premise: str = ""
    style_preset: str = "donghua_3d"
    aspect_ratio: str = "16:9"
    resolution: str = "720p"
    character_ids: list[str] = field(default_factory=list)
    location_ids: list[str] = field(default_factory=list)
    shots: list[StoryboardShot] = field(default_factory=list)
    bgm_path: str = ""
    bgm_volume: float = 0.18
    last_timeline_path: str = ""
    last_animatic_path: str = ""
    last_export_path: str = ""
    last_capcut_draft_path: str = ""
    last_compilation_path: str = ""
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        """Serialize project to a JSON-compatible dict."""
        data = asdict(self)
        data["shots"] = [shot.to_dict() for shot in self.shots]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DramaProject:
        """Deserialize project from a dict."""
        raw_shots = data.get("shots") or []
        shots = [
            StoryboardShot.from_dict(item)
            for item in raw_shots
            if isinstance(item, dict)
        ]
        seen_indices: set[int] = set()
        needs_reindex = any(
            s.index <= 0 or s.index in seen_indices or seen_indices.add(s.index)
            for s in shots
        )
        if needs_reindex:
            for i, s in enumerate(shots, start=1):
                s.index = i
        bgm_vol = max(0.0, min(1.0, safe_float(data.get("bgm_volume"), 0.18)))
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            title=str(data.get("title") or "Tập 1 — Chưa đặt tên"),
            premise=str(data.get("premise", "")),
            style_preset=str(data.get("style_preset") or "donghua_3d"),
            aspect_ratio=str(data.get("aspect_ratio") or "16:9"),
            resolution=str(data.get("resolution") or "720p"),
            character_ids=[str(cid) for cid in (data.get("character_ids") or [])],
            location_ids=[str(lid) for lid in (data.get("location_ids") or [])],
            shots=shots,
            bgm_path=str(data.get("bgm_path", "")),
            bgm_volume=bgm_vol,
            last_timeline_path=str(data.get("last_timeline_path", "")),
            last_animatic_path=str(data.get("last_animatic_path", "")),
            last_export_path=str(data.get("last_export_path", "")),
            last_capcut_draft_path=str(data.get("last_capcut_draft_path", "")),
            last_compilation_path=str(data.get("last_compilation_path", "")),
            created_at=str(data.get("created_at") or now_iso()),
            updated_at=str(data.get("updated_at") or now_iso()),
        )


def load_history() -> list[VideoTask]:
    """Load task history from data/history.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not HISTORY_FILE.exists():
        return []
    try:
        items = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            raise ValueError("history.json is not a list")
        return [VideoTask.from_dict(item) for item in items if isinstance(item, dict)]
    except Exception as exc:
        backup_corrupt_file(HISTORY_FILE, exc)
        return []


def save_history(tasks: list[VideoTask]) -> None:
    """Persist task history to data/history.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = [task.to_dict() for task in tasks]
    atomic_write_text(
        HISTORY_FILE,
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def load_characters() -> list[CharacterProfile]:
    """Load saved character profiles from data/characters.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not CHARACTERS_FILE.exists():
        return []
    try:
        items = json.loads(CHARACTERS_FILE.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            raise ValueError("characters.json is not a list")
        return [CharacterProfile.from_dict(item) for item in items if isinstance(item, dict)]
    except Exception as exc:
        backup_corrupt_file(CHARACTERS_FILE, exc)
        return []


def save_characters(profiles: list[CharacterProfile]) -> None:
    """Persist character profiles to data/characters.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = [profile.to_dict() for profile in profiles]
    atomic_write_text(
        CHARACTERS_FILE,
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def load_locations() -> list[LocationProfile]:
    """Load saved location profiles from data/locations.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not LOCATIONS_FILE.exists():
        return []
    try:
        items = json.loads(LOCATIONS_FILE.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            raise ValueError("locations.json is not a list")
        return [LocationProfile.from_dict(item) for item in items if isinstance(item, dict)]
    except Exception as exc:
        backup_corrupt_file(LOCATIONS_FILE, exc)
        return []


def save_locations(profiles: list[LocationProfile]) -> None:
    """Persist location profiles to data/locations.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = [profile.to_dict() for profile in profiles]
    atomic_write_text(
        LOCATIONS_FILE,
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
