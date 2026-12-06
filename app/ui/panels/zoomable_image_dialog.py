"""Interactive zoomable, pannable lightbox image viewer for panels."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent, QPixmap, QResizeEvent, QWheelEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


from app.ui.panels._desktop_utils import open_path_safely, reveal_in_explorer_safely


class ZoomableImageDialog(QDialog):
    """Resizable lightbox viewer supporting mouse-wheel zoom, drag pan, fit/1:1, and gallery prev/next."""

    def __init__(
        self,
        image_path: str,
        title: str = "Xem ảnh",
        image_paths: Optional[list[str]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Window | Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint
        )
        self._base_title = title
        self._paths: list[Path] = []
        seen: set[str] = set()
        for raw in (image_paths or [image_path]):
            if raw and Path(raw).is_file():
                resolved = str(Path(raw).resolve())
                if resolved not in seen:
                    seen.add(resolved)
                    self._paths.append(Path(raw))

        if image_path and Path(image_path).is_file():
            target_res = str(Path(image_path).resolve())
            if target_res not in seen:
                self._paths.insert(0, Path(image_path))
                self._index = 0
            else:
                self._index = next(
                    (i for i, p in enumerate(self._paths) if str(p.resolve()) == target_res),
                    0,
                )
        elif self._paths:
            self._index = 0
        else:
            self._paths = [Path(image_path)] if image_path else []
            self._index = 0

        self._source_pixmap = QPixmap()
        self._fit_mode = True
        self._zoom = 1.0
        self._dragging = False
        self._drag_origin = QPoint()

        self.resize(1100, 760)
        self.setMinimumSize(600, 440)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(8)

        # Top zoom & navigation toolbar
        toolbar = QFrame()
        toolbar.setObjectName("ActionBar")
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(10, 6, 10, 6)
        tb.setSpacing(6)

        self.prev_btn = QPushButton("◀ Trước")
        self.prev_btn.setProperty("compact", True)
        self.prev_btn.setCursor(Qt.PointingHandCursor)
        self.prev_btn.clicked.connect(self._prev_image)

        self.index_lbl = QLabel("1 / 1")
        self.index_lbl.setObjectName("StatsPill")
        self.index_lbl.setAlignment(Qt.AlignCenter)

        self.next_btn = QPushButton("Sau ▶")
        self.next_btn.setProperty("compact", True)
        self.next_btn.setCursor(Qt.PointingHandCursor)
        self.next_btn.clicked.connect(self._next_image)

        tb.addWidget(self.prev_btn)
        tb.addWidget(self.index_lbl)
        tb.addWidget(self.next_btn)
        tb.addStretch()

        self.zoom_out_btn = QPushButton("➖ Thu nhỏ")
        self.zoom_out_btn.setProperty("compact", True)
        self.zoom_out_btn.setCursor(Qt.PointingHandCursor)
        self.zoom_out_btn.clicked.connect(self._zoom_out)

        self.zoom_lbl = QLabel("100%")
        self.zoom_lbl.setObjectName("StatsPill")
        self.zoom_lbl.setMinimumWidth(60)
        self.zoom_lbl.setAlignment(Qt.AlignCenter)

        self.zoom_in_btn = QPushButton("➕ Phóng to")
        self.zoom_in_btn.setProperty("compact", True)
        self.zoom_in_btn.setCursor(Qt.PointingHandCursor)
        self.zoom_in_btn.clicked.connect(self._zoom_in)

        self.fit_btn = QPushButton("⊡ Vừa khung")
        self.fit_btn.setProperty("compact", True)
        self.fit_btn.setProperty("variant", "soft")
        self.fit_btn.setCursor(Qt.PointingHandCursor)
        self.fit_btn.clicked.connect(self._zoom_fit)

        self.actual_btn = QPushButton("1:1 Gốc")
        self.actual_btn.setProperty("compact", True)
        self.actual_btn.setCursor(Qt.PointingHandCursor)
        self.actual_btn.clicked.connect(self._zoom_actual)

        self.fullscreen_btn = QPushButton("⛶ Toàn màn hình")
        self.fullscreen_btn.setProperty("compact", True)
        self.fullscreen_btn.setCursor(Qt.PointingHandCursor)
        self.fullscreen_btn.clicked.connect(self._toggle_maximize)

        for w in (
            self.zoom_out_btn,
            self.zoom_lbl,
            self.zoom_in_btn,
            self.fit_btn,
            self.actual_btn,
            self.fullscreen_btn,
        ):
            tb.addWidget(w)

        root.addWidget(toolbar)

        # Scrollable zoom & pan canvas
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(False)
        self.scroll_area.setAlignment(Qt.AlignCenter)
        self.scroll_area.setStyleSheet(
            "QScrollArea { background-color: #090C12; border: 1px solid #242E42; border-radius: 10px; }"
        )

        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.setStyleSheet("background-color: transparent;")
        self.scroll_area.setWidget(self.image_label)
        self.scroll_area.viewport().installEventFilter(self)
        self.image_label.installEventFilter(self)

        root.addWidget(self.scroll_area, 1)

        # Footer
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("MutedLabel")
        footer.addWidget(self.meta_label, 1)

        self.photos_btn = QPushButton("🖼 Mở bằng Photos")
        self.photos_btn.setProperty("compact", True)
        self.photos_btn.setCursor(Qt.PointingHandCursor)
        self.photos_btn.clicked.connect(self._open_with_photos)
        footer.addWidget(self.photos_btn)

        self.open_folder_btn = QPushButton("📁 Mở thư mục")
        self.open_folder_btn.setProperty("compact", True)
        self.open_folder_btn.setProperty("variant", "soft")
        self.open_folder_btn.setCursor(Qt.PointingHandCursor)
        self.open_folder_btn.clicked.connect(self._reveal_file)
        footer.addWidget(self.open_folder_btn)

        self.close_btn = QPushButton("Đóng")
        self.close_btn.setProperty("compact", True)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.accept)
        footer.addWidget(self.close_btn)

        root.addLayout(footer)

        self._load_current_image()

    def _current_path(self) -> Optional[Path]:
        if not self._paths or not (0 <= self._index < len(self._paths)):
            return None
        return self._paths[self._index]

    def _load_current_image(self) -> None:
        cur = self._current_path()
        if cur is None:
            self._source_pixmap = QPixmap()
            self.setWindowTitle(self._base_title)
            for w in (self.prev_btn, self.index_lbl, self.next_btn):
                w.setVisible(False)
            self.meta_label.setText("Không có ảnh hợp lệ để hiển thị.")
            self._apply_zoom_render()
            return
        self._source_pixmap = QPixmap(str(cur))
        self.setWindowTitle(f"{self._base_title} — {cur.name}")

        has_multi = len(self._paths) > 1
        for w in (self.prev_btn, self.index_lbl, self.next_btn):
            w.setVisible(has_multi)
        self.index_lbl.setText(f"{self._index + 1} / {len(self._paths)}")

        dims = (
            f"{self._source_pixmap.width()}×{self._source_pixmap.height()} px"
            if not self._source_pixmap.isNull()
            else "Không thể đọc ảnh"
        )
        self.meta_label.setText(
            f"{cur.name}  ·  {dims}  ·  Cuộn chuột để phóng to/thu nhỏ · Kéo chuột để di chuyển · Nhấp đúp để đổi 150%"
        )
        self.meta_label.setToolTip(str(cur))

        self._fit_mode = True
        self._apply_zoom_render()

    def _compute_fit_zoom(self) -> float:
        if self._source_pixmap.isNull():
            return 1.0
        vp = self.scroll_area.viewport().size()
        avail_w = max(200, vp.width() - 24)
        avail_h = max(200, vp.height() - 24)
        zx = avail_w / max(1, self._source_pixmap.width())
        zy = avail_h / max(1, self._source_pixmap.height())
        return max(0.25, min(2.0, min(zx, zy)))

    def _apply_zoom_render(self) -> None:
        if self._source_pixmap.isNull():
            self.image_label.setPixmap(QPixmap())
            self.image_label.setText(f"Không thể hiển thị ảnh:\n{self._current_path()}")
            self.image_label.resize(400, 200)
            self.zoom_lbl.setText("—")
            return

        if self._fit_mode:
            self._zoom = self._compute_fit_zoom()

        self._zoom = max(0.25, min(4.0, self._zoom))
        target_w = max(40, int(round(self._source_pixmap.width() * self._zoom)))
        target_h = max(40, int(round(self._source_pixmap.height() * self._zoom)))

        scaled = self._source_pixmap.scaled(
            target_w, target_h, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        self.image_label.setPixmap(scaled)
        self.image_label.resize(scaled.size())
        self.zoom_lbl.setText(f"{int(round(self._zoom * 100))}%")
        self.image_label.setCursor(
            Qt.OpenHandCursor if not self._fit_mode and self._zoom > 1.0 else Qt.ArrowCursor
        )

    def _zoom_in(self) -> None:
        self._fit_mode = False
        self._zoom = min(4.0, self._zoom * 1.2)
        self._apply_zoom_render()

    def _zoom_out(self) -> None:
        self._fit_mode = False
        self._zoom = max(0.25, self._zoom / 1.2)
        self._apply_zoom_render()

    def _zoom_fit(self) -> None:
        self._fit_mode = True
        self._apply_zoom_render()

    def _zoom_actual(self) -> None:
        self._fit_mode = False
        self._zoom = 1.0
        self._apply_zoom_render()

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self.fullscreen_btn.setText("⛶ Toàn màn hình")
        else:
            self.showMaximized()
            self.fullscreen_btn.setText("🗗 Thu nhỏ cửa sổ")

    def _prev_image(self) -> None:
        if len(self._paths) <= 1:
            return
        self._index = (self._index - 1) % len(self._paths)
        self._load_current_image()

    def _next_image(self) -> None:
        if len(self._paths) <= 1:
            return
        self._index = (self._index + 1) % len(self._paths)
        self._load_current_image()

    def _open_with_photos(self) -> None:
        cur = self._current_path()
        if cur is not None:
            open_path_safely(self, cur, title="Không thể mở ảnh")

    def _reveal_file(self) -> None:
        cur = self._current_path()
        if cur is not None:
            reveal_in_explorer_safely(self, cur)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._fit_mode:
            self._apply_zoom_render()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Left:
            self._prev_image()
            return
        if event.key() == Qt.Key_Right:
            self._next_image()
            return
        if event.key() in (Qt.Key_Plus, Qt.Key_Equal):
            self._zoom_in()
            return
        if event.key() == Qt.Key_Minus:
            self._zoom_out()
            return
        if event.key() == Qt.Key_0:
            self._zoom_fit()
            return
        super().keyPressEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched in (self.scroll_area.viewport(), self.image_label):
            etype = event.type()
            if etype == QEvent.Wheel and isinstance(event, QWheelEvent):
                delta = event.angleDelta().y()
                if delta > 0:
                    self._zoom_in()
                elif delta < 0:
                    self._zoom_out()
                return True
            if etype == QEvent.MouseButtonDblClick and isinstance(event, QMouseEvent):
                if event.button() == Qt.LeftButton:
                    if self._fit_mode or self._zoom < 1.4:
                        self._fit_mode = False
                        self._zoom = 1.5
                        self._apply_zoom_render()
                    else:
                        self._zoom_fit()
                    return True
            if etype == QEvent.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.LeftButton:
                    self._dragging = True
                    self._drag_origin = event.globalPosition().toPoint()
                    self.image_label.setCursor(Qt.ClosedHandCursor)
                    return True
            if etype == QEvent.MouseMove and isinstance(event, QMouseEvent) and self._dragging:
                cur_pt = event.globalPosition().toPoint()
                diff = cur_pt - self._drag_origin
                self._drag_origin = cur_pt
                hbar = self.scroll_area.horizontalScrollBar()
                vbar = self.scroll_area.verticalScrollBar()
                hbar.setValue(hbar.value() - diff.x())
                vbar.setValue(vbar.value() - diff.y())
                return True
            if etype == QEvent.MouseButtonRelease and isinstance(event, QMouseEvent):
                if event.button() == Qt.LeftButton and self._dragging:
                    self._dragging = False
                    self.image_label.setCursor(
                        Qt.OpenHandCursor if not self._fit_mode and self._zoom > 1.0 else Qt.ArrowCursor
                    )
                    return True
        return super().eventFilter(watched, event)
