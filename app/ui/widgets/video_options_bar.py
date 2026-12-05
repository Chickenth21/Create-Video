"""Shared video parameter controls (aspect ratio, duration, resolution, negative prompt)."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
)

from app.config import AppConfig


class VideoOptionsBar(QGroupBox):
    """Reusable group box containing common video generation parameters."""

    def __init__(self, config: AppConfig, title: str = "Cấu hình Video", parent=None) -> None:
        super().__init__(title, parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(2, 4, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)

        grid.addWidget(QLabel("Tỉ lệ:"), 0, 0)
        self.aspect_combo = QComboBox()
        self.aspect_combo.addItem("16:9 (Ngang — YouTube)", "16:9")
        self.aspect_combo.addItem("9:16 (Dọc — TikTok/Reels)", "9:16")
        self.aspect_combo.setMinimumHeight(34)
        self.aspect_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.aspect_combo.setMinimumContentsLength(6)
        grid.addWidget(self.aspect_combo, 0, 1)

        grid.addWidget(QLabel("Thời lượng:"), 0, 2)
        self.duration_combo = QComboBox()
        for sec in (4, 6, 8, 10, 15):
            self.duration_combo.addItem(f"{sec} giây", sec)
        self.duration_combo.setMinimumHeight(34)
        self.duration_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.duration_combo.setMinimumContentsLength(5)
        grid.addWidget(self.duration_combo, 0, 3)

        grid.addWidget(QLabel("Chất lượng:"), 0, 4)
        self.resolution_combo = QComboBox()
        for res in ("360p", "720p", "1080p", "4k"):
            self.resolution_combo.addItem(res, res)
        self.resolution_combo.setMinimumHeight(34)
        self.resolution_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.resolution_combo.setMinimumContentsLength(4)
        grid.addWidget(self.resolution_combo, 0, 5)

        grid.addWidget(QLabel("Tránh (Negative):"), 1, 0)
        self.negative_edit = QLineEdit()
        self.negative_edit.setMinimumHeight(34)
        self.negative_edit.setPlaceholderText(
            "Ví dụ: blurry, distorted faces, watermark, low quality, jittery motion"
        )
        grid.addWidget(self.negative_edit, 1, 1, 1, 5)

        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(3, 1)
        grid.setColumnStretch(5, 1)

        self.apply_defaults(config)

    def apply_defaults(self, config: AppConfig) -> None:
        """Select default options from AppConfig."""
        idx_ar = self.aspect_combo.findData(config.default_aspect_ratio)
        if idx_ar >= 0:
            self.aspect_combo.setCurrentIndex(idx_ar)

        idx_dur = self.duration_combo.findData(config.default_duration)
        if idx_dur >= 0:
            self.duration_combo.setCurrentIndex(idx_dur)

        idx_res = self.resolution_combo.findData(config.default_resolution)
        if idx_res >= 0:
            self.resolution_combo.setCurrentIndex(idx_res)

    def get_values(self) -> dict:
        """Return selected video option dictionary."""
        return {
            "aspect_ratio": str(self.aspect_combo.currentData() or "16:9"),
            "duration_seconds": int(self.duration_combo.currentData() or 8),
            "resolution": str(self.resolution_combo.currentData() or "720p"),
            "negative_prompt": self.negative_edit.text().strip(),
        }

