"""Modal image preview dialog for inspecting character sheets and storyboard keyframes."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class ImagePreviewDialog(QDialog):
    """Resizable dark dialog showing a crisp scaled view of a local image."""

    def __init__(self, image_path: str, title: str = "Xem ảnh", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._path = Path(image_path)
        self._source_pixmap = QPixmap(str(self._path))

        self.setWindowTitle(f"{title} — {self._path.name}")
        self.resize(760, 560)
        self.setMinimumSize(460, 360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.image_label.setStyleSheet(
            "background-color: #090C12; border: 1px solid #242E42; border-radius: 10px;"
        )
        layout.addWidget(self.image_label, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)

        dims = (
            f"{self._source_pixmap.width()}×{self._source_pixmap.height()} px"
            if not self._source_pixmap.isNull()
            else "Không thể đọc ảnh"
        )
        self.meta_label = QLabel(f"{self._path.name}  ·  {dims}")
        self.meta_label.setObjectName("MutedLabel")
        self.meta_label.setToolTip(str(self._path))
        footer.addWidget(self.meta_label, 1)

        self.open_folder_btn = QPushButton("📁 Mở thư mục")
        self.open_folder_btn.setProperty("variant", "soft")
        self.open_folder_btn.setCursor(Qt.PointingHandCursor)
        self.open_folder_btn.clicked.connect(self._reveal_file)
        footer.addWidget(self.open_folder_btn)

        self.close_btn = QPushButton("Đóng")
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.accept)
        footer.addWidget(self.close_btn)

        layout.addLayout(footer)
        self._refresh_pixmap()

    def _refresh_pixmap(self) -> None:
        if self._source_pixmap.isNull():
            self.image_label.setText(f"Không thể hiển thị ảnh:\n{self._path}")
            return
        w = max(120, self.image_label.width() - 16)
        h = max(120, self.image_label.height() - 16)
        scaled = self._source_pixmap.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.image_label.setPixmap(scaled)

    def _reveal_file(self) -> None:
        if self._path.is_file():
            subprocess.Popen(["explorer", "/select,", str(self._path.resolve())])

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._refresh_pixmap()
