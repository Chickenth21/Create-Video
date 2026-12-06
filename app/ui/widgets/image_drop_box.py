"""Drag-and-drop image picker widget with thumbnail preview."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImageReader, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from app.ui.widgets.elided_label import ElidedLabel

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
IMAGE_FILTER = "Ảnh (*.png *.jpg *.jpeg *.webp *.bmp)"


class ImageDropBox(QFrame):
    """Interactive drop zone and file chooser for a single reference image."""

    image_changed = Signal(str)

    def __init__(self, title: str = "Chọn ảnh", min_height: int = 190, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ImageDropBox")
        self.setProperty("hasImage", "false")
        self.setAcceptDrops(True)
        self.setMinimumHeight(min_height)
        self._image_path: str = ""
        self._source_pixmap: Optional[QPixmap] = None
        self._title = title

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("DropBoxTitle")
        self.title_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.title_label)

        self.preview_label = QLabel("🖼\nKéo & thả ảnh vào đây\nhoặc nhấp đúp để chọn")
        self.preview_label.setObjectName("DropBoxPreview")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setWordWrap(True)
        self.preview_label.setMinimumSize(1, max(72, min_height - 104))
        self.preview_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        layout.addWidget(self.preview_label, 1)

        self.path_label = ElidedLabel("Chưa chọn ảnh")
        self.path_label.setObjectName("MutedLabel")
        self.path_label.setAlignment(Qt.AlignCenter)
        self.path_label.setFixedHeight(18)
        layout.addWidget(self.path_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.choose_btn = QPushButton("📂 Chọn ảnh")
        self.choose_btn.setProperty("variant", "soft")
        self.choose_btn.setProperty("compact", True)
        self.choose_btn.setMinimumHeight(30)
        self.choose_btn.setCursor(Qt.PointingHandCursor)
        self.choose_btn.clicked.connect(self._browse_file)
        self.clear_btn = QPushButton("✕ Xóa")
        self.clear_btn.setProperty("variant", "ghost")
        self.clear_btn.setProperty("compact", True)
        self.clear_btn.setMinimumHeight(30)
        self.clear_btn.setCursor(Qt.PointingHandCursor)
        self.clear_btn.clicked.connect(self.clear)
        self.clear_btn.setEnabled(False)
        btn_row.addWidget(self.choose_btn, 1)
        btn_row.addWidget(self.clear_btn)
        layout.addLayout(btn_row)

    def get_image(self) -> str:
        """Return currently selected image path or empty string."""
        return self._image_path

    def _update_preview_pixmap(self) -> None:
        if self._source_pixmap is None or self._source_pixmap.isNull():
            return
        max_w = max(80, self.preview_label.width() - 8)
        max_h = max(64, self.preview_label.height() - 8)
        scaled = self._source_pixmap.scaled(
            max_w,
            max_h,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        self.preview_label.setPixmap(scaled)

    def set_image(self, path: str) -> None:
        """Set and preview an image path."""
        cleaned = (path or "").strip()
        if not cleaned or not Path(cleaned).is_file():
            self.clear()
            return

        self._image_path = cleaned
        pixmap = QPixmap()
        reader = QImageReader(cleaned)
        reader.setAutoTransform(True)
        src_size = reader.size()
        if src_size.isValid() and (src_size.width() > 640 or src_size.height() > 640):
            scaled_sz = src_size.scaled(QSize(640, 640), Qt.KeepAspectRatio)
            reader.setScaledSize(scaled_sz)
        img = reader.read()
        if not img.isNull():
            pixmap = QPixmap.fromImage(img)
        if not pixmap.isNull():
            self._source_pixmap = pixmap
            self._update_preview_pixmap()
        else:
            self._source_pixmap = None
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText(Path(cleaned).name)

        self.path_label.setText(Path(cleaned).name)
        self.path_label.setToolTip(cleaned)
        self.clear_btn.setEnabled(True)
        self.setProperty("hasImage", "true")
        self.style().unpolish(self)
        self.style().polish(self)
        self.image_changed.emit(cleaned)

    def clear(self) -> None:
        """Reset drop box to empty state."""
        had_image = bool(self._image_path)
        self._image_path = ""
        self._source_pixmap = None
        self.preview_label.setPixmap(QPixmap())
        self.preview_label.setText("🖼\nKéo & thả ảnh vào đây\nhoặc nhấp đúp để chọn")
        self.path_label.setText("Chưa chọn ảnh")
        self.path_label.setToolTip("")
        self.clear_btn.setEnabled(False)
        self.setProperty("hasImage", "false")
        self.style().unpolish(self)
        self.style().polish(self)
        if had_image:
            self.image_changed.emit("")

    def _browse_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            self._title,
            "",
            IMAGE_FILTER,
        )
        if file_path:
            self.set_image(file_path)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_preview_pixmap()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    p = Path(url.toLocalFile())
                    if p.suffix.lower() in IMAGE_EXTENSIONS and p.is_file():
                        event.acceptProposedAction()
                        return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                p = Path(local)
                if p.suffix.lower() in IMAGE_EXTENSIONS and p.is_file():
                    self.set_image(local)
                    event.acceptProposedAction()
                    return
        event.ignore()

    def mouseDoubleClickEvent(self, event) -> None:
        self._browse_file()
        super().mouseDoubleClickEvent(event)
