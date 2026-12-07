"""Start/End Frame interpolation panel for seamless scene transitions."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig, validate_engine_credentials
from app.models import VideoMode, VideoTask
from app.ui.widgets.image_drop_box import ImageDropBox
from app.ui.widgets.video_options_bar import VideoOptionsBar


class StartEndPanel(QWidget):
    """Tab for generating transition videos between a start frame and end frame."""

    enqueue_requested = Signal(list, bool)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._staged_pairs: list[tuple[str, str, str]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        content = QWidget()
        body_layout = QVBoxLayout(content)
        body_layout.setContentsMargins(0, 0, 4, 4)
        body_layout.setSpacing(10)

        frames_row = QHBoxLayout()
        frames_row.setSpacing(10)

        self.start_box = ImageDropBox("Khung hình đầu (Start Frame)", min_height=168)
        self.start_box.setMaximumHeight(196)
        self.swap_btn = QPushButton("⇄\nĐảo")
        self.swap_btn.setProperty("variant", "soft")
        self.swap_btn.setCursor(Qt.PointingHandCursor)
        self.swap_btn.setToolTip("Đảo ngược khung hình đầu & khung hình cuối")
        self.swap_btn.setFixedWidth(58)
        self.swap_btn.clicked.connect(self._swap_frames)
        self.end_box = ImageDropBox("Khung hình cuối (End Frame)", min_height=168)
        self.end_box.setMaximumHeight(196)

        frames_row.addWidget(self.start_box, 1)
        frames_row.addWidget(self.swap_btn, 0, Qt.AlignVCenter)
        frames_row.addWidget(self.end_box, 1)
        body_layout.addLayout(frames_row)

        prompt_group = QGroupBox("Mô tả chuyển cảnh giữa 2 khung hình")
        p_layout = QVBoxLayout(prompt_group)
        p_layout.setSpacing(6)
        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setMinimumHeight(56)
        self.prompt_edit.setMaximumHeight(74)
        self.prompt_edit.setPlaceholderText(
            "Mô tả diễn biến từ khung hình đầu tới khung hình cuối...\n"
            "Ví dụ: Smooth camera transition as the character turns around and daylight fades into sunset."
        )
        p_layout.addWidget(self.prompt_edit)

        stage_btn_row = QHBoxLayout()
        stage_btn_row.setSpacing(8)
        self.stage_btn = QPushButton("📥 Lưu cặp này vào danh sách chờ bên dưới")
        self.stage_btn.setProperty("variant", "soft")
        self.stage_btn.setCursor(Qt.PointingHandCursor)
        self.stage_btn.clicked.connect(self._stage_current_pair)
        self.remove_stage_btn = QPushButton("🗑 Xóa cặp đã chọn")
        self.remove_stage_btn.setProperty("variant", "ghost")
        self.remove_stage_btn.setCursor(Qt.PointingHandCursor)
        self.remove_stage_btn.clicked.connect(self._remove_staged_pair)
        stage_btn_row.addWidget(self.stage_btn)
        stage_btn_row.addWidget(self.remove_stage_btn)
        stage_btn_row.addStretch()
        p_layout.addLayout(stage_btn_row)
        body_layout.addWidget(prompt_group)

        staged_group = QGroupBox("Danh sách cặp chuyển cảnh chờ")
        staged_layout = QVBoxLayout(staged_group)
        self.staged_table = QTableWidget(0, 3)
        self.staged_table.setHorizontalHeaderLabels(
            ["Khung đầu", "Khung cuối", "Prompt chuyển cảnh"]
        )
        self.staged_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.staged_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.staged_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.staged_table.verticalHeader().setVisible(False)
        self.staged_table.verticalHeader().setDefaultSectionSize(32)
        self.staged_table.setAlternatingRowColors(True)
        self.staged_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.staged_table.setShowGrid(False)
        self.staged_table.setMinimumHeight(92)
        self.staged_table.setMaximumHeight(130)
        staged_layout.addWidget(self.staged_table)
        body_layout.addWidget(staged_group, 1)

        self.options_bar = VideoOptionsBar(self.config)
        body_layout.addWidget(self.options_bar)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        action_bar = QFrame()
        action_bar.setObjectName("ActionBar")
        action_row = QHBoxLayout(action_bar)
        action_row.setContentsMargins(14, 10, 14, 10)
        action_row.setSpacing(10)

        hint = QLabel("Chọn 2 khung hình hoặc xếp nhiều cặp vào danh sách chờ trước khi chạy")
        hint.setObjectName("MutedLabel")
        action_row.addWidget(hint)
        action_row.addStretch()

        self.engine_override_combo = QComboBox()
        self.engine_override_combo.addItem("Engine: Theo Cài đặt", "")
        self.engine_override_combo.addItem("🎬 ComfyUI Wan (0đ)", "comfyui_wan")
        self.engine_override_combo.addItem("⚡ fal.ai Kling Start-End", "fal_kling")
        self.engine_override_combo.addItem("✨ Gemini / Veo", "veo")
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

    def update_config(self, config: AppConfig) -> None:
        """Refresh active configuration."""
        self.config = config
        self.options_bar.apply_defaults(config)

    def set_start_image(self, image_path: str) -> None:
        """Preload start frame (e.g., last frame extracted from previous clip)."""
        self.start_box.set_image(image_path)

    def _swap_frames(self) -> None:
        s = self.start_box.get_image()
        e = self.end_box.get_image()
        self.start_box.set_image(e)
        self.end_box.set_image(s)

    def _stage_current_pair(self) -> None:
        s = self.start_box.get_image()
        e = self.end_box.get_image()
        if not s or not e:
            QMessageBox.warning(self, "Thiếu ảnh", "Cần chọn đủ cả Khung hình đầu và Khung hình cuối.")
            return
        prompt = (
            self.prompt_edit.toPlainText().strip()
            or "Smooth cinematic transition from start frame to end frame."
        )
        self._staged_pairs.append((s, e, prompt))
        row = self.staged_table.rowCount()
        self.staged_table.insertRow(row)

        start_item = QTableWidgetItem(Path(s).name)
        start_item.setToolTip(s)
        start_item.setFlags(start_item.flags() & ~Qt.ItemIsEditable)
        self.staged_table.setItem(row, 0, start_item)

        end_item = QTableWidgetItem(Path(e).name)
        end_item.setToolTip(e)
        end_item.setFlags(end_item.flags() & ~Qt.ItemIsEditable)
        self.staged_table.setItem(row, 1, end_item)

        prompt_item = QTableWidgetItem(prompt)
        prompt_item.setToolTip(prompt)
        self.staged_table.setItem(row, 2, prompt_item)

    def _remove_staged_pair(self) -> None:
        rows = sorted({idx.row() for idx in self.staged_table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.staged_table.removeRow(r)
            if 0 <= r < len(self._staged_pairs):
                self._staged_pairs.pop(r)

    def _submit(self, auto_start: bool) -> None:
        pairs = list(self._staged_pairs)
        used_staged = bool(pairs)
        if not pairs:
            s = self.start_box.get_image()
            e = self.end_box.get_image()
            if not s or not e:
                QMessageBox.warning(
                    self,
                    "Thiếu khung hình",
                    "Vui lòng chọn cả Khung hình đầu và Khung hình cuối (hoặc lưu vào danh sách chờ).",
                )
                return
            prompt = (
                self.prompt_edit.toPlainText().strip()
                or "Smooth cinematic transition from start frame to end frame."
            )
            pairs = [(s, e, prompt)]
        else:
            updated_pairs: list[tuple[str, str, str]] = []
            for row, (s, e, fallback_prompt) in enumerate(pairs):
                if not Path(s).is_file() or not Path(e).is_file():
                    QMessageBox.warning(
                        self,
                        "Thiếu file ảnh",
                        f"Cặp khung hình dòng {row + 1} có file ảnh không còn tồn tại.",
                    )
                    return
                item = self.staged_table.item(row, 2)
                prompt_text = (item.text().strip() if item else "") or fallback_prompt
                updated_pairs.append((s, e, prompt_text))
            pairs = updated_pairs

        opts = self.options_bar.get_values()
        override_engine = str(self.engine_override_combo.currentData() or "").strip()
        chosen_engine = override_engine or self.config.engine
        chosen_model = self.config.model
        if chosen_engine == "comfyui_wan":
            chosen_model = self.config.comfyui_wan_model
        elif chosen_engine.startswith("fal"):
            chosen_model = self.config.fal_start_end_model
        tasks = [
            VideoTask(
                mode=VideoMode.START_END_FRAME,
                prompt=p,
                negative_prompt=opts["negative_prompt"],
                engine=chosen_engine,
                model=chosen_model,
                aspect_ratio=opts["aspect_ratio"],
                duration_seconds=opts["duration_seconds"],
                resolution=opts["resolution"],
                start_image=s,
                end_image=e,
            )
            for s, e, p in pairs
        ]
        creds_ok, _ = validate_engine_credentials(self.config, chosen_engine)
        can_accept = (not auto_start) or creds_ok
        self.enqueue_requested.emit(tasks, auto_start)
        if used_staged and can_accept:
            self._staged_pairs.clear()
            self.staged_table.setRowCount(0)
