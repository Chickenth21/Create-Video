"""Local JSON storage for DramaProject episodes and generated keyframes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from app.config import PROJECTS_DIR
from app.models import DramaProject, now_iso

if TYPE_CHECKING:
    from app.core.timeline import EditTimeline


def get_project_dir(project_id: str) -> Path:
    """Return directory path for a specific project."""
    return PROJECTS_DIR / project_id


def get_project_keyframes_dir(project_id: str) -> Path:
    """Return directory path for a project's generated keyframe images."""
    kf_dir = get_project_dir(project_id) / "keyframes"
    kf_dir.mkdir(parents=True, exist_ok=True)
    return kf_dir


def get_project_audio_dir(project_id: str) -> Path:
    """Return directory path for a project's synthesized TTS audio files."""
    audio_dir = get_project_dir(project_id) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    return audio_dir


def get_project_overlays_dir(project_id: str) -> Path:
    """Return directory path for a project's HUD / subtitle overlay assets."""
    ov_dir = get_project_dir(project_id) / "overlays"
    ov_dir.mkdir(parents=True, exist_ok=True)
    return ov_dir


def get_project_exports_dir(project_id: str) -> Path:
    """Return directory path for a project's rendered animatic / final / draft exports."""
    ex_dir = get_project_dir(project_id) / "exports"
    ex_dir.mkdir(parents=True, exist_ok=True)
    return ex_dir


def get_project_timeline_path(project_id: str) -> Path:
    """Return path to a project's decoupled timeline.json file."""
    proj_dir = get_project_dir(project_id)
    proj_dir.mkdir(parents=True, exist_ok=True)
    return proj_dir / "timeline.json"


def save_timeline(project_id: str, timeline: EditTimeline) -> Path:
    """Persist an EditTimeline to data/projects/<id>/timeline.json."""
    tl_path = get_project_timeline_path(project_id)
    tl_path.write_text(timeline.to_json(), encoding="utf-8")
    return tl_path


def load_timeline(project_id: str) -> Optional[EditTimeline]:
    """Load an EditTimeline from data/projects/<id>/timeline.json if valid."""
    from app.core.timeline import EditTimeline

    tl_path = get_project_dir(project_id) / "timeline.json"
    if not tl_path.is_file():
        return None
    try:
        return EditTimeline.from_json(tl_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_project(project: DramaProject) -> Path:
    """Persist a DramaProject to data/projects/<id>/project.json."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    proj_dir = get_project_dir(project.id)
    proj_dir.mkdir(parents=True, exist_ok=True)
    project.updated_at = now_iso()
    project_file = proj_dir / "project.json"
    project_file.write_text(
        json.dumps(project.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return project_file


def load_project(project_id: str) -> Optional[DramaProject]:
    """Load a single DramaProject by ID or return None if missing/corrupt."""
    project_file = get_project_dir(project_id) / "project.json"
    if not project_file.is_file():
        return None
    try:
        raw = json.loads(project_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return DramaProject.from_dict(raw)
    except Exception:
        return None
    return None


def list_projects() -> list[DramaProject]:
    """Return all saved DramaProjects sorted newest-updated first."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    projects: list[DramaProject] = []
    for entry in PROJECTS_DIR.iterdir():
        if not entry.is_dir():
            continue
        proj = load_project(entry.name)
        if proj is not None:
            projects.append(proj)
    projects.sort(key=lambda p: p.updated_at or p.created_at, reverse=True)
    return projects


def delete_project(project_id: str) -> None:
    """Delete a project directory and all its local assets."""
    if not project_id:
        return
    proj_dir = get_project_dir(project_id)
    if proj_dir.exists() and proj_dir.is_dir():
        shutil.rmtree(proj_dir, ignore_errors=True)
