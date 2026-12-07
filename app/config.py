"""Application configuration management."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)
_IO_LOCK = threading.Lock()
_FFMPEG_CACHE: dict[str, Optional[str]] = {}
_FFPROBE_CACHE: dict[str, Optional[str]] = {}


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Safely write text to `path` via a temp file and atomic `os.replace`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _IO_LOCK:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding=encoding) as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass


def backup_corrupt_file(path: Path, exc: Exception) -> None:
    """Log JSON/read error and preserve a timestamped `.bak` copy before falling back."""
    logger.warning("Failed to load %s (%s); backing up corrupt file.", path, exc)
    if not path.is_file():
        return
    bak_path = path.with_name(f"{path.name}.corrupt.{int(time.time())}.bak")
    try:
        shutil.copy2(path, bak_path)
    except OSError as copy_err:
        logger.warning("Could not write backup %s: %s", bak_path, copy_err)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
PROJECTS_DIR = DATA_DIR / "projects"
ASSETS_DIR = DATA_DIR / "assets"
RESOURCES_DIR = PROJECT_ROOT / "resources"
CONFIG_FILE = DATA_DIR / "config.json"
HISTORY_FILE = DATA_DIR / "history.json"
CHARACTERS_FILE = DATA_DIR / "characters.json"
LOCATIONS_FILE = DATA_DIR / "locations.json"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "outputs"


@dataclass
class AppConfig:
    """Persistent user configuration stored in data/config.json."""

    api_key: str = ""
    engine: str = "interactions"  # "interactions" | "veo"
    model: str = "gemini-omni-flash-preview"
    image_provider: str = "pollinations_free"  # "comfyui_free" | "pollinations_free" | "aihorde_free" | "auto" | "gemini"
    image_model: str = "gemini-3.1-flash-image"
    pollinations_model: str = "flux"
    comfyui_url: str = "http://127.0.0.1:8188"
    comfyui_checkpoint: str = ""
    comfyui_steps: int = 24
    comfyui_cfg: float = 6.5
    comfyui_ipadapter_weight: float = 0.50
    comfyui_lora_name: str = ""
    comfyui_lora_weight: float = 0.75
    comfyui_face_mode: str = "auto"  # "auto" | "faceid_plus_v2" | "instantid" | "ipadapter_plus"
    comfyui_face_weight: float = 0.70
    comfyui_enable_facedetailer: bool = False
    comfyui_video_url: str = ""
    comfyui_wan_model: str = "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors"
    comfyui_wan_preset: str = "wan21_i2v"
    comfyui_wan_steps: int = 20
    comfyui_wan_cfg: float = 6.0
    comfyui_wan_shift: float = 8.0
    prompt_helper_model: str = "gemini-3.5-flash"
    tts_model: str = "gemini-2.5-flash-preview-tts"
    default_voice_id: str = "vi-VN-NamMinhNeural"
    elevenlabs_api_key: str = ""
    elevenlabs_model_id: str = "eleven_multilingual_v2"
    local_tts_url: str = ""
    local_tts_mode: str = "f5_fastapi"
    music_model: str = "lyria-3-clip-preview"
    fal_api_key: str = ""
    fal_video_model: str = "fal-ai/kling-video/v2.1/standard/image-to-video"
    fal_start_end_model: str = "fal-ai/kling-video/v1.6/pro/image-to-video"
    lipsync_backend: str = "comfyui_latentsync"
    fal_lipsync_model: str = "fal-ai/latentsync"
    suno_api_base: str = ""
    suno_api_key: str = ""
    local_acestep_cmd: str = ""
    default_style_preset: str = "donghua_3d"
    output_dir: str = str(DEFAULT_OUTPUT_DIR)
    ffmpeg_path: str = ""
    max_concurrent: int = 2
    poll_interval: int = 10
    default_aspect_ratio: str = "16:9"
    default_duration: int = 8
    default_resolution: str = "720p"

    def ensure_dirs(self) -> None:
        """Ensure data, projects, assets, and output directories exist."""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
        ASSETS_DIR.mkdir(parents=True, exist_ok=True)
        Path(self.output_dir or DEFAULT_OUTPUT_DIR).mkdir(parents=True, exist_ok=True)


def load_config() -> AppConfig:
    """Load configuration from disk or return defaults."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        cfg = AppConfig()
        cfg.ensure_dirs()
        return cfg

    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        defaults = asdict(AppConfig())
        merged = {k: raw.get(k, v) for k, v in defaults.items()}
        cfg = AppConfig(**merged)
        cfg.max_concurrent = max(1, min(5, int(cfg.max_concurrent)))
        cfg.poll_interval = max(3, min(60, int(cfg.poll_interval)))
        cfg.comfyui_steps = max(10, min(60, int(cfg.comfyui_steps)))
        cfg.comfyui_cfg = max(1.0, min(15.0, float(cfg.comfyui_cfg)))
        cfg.comfyui_ipadapter_weight = max(0.0, min(1.0, float(cfg.comfyui_ipadapter_weight)))
        cfg.comfyui_lora_weight = max(0.0, min(1.5, float(cfg.comfyui_lora_weight)))
        cfg.comfyui_face_weight = max(0.0, min(1.5, float(cfg.comfyui_face_weight)))
        cfg.comfyui_wan_steps = max(4, min(60, int(cfg.comfyui_wan_steps)))
        cfg.comfyui_wan_cfg = max(1.0, min(15.0, float(cfg.comfyui_wan_cfg)))
        cfg.comfyui_wan_shift = max(1.0, min(20.0, float(cfg.comfyui_wan_shift)))
        cfg.ensure_dirs()
        return cfg
    except Exception as exc:
        backup_corrupt_file(CONFIG_FILE, exc)
        cfg = AppConfig()
        cfg.ensure_dirs()
        return cfg


