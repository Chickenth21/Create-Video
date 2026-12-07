"""Local JSON storage for DramaProject episodes and generated keyframes."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from app.config import PROJECTS_DIR, atomic_write_text, backup_corrupt_file
from app.models import DramaProject, now_iso

if TYPE_CHECKING:
    from app.core.timeline import EditTimeline

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def validate_project_id(project_id: str) -> str:
    """Validate project_id to block path traversal outside PROJECTS_DIR."""
    pid = (project_id or "").strip()
    if not _PROJECT_ID_RE.fullmatch(pid):
        raise ValueError(f"Invalid project_id: {project_id!r}")
    root = PROJECTS_DIR.resolve()
    candidate = (root / pid).resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        raise ValueError(f"Unsafe project_id path: {project_id!r}")
    return pid


def get_project_dir(project_id: str) -> Path:
    """Return directory path for a specific project."""
    pid = validate_project_id(project_id)
    return PROJECTS_DIR / pid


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


def get_project_lipsync_dir(project_id: str) -> Path:
    """Return directory path for a project's lip-synced talking-head clips."""
    ls_dir = get_project_dir(project_id) / "lipsync"
    ls_dir.mkdir(parents=True, exist_ok=True)
    return ls_dir


def get_compilations_dir() -> Path:
    """Return shared directory for compiled multi-episode feature films."""
    comp_dir = PROJECTS_DIR / "_compilations"
    comp_dir.mkdir(parents=True, exist_ok=True)
    return comp_dir


def get_project_timeline_path(project_id: str) -> Path:
    """Return path to a project's decoupled timeline.json file."""
    proj_dir = get_project_dir(project_id)
    proj_dir.mkdir(parents=True, exist_ok=True)
    return proj_dir / "timeline.json"


def save_timeline(project_id: str, timeline: EditTimeline) -> Path:
    """Persist an EditTimeline to data/projects/<id>/timeline.json."""
    tl_path = get_project_timeline_path(project_id)
    atomic_write_text(tl_path, timeline.to_json(), encoding="utf-8")
    return tl_path


def load_timeline(project_id: str) -> Optional[EditTimeline]:
    """Load an EditTimeline from data/projects/<id>/timeline.json if valid."""
    from app.core.timeline import EditTimeline

    try:
        tl_path = get_project_dir(project_id) / "timeline.json"
    except ValueError:
        return None
    if not tl_path.is_file():
        return None
    try:
        return EditTimeline.from_json(tl_path.read_text(encoding="utf-8"))
    except Exception as exc:
        backup_corrupt_file(tl_path, exc)
        return None


def save_project(project: DramaProject) -> Path:
    """Persist a DramaProject to data/projects/<id>/project.json."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    proj_dir = get_project_dir(project.id)
    proj_dir.mkdir(parents=True, exist_ok=True)
    project.updated_at = now_iso()
    project_file = proj_dir / "project.json"
    atomic_write_text(
        project_file,
        json.dumps(project.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return project_file


def load_project(project_id: str) -> Optional[DramaProject]:
    """Load a single DramaProject by ID or return None if missing/corrupt."""
    try:
        project_file = get_project_dir(project_id) / "project.json"
    except ValueError:
        return None
    if not project_file.is_file():
        return None
    try:
        raw = json.loads(project_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return DramaProject.from_dict(raw)
    except Exception as exc:
        backup_corrupt_file(project_file, exc)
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
    try:
        proj_dir = get_project_dir(project_id)
    except ValueError:
        return
    if proj_dir.exists() and proj_dir.is_dir():
        shutil.rmtree(proj_dir, ignore_errors=True)
