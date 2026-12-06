"""Text-to-Video panel supporting batch prompts and AI prompt enhancement."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig
from app.models import VideoMode, VideoTask
from app.services.gemini_video_service import GeminiVideoService
from app.ui.widgets.async_worker import AsyncCallThread
from app.ui.widgets.video_options_bar import VideoOptionsBar


class TextToVideoPanel(QWidget):
    """Tab for generating videos from single or batch text prompts."""

    enqueue_requested = Signal(list, bool)  # list[VideoTask], auto_start

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._enhance_thread: Optional[AsyncCallThread] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        prompt_group = QGroupBox("Nhập Prompt tạo Video (Hỗ trợ hàng loạt)")
        p_layout = QVBoxLayout(prompt_group)
        p_layout.setSpacing(10)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)
        self.single_mode_cb = QCheckBox("Gộp toàn bộ nội dung thành 1 prompt duy nhất")
        self.single_mode_cb.setToolTip(
            "Mặc định mỗi dòng là 1 video riêng biệt. Bật tùy chọn này nếu prompt của bạn dài nhiều dòng."
        )
        top_bar.addWidget(self.single_mode_cb)
        top_bar.addStretch()

        self.import_btn = QPushButton("📂 Nhập .txt / .csv")
        self.import_btn.clicked.connect(self._import_prompts)
        self.enhance_btn = QPushButton("✨ Tối ưu Prompt (Gemini)")
        self.enhance_btn.setProperty("variant", "soft")
        self.enhance_btn.clicked.connect(self._enhance_prompts)
        self.clear_btn = QPushButton("🧹 Xóa")
        self.clear_btn.setProperty("variant", "ghost")
        self.clear_btn.clicked.connect(self._clear_prompts)

        top_bar.addWidget(self.import_btn)
        top_bar.addWidget(self.enhance_btn)
        top_bar.addWidget(self.clear_btn)
        p_layout.addLayout(top_bar)

        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setPlaceholderText(
            "Mỗi dòng là 1 prompt (tạo hàng loạt nhiều video).\n"
            "Ví dụ:\n"
            "A cinematic drone shot over misty pine mountains at golden sunrise, soft wind audio\n"
            "A close-up slow-motion shot of raindrops falling on neon-lit Tokyo street at night"
        )
        self.prompt_edit.setMinimumHeight(210)
        p_layout.addWidget(self.prompt_edit)
        root.addWidget(prompt_group, 1)

        self.options_bar = VideoOptionsBar(self.config)
        root.addWidget(self.options_bar)

        action_bar = QFrame()
        action_bar.setObjectName("ActionBar")
        action_row = QHBoxLayout(action_bar)
        action_row.setContentsMargins(14, 10, 14, 10)
        action_row.setSpacing(10)

        self.count_label = QLabel("Số lượng video sẽ tạo: 0")
        self.count_label.setObjectName("StatsPill")
        action_row.addWidget(self.count_label)
        action_row.addStretch()

        self.add_queue_btn = QPushButton("➕ Thêm vào hàng đợi")
        self.add_queue_btn.setProperty("variant", "primary")
        self.add_queue_btn.clicked.connect(lambda: self._submit(auto_start=False))

        self.run_now_btn = QPushButton("🚀 Thêm && Chạy ngay")
        self.run_now_btn.setProperty("variant", "success")
        self.run_now_btn.clicked.connect(lambda: self._submit(auto_start=True))

        action_row.addWidget(self.add_queue_btn)
        action_row.addWidget(self.run_now_btn)
        root.addWidget(action_bar)

        self.prompt_edit.textChanged.connect(self._update_count)
        self.single_mode_cb.toggled.connect(self._update_count)

    def update_config(self, config: AppConfig) -> None:
        """Refresh active configuration."""
        self.config = config
        self.options_bar.apply_defaults(config)

    def stop_workers(self) -> None:
        """Cancel and wait for prompt-enhancement thread before closing."""
        if self._enhance_thread is not None:
            try:
                if self._enhance_thread.isRunning():
                    self._enhance_thread.request_cancel()
                    self._enhance_thread.wait(1500)
            except RuntimeError:
                pass
            self._enhance_thread = None

    def _get_prompts(self) -> list[str]:
        raw = self.prompt_edit.toPlainText().strip()
        if not raw:
            return []
        if self.single_mode_cb.isChecked():
            return [raw]
        return [line.strip() for line in raw.splitlines() if line.strip()]

    def _update_count(self) -> None:
        prompts = self._get_prompts()
        self.count_label.setText(f"Số lượng video sẽ tạo: {len(prompts)}")

    def _clear_prompts(self) -> None:
        self.prompt_edit.clear()

    def _import_prompts(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Nhập danh sách Prompt",
            "",
            "Text / CSV (*.txt *.csv);;Tất cả (*.*)",
        )
        if not file_path:
            return
        try:
            path = Path(file_path)
            lines: list[str] = []
            if path.suffix.lower() == ".csv":
                with path.open("r", encoding="utf-8-sig", newline="") as f:
                    reader = csv.reader(f)
                    for row in reader:
                        if row and row[0].strip():
                            text = row[0].strip()
                            if text.lower() in ("prompt", "prompts"):
                                continue
                            lines.append(text)
            else:
                content = path.read_text(encoding="utf-8-sig")
                lines = [ln.strip() for ln in content.splitlines() if ln.strip()]

            if not lines:
                QMessageBox.information(self, "Thông báo", "File không có prompt hợp lệ.")
                return

            existing = self.prompt_edit.toPlainText().strip()
            combined = f"{existing}\n" + "\n".join(lines) if existing else "\n".join(lines)
            self.prompt_edit.setPlainText(combined.strip())
        except Exception as exc:
            QMessageBox.warning(self, "Lỗi đọc file", f"Không thể đọc file: {exc}")

    def _enhance_prompts(self) -> None:
        prompts = self._get_prompts()
        if not prompts:
            QMessageBox.information(self, "Thiếu nội dung", "Vui lòng nhập ít nhất 1 prompt.")
            return

        if len(prompts) > 10:
            reply = QMessageBox.question(
                self,
                "Xác nhận",
                f"Bạn đang có {len(prompts)} prompt. Tối ưu toàn bộ bằng Gemini có thể mất vài chục giây. Tiếp tục?",
            )
            if reply != QMessageBox.Yes:
                return

        self.enhance_btn.setEnabled(False)
        self.enhance_btn.setText("⏳ Đang tối ưu...")

        def run_enhance() -> list[str]:
            service = GeminiVideoService(self.config)
            return [service.enhance_prompt(p) for p in prompts]

        self._enhance_thread = AsyncCallThread(run_enhance, parent=self)
        self._enhance_thread.finished_ok.connect(self._on_enhance_ok)
        self._enhance_thread.finished_err.connect(self._on_enhance_err)
        self._enhance_thread.start()

    def _on_enhance_ok(self, enhanced_list: list[str]) -> None:
        self._enhance_thread = None
        self.enhance_btn.setEnabled(True)
        self.enhance_btn.setText("✨ Tối ưu Prompt (Gemini)")
        if self.single_mode_cb.isChecked() and enhanced_list:
            self.prompt_edit.setPlainText(enhanced_list[0])
        else:
            self.prompt_edit.setPlainText("\n".join(enhanced_list))

    def _on_enhance_err(self, error_msg: str) -> None:
        self._enhance_thread = None
        self.enhance_btn.setEnabled(True)
        self.enhance_btn.setText("✨ Tối ưu Prompt (Gemini)")
        QMessageBox.warning(self, "Lỗi tối ưu Prompt", error_msg)

    def _submit(self, auto_start: bool) -> None:
        prompts = self._get_prompts()
        if not prompts:
            QMessageBox.warning(self, "Thiếu Prompt", "Vui lòng nhập ít nhất 1 prompt để tạo video.")
            return

        opts = self.options_bar.get_values()
        tasks = [
            VideoTask(
                mode=VideoMode.TEXT_TO_VIDEO,
                prompt=p,
                negative_prompt=opts["negative_prompt"],
                engine=self.config.engine,
                model=self.config.model,
                aspect_ratio=opts["aspect_ratio"],
                duration_seconds=opts["duration_seconds"],
                resolution=opts["resolution"],
            )
            for p in prompts
        ]
        self.enqueue_requested.emit(tasks, auto_start)

