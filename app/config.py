"""Application configuration management."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
PROJECTS_DIR = DATA_DIR / "projects"
ASSETS_DIR = DATA_DIR / "assets"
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
    model: str = "gemini-omni-1.2-flash"
    image_provider: str = "pollinations_free"  # "comfyui_free" | "pollinations_free" | "aihorde_free" | "auto" | "gemini"
    image_model: str = "gemini-3.1-flash-image"
    pollinations_model: str = "flux"
    comfyui_url: str = "http://127.0.0.1:8188"
    comfyui_checkpoint: str = ""
    comfyui_steps: int = 24
    comfyui_cfg: float = 6.5
    comfyui_ipadapter_weight: float = 0.50
    prompt_helper_model: str = "gemini-3.5-flash"
    tts_model: str = "gemini-2.5-flash-preview-tts"
    default_voice_id: str = "vi-VN-NamMinhNeural"
    music_model: str = "lyria-3-clip-preview"
    fal_api_key: str = ""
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
        cfg.ensure_dirs()
        return cfg
    except Exception:
        cfg = AppConfig()
        cfg.ensure_dirs()
        return cfg


def save_config(cfg: AppConfig) -> None:
    """Persist configuration to data/config.json."""
    cfg.ensure_dirs()
    CONFIG_FILE.write_text(
        json.dumps(asdict(cfg), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def get_effective_api_key(cfg: AppConfig) -> str:
    """Return configured API key or fall back to GEMINI_API_KEY env variable."""
    key = (cfg.api_key or "").strip()
    if key:
        return key
    return os.environ.get("GEMINI_API_KEY", "").strip()


def resolve_ffmpeg_path(cfg: AppConfig) -> Optional[str]:
    """Locate ffmpeg executable from config, local bin/, or system PATH."""
    if cfg.ffmpeg_path:
        custom = Path(cfg.ffmpeg_path.strip())
        if custom.is_file():
            return str(custom)

    local_ffmpeg = PROJECT_ROOT / "bin" / "ffmpeg.exe"
    if local_ffmpeg.is_file():
        return str(local_ffmpeg)

    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg:
        return which_ffmpeg

    return None


def resolve_ffprobe_path(cfg: AppConfig) -> Optional[str]:
    """Locate ffprobe executable near resolved ffmpeg, local bin/, or system PATH."""
    ffmpeg = resolve_ffmpeg_path(cfg)
    if ffmpeg:
        ff_path = Path(ffmpeg)
        for name in ("ffprobe.exe", "ffprobe"):
            cand = ff_path.with_name(name)
            if cand.is_file():
                return str(cand)

    local_ffprobe = PROJECT_ROOT / "bin" / "ffprobe.exe"
    if local_ffprobe.is_file():
        return str(local_ffprobe)

    which_ffprobe = shutil.which("ffprobe")
    if which_ffprobe:
        return which_ffprobe

    return None
