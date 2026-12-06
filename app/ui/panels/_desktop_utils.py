"""Shared desktop file/folder opening helpers with graceful error reporting."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox, QWidget


def open_path_safely(parent: Optional[QWidget], path: str | Path, title: str = "Không thể mở") -> bool:
    """Open a local file or directory using the OS handler without crashing on OSError."""
    target = Path(path)
    if not target.exists():
        QMessageBox.warning(parent, title, f"Đường dẫn không tồn tại:\n{target}")
        return False
    try:
        if hasattr(os, "startfile"):
            os.startfile(str(target))
            return True
        ok = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))
        if not ok:
            QMessageBox.warning(parent, title, f"Không thể mở:\n{target}")
        return ok
    except OSError as exc:
        QMessageBox.warning(parent, title, f"Không thể mở:\n{target}\n\nChi tiết: {exc}")
        return False


def reveal_in_explorer_safely(
    parent: Optional[QWidget],
    path: str | Path,
    title: str = "Không thể mở thư mục",
) -> bool:
    """Reveal a file in Explorer/Finder or fall back to its parent folder."""
    target = Path(path)
    if target.is_file():
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", str(target.resolve())])
                return True
        except OSError:
            pass
        return open_path_safely(parent, target.parent, title=title)
    if target.parent.exists():
        return open_path_safely(parent, target.parent, title=title)
    QMessageBox.warning(parent, title, f"Không tìm thấy:\n{target}")
    return False
