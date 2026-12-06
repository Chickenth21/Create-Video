"""Backend services for Gemini video generation, FFmpeg, Auto-Edit, CapCut export, and task queue."""

from app.services.ai_edit_planner import AIEditPlanner
from app.services.auto_edit_service import AutoEditService
from app.services.capcut_export_service import CapCutExportService, detect_capcut_drafts_dir
from app.services.ffmpeg_service import FFmpegService
from app.services.gemini_video_service import (
    DEFAULT_VIDEO_MODELS,
    GeminiVideoService,
    TaskCancelledError,
)
from app.services.music_remix_service import (
    DEFAULT_LYRIA_MODELS,
    MUSIC_GENRE_PRESETS,
    MusicRemixService,
    detect_local_music_env,
)
from app.services.task_queue import TaskQueueManager

__all__ = [
    "AIEditPlanner",
    "AutoEditService",
    "CapCutExportService",
    "DEFAULT_LYRIA_MODELS",
    "DEFAULT_VIDEO_MODELS",
    "FFmpegService",
    "GeminiVideoService",
    "MUSIC_GENRE_PRESETS",
    "MusicRemixService",
    "TaskCancelledError",
    "TaskQueueManager",
    "detect_capcut_drafts_dir",
    "detect_local_music_env",
]