def save_config(cfg: AppConfig) -> None:
    """Persist configuration to data/config.json."""
    cfg.ensure_dirs()
    atomic_write_text(
        CONFIG_FILE,
        json.dumps(asdict(cfg), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def get_effective_api_key(cfg: AppConfig) -> str:
    """Return configured API key or fall back to GEMINI_API_KEY env variable."""
    key = (cfg.api_key or "").strip()
    if key:
        return key
    return os.environ.get("GEMINI_API_KEY", "").strip()


def get_effective_fal_api_key(cfg: AppConfig) -> str:
    """Return configured fal.ai API key or fall back to FAL_KEY env variable."""
    key = (getattr(cfg, "fal_api_key", "") or "").strip()
    if key:
        return key
    return os.environ.get("FAL_KEY", "").strip()


def get_effective_elevenlabs_api_key(cfg: AppConfig) -> str:
    """Return configured ElevenLabs API key or fall back to ELEVENLABS_API_KEY env."""
    key = (getattr(cfg, "elevenlabs_api_key", "") or "").strip()
    if key:
        return key
    return os.environ.get("ELEVENLABS_API_KEY", "").strip()


def get_effective_comfyui_video_url(cfg: AppConfig) -> str:
    """Return remote/local ComfyUI server URL dedicated to video/lip-sync generation."""
    video_url = (getattr(cfg, "comfyui_video_url", "") or "").strip()
    if video_url:
        return video_url.rstrip("/")
    base_url = (getattr(cfg, "comfyui_url", "") or "http://127.0.0.1:8188").strip()
    return base_url.rstrip("/") or "http://127.0.0.1:8188"


def get_resources_subdir(name: str) -> Path:
    """Safely resolve and ensure a subdirectory inside resources/."""
    clean = (name or "").strip().strip("/\\")
    if not clean or ".." in clean or "/" in clean or "\\" in clean:
        raise ValueError(f"Invalid resource subdir name: {name!r}")
    root = RESOURCES_DIR.resolve()
    target = (root / clean).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"Unsafe resource subdir path: {name!r}")
    target.mkdir(parents=True, exist_ok=True)
    return target


def validate_engine_credentials(cfg: AppConfig, engine: str) -> tuple[bool, str]:
    """Validate credentials / URLs required by the specified video generation engine."""
    eng = (engine or getattr(cfg, "engine", "interactions") or "interactions").strip().lower()
    if eng == "comfyui_wan":
        url = get_effective_comfyui_video_url(cfg)
        if url.startswith(("http://", "https://")):
            return True, ""
        return (
            False,
            "Engine ComfyUI Wan yêu cầu URL ComfyUI hợp lệ (http://... hoặc https://...).",
        )
    if eng in ("fal_kling", "fal_wan", "fal"):
        if get_effective_fal_api_key(cfg):
            return True, ""
        return (
            False,
            "Engine fal.ai yêu cầu Fal API Key (hoặc biến môi trường FAL_KEY) trong Cài đặt.",
        )
    if get_effective_api_key(cfg):
        return True, ""
    return (
        False,
        f"Engine '{eng}' yêu cầu Gemini API Key trong Cài đặt.",
    )


def resolve_ffmpeg_path(cfg: AppConfig) -> Optional[str]:
    """Locate ffmpeg executable from config, local bin/, or system PATH."""
    key = (cfg.ffmpeg_path or "").strip()
    cached = _FFMPEG_CACHE.get(key)
    if cached and Path(cached).is_file():
        return cached

    resolved: Optional[str] = None
    if key:
        custom = Path(key)
        if custom.is_file():
            resolved = str(custom)

    if resolved is None:
        local_ffmpeg = PROJECT_ROOT / "bin" / "ffmpeg.exe"
        if local_ffmpeg.is_file():
            resolved = str(local_ffmpeg)

    if resolved is None:
        resolved = shutil.which("ffmpeg")

    if resolved:
        _FFMPEG_CACHE[key] = resolved
    return resolved


def resolve_ffprobe_path(cfg: AppConfig) -> Optional[str]:
    """Locate ffprobe executable near resolved ffmpeg, local bin/, or system PATH."""
    key = (cfg.ffmpeg_path or "").strip()
    cached = _FFPROBE_CACHE.get(key)
    if cached and Path(cached).is_file():
        return cached

    resolved: Optional[str] = None
    ffmpeg = resolve_ffmpeg_path(cfg)
    if ffmpeg:
        ff_path = Path(ffmpeg)
        for name in ("ffprobe.exe", "ffprobe"):
            cand = ff_path.with_name(name)
            if cand.is_file():
                resolved = str(cand)
                break

    if resolved is None:
        local_ffprobe = PROJECT_ROOT / "bin" / "ffprobe.exe"
        if local_ffprobe.is_file():
            resolved = str(local_ffprobe)

    if resolved is None:
        resolved = shutil.which("ffprobe")

    if resolved:
        _FFPROBE_CACHE[key] = resolved
    return resolved
