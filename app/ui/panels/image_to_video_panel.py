"""Image-to-Video panel supporting single image and batch folder/multi-image queue."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig
from app.models import VideoMode, VideoTask
from app.ui.widgets.image_drop_box import IMAGE_EXTENSIONS, IMAGE_FILTER, ImageDropBox
from app.ui.widgets.video_options_bar import VideoOptionsBar


class ImageToVideoPanel(QWidget):
    """Tab for animating single or multiple images into videos."""

    enqueue_requested = Signal(list, bool)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        self.mode_tabs = QTabWidget()
        self.mode_tabs.addTab(self._build_single_tab(), "🖼 Ảnh đơn (Single)")
        self.mode_tabs.addTab(self._build_batch_tab(), "📚 Hàng loạt ảnh (Batch)")
        root.addWidget(self.mode_tabs, 1)

        self.options_bar = VideoOptionsBar(self.config)
        root.addWidget(self.options_bar)

        action_bar = QFrame()
        action_bar.setObjectName("ActionBar")
        action_row = QHBoxLayout(action_bar)
        action_row.setContentsMargins(14, 10, 14, 10)
        action_row.setSpacing(10)

        hint = QLabel("Hỗ trợ kéo thả ảnh trực tiếp hoặc chọn hàng loạt cả thư mục")
        hint.setObjectName("MutedLabel")
        action_row.addWidget(hint)
        action_row.addStretch()

        self.engine_override_combo = QComboBox()
        self.engine_override_combo.addItem("Engine: Theo Cài đặt", "")
        self.engine_override_combo.addItem("🎬 ComfyUI Wan (0đ)", "comfyui_wan")
        self.engine_override_combo.addItem("⚡ fal.ai Kling", "fal_kling")
        self.engine_override_combo.addItem("⚡ fal.ai Wan", "fal_wan")
        self.engine_override_combo.addItem("✨ Gemini / Veo", "interactions")
        action_row.addWidget(self.engine_override_combo)

        self.add_queue_btn = QPushButton("➕ Thêm vào hàng đợi")
        self.add_queue_btn.setProperty("variant", "primary")
        self.add_queue_btn.setCursor(Qt.PointingHandCursor)
        self.add_queue_btn.clicked.connect(lambda: self._submit(auto_start=False))

        self.run_now_btn = QPushButton("🚀 Thêm && Chạy ngay")
        self.run_now_btn.setProperty("variant", "success")
        self.run_now_btn.setCursor(Qt.PointingHandCursor)
        self.run_now_btn.clicked.connect(lambda: self._submit(auto_start=True))

        action_row.addWidget(self.add_queue_btn)
        action_row.addWidget(self.run_now_btn)
        root.addWidget(action_bar)

    def _build_single_tab(self) -> QWidget:
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setSpacing(12)

        drop_wrap = QWidget()
        drop_wrap_layout = QVBoxLayout(drop_wrap)
        drop_wrap_layout.setContentsMargins(0, 12, 0, 0)
        drop_wrap_layout.setSpacing(0)

        self.single_drop = ImageDropBox("Ảnh đầu vào (Khung hình đầu)", min_height=240)
        self.single_drop.setMinimumWidth(280)
        self.single_drop.setMaximumWidth(340)
        drop_wrap_layout.addWidget(self.single_drop)
        layout.addWidget(drop_wrap)

        prompt_box = QGroupBox("Mô tả chuyển động cho ảnh")
        p_layout = QVBoxLayout(prompt_box)
        self.single_prompt = QPlainTextEdit()
        self.single_prompt.setPlaceholderText(
            "Mô tả chuyển động camera, biểu cảm nhân vật, hiệu ứng ánh sáng, âm thanh...\n"
            "Ví dụ: Camera slowly pushes in as the woman smiles, hair gently blowing in the warm evening breeze."
        )
        p_layout.addWidget(self.single_prompt)
        layout.addWidget(prompt_box, 1)
        return widget

    def _build_batch_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)

        ctrl_row = QHBoxLayout()
        self.add_imgs_btn = QPushButton("➕ Chọn nhiều ảnh")
        self.add_imgs_btn.clicked.connect(self._add_batch_images)
        self.add_folder_btn = QPushButton("📁 Thêm cả thư mục")
        self.add_folder_btn.clicked.connect(self._add_batch_folder)
        self.remove_rows_btn = QPushButton("🗑 Xóa dòng chọn")
        self.remove_rows_btn.clicked.connect(self._remove_selected_rows)
        self.clear_batch_btn = QPushButton("🧹 Xóa tất cả")
        self.clear_batch_btn.clicked.connect(lambda: self.batch_table.setRowCount(0))
        ctrl_row.addWidget(self.add_imgs_btn)
        ctrl_row.addWidget(self.add_folder_btn)
        ctrl_row.addWidget(self.remove_rows_btn)
        ctrl_row.addWidget(self.clear_batch_btn)
        ctrl_row.addStretch()
        layout.addLayout(ctrl_row)

        shared_row = QHBoxLayout()
        shared_row.addWidget(QLabel("Prompt dùng chung:"))
        self.shared_prompt_edit = QLineEdit()
        self.shared_prompt_edit.setPlaceholderText(
            "Ví dụ: Subtle cinematic camera zoom in, natural motion, soft ambient sound"
        )
        self.apply_shared_btn = QPushButton("Áp dụng cho tất cả")
        self.apply_shared_btn.setProperty("variant", "soft")
        self.apply_shared_btn.clicked.connect(self._apply_shared_prompt)
        shared_row.addWidget(self.shared_prompt_edit, 1)
        shared_row.addWidget(self.apply_shared_btn)
        layout.addLayout(shared_row)

        self.batch_table = QTableWidget(0, 3)
        self.batch_table.setHorizontalHeaderLabels(["Ảnh", "Tên file", "Prompt chuyển động"])
        self.batch_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.batch_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.batch_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.batch_table.verticalHeader().setVisible(False)
        self.batch_table.verticalHeader().setDefaultSectionSize(62)
        self.batch_table.setAlternatingRowColors(True)
        self.batch_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.batch_table.setShowGrid(False)
        self.batch_table.setIconSize(QSize(50, 50))
        layout.addWidget(self.batch_table, 1)
        return widget

    def update_config(self, config: AppConfig) -> None:
        """Refresh active configuration."""
        self.config = config
        self.options_bar.apply_defaults(config)

    def set_single_image(self, image_path: str) -> None:
        """Preload an image into Single tab (e.g., extracted last frame)."""
        self.mode_tabs.setCurrentIndex(0)
        self.single_drop.set_image(image_path)

    def _add_batch_images(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Chọn nhiều ảnh", "", IMAGE_FILTER
        )
        self._append_images(files)

    def _add_batch_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa ảnh")
        if not folder:
            return
        files = [
            str(p)
            for p in sorted(Path(folder).iterdir())
            if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        ]
        self._append_images(files)

    @staticmethod
    def _norm_path(path: str) -> str:
        try:
            return os.path.normcase(str(Path(path).resolve()))
        except OSError:
            return os.path.normcase(str(path))

    def _append_images(self, paths: list[str]) -> None:
        existing = {
            self._norm_path(str(self.batch_table.item(r, 1).data(Qt.UserRole) or ""))
            for r in range(self.batch_table.rowCount())
            if self.batch_table.item(r, 1) is not None
        }
        default_prompt = self.shared_prompt_edit.text().strip() or (
            "Smooth cinematic motion bringing the scene to life"
        )
        for img_path in paths:
            if not img_path or not Path(img_path).is_file():
                continue
            norm = self._norm_path(img_path)
            if norm in existing:
                continue
            existing.add(norm)
            row = self.batch_table.rowCount()
            self.batch_table.insertRow(row)

            thumb_item = QTableWidgetItem()
            reader = QImageReader(img_path)
            reader.setAutoTransform(True)
            src_sz = reader.size()
            if src_sz.isValid():
                reader.setScaledSize(src_sz.scaled(QSize(48, 48), Qt.KeepAspectRatio))
            qimg = reader.read()
            if not qimg.isNull():
                thumb_item.setIcon(QIcon(QPixmap.fromImage(qimg)))
            thumb_item.setFlags(thumb_item.flags() & ~Qt.ItemIsEditable)
            self.batch_table.setItem(row, 0, thumb_item)

            name_item = QTableWidgetItem(Path(img_path).name)
            name_item.setData(Qt.UserRole, img_path)
            name_item.setToolTip(img_path)
            name_item.setFlags(name_item.flags() & ~Qt.ItemIsEditable)
            self.batch_table.setItem(row, 1, name_item)

            prompt_item = QTableWidgetItem(default_prompt)
            self.batch_table.setItem(row, 2, prompt_item)

    def _remove_selected_rows(self) -> None:
        rows = sorted({idx.row() for idx in self.batch_table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.batch_table.removeRow(row)

    def _apply_shared_prompt(self) -> None:
        text = self.shared_prompt_edit.text().strip()
        if not text:
            return
        for row in range(self.batch_table.rowCount()):
            item = self.batch_table.item(row, 2)
            if item is not None:
                item.setText(text)

    def _submit(self, auto_start: bool) -> None:
        opts = self.options_bar.get_values()
        override_engine = str(self.engine_override_combo.currentData() or "").strip()
        chosen_engine = override_engine or self.config.engine
        chosen_model = self.config.model
        if chosen_engine == "comfyui_wan":
            chosen_model = self.config.comfyui_wan_model
        elif chosen_engine == "fal_kling":
            chosen_model = self.config.fal_video_model
        elif chosen_engine == "fal_wan":
            chosen_model = "fal-ai/wan-i2v"
        tasks: list[VideoTask] = []

        if self.mode_tabs.currentIndex() == 0:
            img = self.single_drop.get_image()
            prompt = self.single_prompt.toPlainText().strip()
            if not img:
                QMessageBox.warning(self, "Thiếu ảnh", "Vui lòng chọn 1 ảnh đầu vào.")
                return
            if not prompt:
                prompt = "Smooth cinematic motion bringing the image to life."
            tasks.append(
                VideoTask(
                    mode=VideoMode.IMAGE_TO_VIDEO,
                    prompt=prompt,
                    negative_prompt=opts["negative_prompt"],
                    engine=chosen_engine,
                    model=chosen_model,
                    aspect_ratio=opts["aspect_ratio"],
                    duration_seconds=opts["duration_seconds"],
                    resolution=opts["resolution"],
                    start_image=img,
                )
            )
        else:
            if self.batch_table.rowCount() == 0:
                QMessageBox.warning(self, "Chưa có ảnh", "Vui lòng thêm ít nhất 1 ảnh vào bảng.")
                return
            for row in range(self.batch_table.rowCount()):
                img = str(self.batch_table.item(row, 1).data(Qt.UserRole) or "")
                prompt = self.batch_table.item(row, 2).text().strip()
                if not prompt:
                    prompt = "Smooth cinematic motion bringing the image to life."
                if img:
                    tasks.append(
                        VideoTask(
                            mode=VideoMode.IMAGE_TO_VIDEO,
                            prompt=prompt,
                            negative_prompt=opts["negative_prompt"],
                            engine=chosen_engine,
                            model=chosen_model,
                            aspect_ratio=opts["aspect_ratio"],
                            duration_seconds=opts["duration_seconds"],
                            resolution=opts["resolution"],
                            start_image=img,
                        )
                    )

        if tasks:
            self.enqueue_requested.emit(tasks, auto_start)

