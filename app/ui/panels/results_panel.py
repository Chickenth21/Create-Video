"""Results, Queue control, Multi-turn Edit, Last-Frame Extraction, and FFmpeg Merge panel."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig
from app.models import TaskStatus, VideoMode, VideoTask
from app.services.ffmpeg_service import FFmpegService
from app.services.task_queue import TaskQueueManager
from app.ui.panels._desktop_utils import open_path_safely, reveal_in_explorer_safely
from app.ui.widgets.async_worker import AsyncCallThread
from app.ui.widgets.flow_layout import FlowLayout

STATUS_COLORS = {
    TaskStatus.PENDING: ("#1E293B", "#CBD5E1"),
    TaskStatus.RUNNING: ("#172E4F", "#7DD3FC"),
    TaskStatus.DOWNLOADING: ("#2B1F54", "#C4B5FD"),
    TaskStatus.COMPLETED: ("#0F3325", "#6EE7B7"),
    TaskStatus.FAILED: ("#3F151A", "#FCA5A5"),
    TaskStatus.CANCELLED: ("#3D2B10", "#FCD34D"),
}


class ResultsPanel(QWidget):
    """Tab showing batch queue status, video outputs, FFmpeg tools, and live logs."""

    send_frame_requested = Signal(str, str)  # image_path, target ("start_end" | "image_to_video")

    def __init__(
        self,
        config: AppConfig,
        queue_manager: TaskQueueManager,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.queue = queue_manager
        self._ffmpeg_thread: Optional[AsyncCallThread] = None
        self._extract_thread: Optional[AsyncCallThread] = None
        self._checked_ids: set[str] = set()
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self.refresh_table)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Filter & Stats bar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.select_all_cb = QCheckBox("Chọn tất cả")
        self.select_all_cb.toggled.connect(self._toggle_select_all)
        filter_row.addWidget(self.select_all_cb)

        filter_row.addWidget(QLabel("Lọc trạng thái:"))
        self.status_filter = QComboBox()
        self.status_filter.addItem("Tất cả", "all")
        for st in TaskStatus:
            self.status_filter.addItem(st.label_vi, st.value)
        self.status_filter.currentIndexChanged.connect(self.refresh_table)
        filter_row.addWidget(self.status_filter)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Tìm theo prompt hoặc ID...")
        self.search_edit.textChanged.connect(lambda _t: self._search_timer.start())
        filter_row.addWidget(self.search_edit, 1)

        self.stats_label = QLabel("Tổng: 0")
        self.stats_label.setObjectName("StatsPill")
        filter_row.addWidget(self.stats_label)
        root.addLayout(filter_row)

        # Responsive wrapping toolbar
        tools_bar = QFrame()
        tools_bar.setObjectName("ActionBar")
        tools_flow = FlowLayout(tools_bar, margin=8, h_spacing=6, v_spacing=6)

        self.start_btn = QPushButton("▶ Chạy hàng đợi")
        self.start_btn.setProperty("variant", "success")
        self.start_btn.clicked.connect(self.queue.start_pending)

        self.stop_btn = QPushButton("⏹ Dừng")
        self.stop_btn.setToolTip("Dừng tất cả tác vụ đang chạy")
        self.stop_btn.setProperty("variant", "danger")
        self.stop_btn.clicked.connect(self.queue.cancel_all)

        self.retry_failed_btn = QPushButton("🔄 Chạy lại lỗi")
        self.retry_failed_btn.clicked.connect(self.queue.retry_failed)

        self.retry_sel_btn = QPushButton("🔄 Chạy lại chọn")
        self.retry_sel_btn.clicked.connect(self._retry_selected)

        self.edit_scene_btn = QPushButton("✨ Sửa / Nối cảnh")
        self.edit_scene_btn.setToolTip("Sửa hoặc nối tiếp cảnh bằng Gemini Interactions API")
        self.edit_scene_btn.setProperty("variant", "soft")
        self.edit_scene_btn.clicked.connect(self._edit_selected_video)

        self.extract_frame_btn = QPushButton("🖼 Trích frame cuối")
        self.extract_frame_btn.clicked.connect(self._extract_last_frame)

        self.merge_btn = QPushButton("🎬 Ghép video")
        self.merge_btn.setToolTip("Ghép các video đã hoàn thành được tích chọn")
        self.merge_btn.setProperty("variant", "primary")
        self.merge_btn.clicked.connect(self._merge_selected_videos)

        self.delete_btn = QPushButton("🗑 Xóa")
        self.delete_btn.setToolTip("Xóa các tác vụ đã chọn khỏi danh sách")
        self.delete_btn.setProperty("variant", "ghost")
        self.delete_btn.clicked.connect(self._delete_selected)

        for btn in (
            self.start_btn,
            self.stop_btn,
            self.retry_failed_btn,
            self.retry_sel_btn,
            self.edit_scene_btn,
            self.extract_frame_btn,
            self.merge_btn,
            self.delete_btn,
        ):
            btn.setProperty("compact", True)
            btn.setCursor(Qt.PointingHandCursor)
            tools_flow.addWidget(btn)

        root.addWidget(tools_bar)

        # Results Table
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["Chọn", "ID", "Chế độ", "Prompt", "Model", "Trạng thái", "Tiến độ / Kết quả", "Thao tác"]
        )
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(44)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 52)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 68)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        self.table.setColumnWidth(2, 118)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Interactive)
        self.table.setColumnWidth(4, 128)
        header.setSectionResizeMode(5, QHeaderView.Fixed)
        self.table.setColumnWidth(5, 114)
        header.setSectionResizeMode(6, QHeaderView.Interactive)
        self.table.setColumnWidth(6, 132)
        header.setSectionResizeMode(7, QHeaderView.Fixed)
        self.table.setColumnWidth(7, 120)
        self.table.setTextElideMode(Qt.ElideRight)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setShowGrid(False)
        root.addWidget(self.table, 3)

        # Log output
        log_group = QGroupBox("Nhật ký hoạt động (Log)")
        log_layout = QVBoxLayout(log_group)
        log_layout.setContentsMargins(8, 10, 8, 8)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(135)
        log_layout.addWidget(self.log_view)
        root.addWidget(log_group, 1)

        # Connect queue signals
        self.queue.tasks_changed.connect(self.refresh_table)
        self.queue.task_updated.connect(self._on_task_updated)
        self.queue.log_message.connect(self.append_log)

        self.refresh_table()

    def update_config(self, config: AppConfig) -> None:
        """Refresh active configuration."""
        self.config = config

    def stop_workers(self) -> None:
        """Stop FFmpeg merge/extract threads cleanly before exit."""
        self._search_timer.stop()
        for attr in ("_ffmpeg_thread", "_extract_thread"):
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        worker.request_cancel()
                        worker.wait(2000)
                except RuntimeError:
                    pass
                setattr(self, attr, None)

    def append_log(self, text: str) -> None:
        """Append a log line and auto-scroll."""
        self.log_view.appendPlainText(text)

    def _filtered_tasks(self) -> list[VideoTask]:
        status_val = self.status_filter.currentData()
        query = self.search_edit.text().strip().lower()
        tasks = list(reversed(self.queue.list_tasks_snapshot()))
        result: list[VideoTask] = []
        for task in tasks:
            if status_val != "all" and task.status.value != status_val:
                continue
            if query and query not in task.prompt.lower() and query not in task.id.lower():
                continue
            result.append(task)
        return result

    def _update_stats_label(self) -> None:
        all_tasks = self.queue.list_tasks_snapshot()
        total = len(all_tasks)
        pending = sum(1 for t in all_tasks if t.status == TaskStatus.PENDING)
        running = sum(
            1 for t in all_tasks if t.status in (TaskStatus.RUNNING, TaskStatus.DOWNLOADING)
        )
        done = sum(1 for t in all_tasks if t.status == TaskStatus.COMPLETED)
        failed = sum(1 for t in all_tasks if t.status == TaskStatus.FAILED)
        self.stats_label.setText(
            f"Tổng: {total} · Chờ: {pending} · Chạy: {running} · Xong: {done} · Lỗi: {failed}"
        )

    def _sync_select_all_checkbox(self) -> None:
        visible = self._filtered_tasks()
        all_checked = bool(visible) and all(t.id in self._checked_ids for t in visible)
        self.select_all_cb.blockSignals(True)
        self.select_all_cb.setChecked(all_checked)
        self.select_all_cb.blockSignals(False)

    def refresh_table(self) -> None:
        """Rebuild the table from TaskQueueManager."""
        self._update_stats_label()

        visible = self._filtered_tasks()
        self.table.setRowCount(0)

        for task in visible:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._populate_row(row, task)

        self._sync_select_all_checkbox()

    def _on_task_updated(self, task_id: str) -> None:
        for row in range(self.table.rowCount()):
            id_item = self.table.item(row, 1)
            if id_item and id_item.text() == task_id:
                task = self.queue.get_task(task_id)
                if task:
                    self._populate_row(row, task)
                break
        self._update_stats_label()

    def _populate_row(self, row: int, task: VideoTask) -> None:
        # Col 0: Centered Checkbox
        cb_container = QWidget()
        cb_layout = QHBoxLayout(cb_container)
        cb_layout.setContentsMargins(0, 0, 0, 0)
        cb_layout.setAlignment(Qt.AlignCenter)
        cb = QCheckBox()
        cb.setObjectName("TableCheckBox")
        cb.setChecked(task.id in self._checked_ids)
        cb.toggled.connect(lambda checked, tid=task.id: self._on_row_checked(tid, checked))
        cb_layout.addWidget(cb)
        self.table.setCellWidget(row, 0, cb_container)

        # Col 1: ID
        id_item = QTableWidgetItem(task.id)
        id_item.setFlags(id_item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, 1, id_item)

        # Col 2: Mode
        mode_item = QTableWidgetItem(task.mode.label_vi)
        mode_item.setFlags(mode_item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, 2, mode_item)

        # Col 3: Prompt
        prompt_text = task.prompt.replace("\n", " ").strip()
        short_prompt = prompt_text[:95] + ("..." if len(prompt_text) > 95 else "")
        prompt_item = QTableWidgetItem(short_prompt)
        prompt_item.setToolTip(task.prompt)
        prompt_item.setFlags(prompt_item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, 3, prompt_item)

        # Col 4: Model
        model_label = f"{task.model} ({task.aspect_ratio})"
        model_item = QTableWidgetItem(model_label)
        model_item.setToolTip(f"Model: {task.model}\nTỉ lệ: {task.aspect_ratio}\nĐộ phân giải: {task.resolution}")
        model_item.setFlags(model_item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, 4, model_item)

        # Col 5: Rounded pill status badge
        bg_hex, fg_hex = STATUS_COLORS.get(task.status, ("#1E293B", "#CBD5E1"))
        badge_container = QWidget()
        badge_layout = QHBoxLayout(badge_container)
        badge_layout.setContentsMargins(4, 4, 4, 4)
        badge_layout.setAlignment(Qt.AlignCenter)
        badge_lbl = QLabel(task.status.label_vi)
        badge_lbl.setAlignment(Qt.AlignCenter)
        badge_lbl.setStyleSheet(
            f"background-color: {bg_hex}; color: {fg_hex}; "
            "border-radius: 10px; padding: 3px 10px; "
            "font-size: 11px; font-weight: 700;"
        )
        badge_layout.addWidget(badge_lbl)
        self.table.setCellWidget(row, 5, badge_container)

        # Col 6: Progress / Error
        detail = task.error_message if task.status == TaskStatus.FAILED and task.error_message else task.progress_message
        prog_item = QTableWidgetItem(detail[:80])
        prog_item.setToolTip(detail or task.output_path)
        prog_item.setFlags(prog_item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, 6, prog_item)

        # Col 7: Actions
        act_widget = QWidget()
        act_layout = QHBoxLayout(act_widget)
        act_layout.setContentsMargins(4, 2, 4, 2)
        act_layout.setSpacing(4)

        has_file = bool(task.output_path and Path(task.output_path).is_file())
        play_btn = QPushButton("▶ Xem")
        play_btn.setProperty("tight", True)
        play_btn.setProperty("variant", "soft")
        play_btn.setFixedHeight(28)
        play_btn.setCursor(Qt.PointingHandCursor)
        play_btn.setEnabled(has_file)
        play_btn.clicked.connect(lambda _=False, p=task.output_path: self._open_video(p))

        folder_btn = QPushButton("📁")
        folder_btn.setProperty("tight", True)
        folder_btn.setFixedHeight(28)
        folder_btn.setCursor(Qt.PointingHandCursor)
        folder_btn.setToolTip("Mở thư mục chứa video")
        folder_btn.setEnabled(has_file)
        folder_btn.clicked.connect(lambda _=False, p=task.output_path: self._reveal_in_explorer(p))

        act_layout.addWidget(play_btn)
        act_layout.addWidget(folder_btn)
        self.table.setCellWidget(row, 7, act_widget)

    def _on_row_checked(self, task_id: str, checked: bool) -> None:
        if checked:
            self._checked_ids.add(task_id)
        else:
            self._checked_ids.discard(task_id)
        self._sync_select_all_checkbox()

    def _toggle_select_all(self, checked: bool) -> None:
        visible = self._filtered_tasks()
        if checked:
            for t in visible:
                self._checked_ids.add(t.id)
        else:
            for t in visible:
                self._checked_ids.discard(t.id)
        self.refresh_table()

    def _selected_task_ids(self) -> list[str]:
        if self._checked_ids:
            visible_ids = {t.id for t in self._filtered_tasks()}
            return [
                t.id
                for t in self.queue.list_tasks_snapshot()
                if t.id in self._checked_ids and t.id in visible_ids
            ]
        row = self.table.currentRow()
        if row >= 0:
            item = self.table.item(row, 1)
            if item:
                return [item.text()]
        return []

    def _open_video(self, path: str) -> None:
        if path:
            open_path_safely(self, path, title="Không thể mở video")

    def _reveal_in_explorer(self, path: str) -> None:
        if path:
            reveal_in_explorer_safely(self, path)

    def _retry_selected(self) -> None:
        ids = self._selected_task_ids()
        if not ids:
            QMessageBox.information(self, "Chưa chọn", "Hãy tích chọn hoặc click vào 1 dòng để chạy lại.")
            return
        self.queue.retry_tasks(ids)

    def _delete_selected(self) -> None:
        ids = self._selected_task_ids()
        if not ids:
            QMessageBox.information(self, "Chưa chọn", "Hãy tích chọn hoặc click vào 1 dòng để xóa.")
            return
        reply = QMessageBox.question(
            self, "Xác nhận", f"Xóa {len(ids)} tác vụ khỏi danh sách? (File video trên đĩa vẫn được giữ lại)"
        )
        if reply == QMessageBox.Yes:
            self.queue.delete_tasks(ids)
            for tid in ids:
                self._checked_ids.discard(tid)

    def _edit_selected_video(self) -> None:
        ids = self._selected_task_ids()
        if len(ids) != 1:
            QMessageBox.information(
                self,
                "Chọn 1 video",
                "Vui lòng chọn đúng 1 video đã hoàn thành bằng Gemini Interactions API để sửa hoặc nối tiếp.",
            )
            return

        task = self.queue.get_task(ids[0])
        if not task or task.status != TaskStatus.COMPLETED:
            QMessageBox.warning(self, "Chưa hợp lệ", "Chỉ có thể sửa/nối tiếp các video đã hoàn thành.")
            return
        if not task.interaction_id:
            QMessageBox.warning(
                self,
                "Không có Interaction ID",
                "Video này không có Interaction ID (ví dụ tạo qua Veo). "
                "Bạn có thể dùng nút '🖼 Trích frame cuối' để nối tiếp bằng Start/End Frame!",
            )
            return

        instruction, ok = QInputDialog.getMultiLineText(
            self,
            f"Sửa / Nối tiếp video [{task.id}]",
            "Nhập yêu cầu chỉnh sửa hoặc nối tiếp thêm diễn biến cho video này:",
            "Extend this video by 5 seconds, continuing the camera movement smoothly.",
        )
        if not ok or not instruction.strip():
            return

        edit_task = VideoTask(
            mode=VideoMode.VIDEO_EDIT,
            prompt=instruction.strip(),
            engine="interactions",
            model=task.model or "gemini-omni-1.2-flash",
            aspect_ratio=task.aspect_ratio,
            duration_seconds=task.duration_seconds,
            resolution=task.resolution,
            previous_interaction_id=task.interaction_id,
        )
        self.queue.add_tasks([edit_task], auto_start=True)

    def _extract_last_frame(self) -> None:
        if self._extract_thread is not None and self._extract_thread.isRunning():
            return
        ids = self._selected_task_ids()
        if len(ids) != 1:
            QMessageBox.information(self, "Chọn 1 video", "Vui lòng chọn đúng 1 video để trích frame cuối.")
            return
        task = self.queue.get_task(ids[0])
        if not task or not task.output_path or not Path(task.output_path).is_file():
            QMessageBox.warning(self, "Không có file", "Tác vụ đã chọn chưa có file video hoàn chỉnh.")
            return

        ff = FFmpegService(self.config)
        frames_dir = Path(self.config.output_dir) / "frames"
        out_img = frames_dir / f"last_frame_{task.id}_{int(time.time())}.jpg"
        self.extract_frame_btn.setEnabled(False)
        self.extract_frame_btn.setText("⏳ Đang trích...")

        def do_extract() -> tuple[bool, str]:
            return ff.extract_last_frame(task.output_path, str(out_img))

        self._extract_thread = AsyncCallThread(do_extract, parent=self)
        self._extract_thread.finished_ok.connect(
            lambda res: self._on_extract_done(res[0], res[1], str(out_img))
        )
        self._extract_thread.finished_err.connect(
            lambda err: self._on_extract_done(False, err, str(out_img))
        )
        self._extract_thread.start()

    def _on_extract_done(self, ok: bool, msg: str, out_img: str) -> None:
        self._extract_thread = None
        self.extract_frame_btn.setEnabled(True)
        self.extract_frame_btn.setText("🖼 Trích frame cuối")
        if not ok:
            QMessageBox.warning(self, "Lỗi trích frame", msg)
            return

        box = QMessageBox(self)
        box.setWindowTitle("Đã trích frame cuối")
        box.setText(f"Đã lưu frame cuối tại:\n{out_img}\n\nBạn muốn đưa ảnh này sang tab nào để làm cảnh tiếp theo?")
        btn_start_end = box.addButton("Đưa sang Khung đầu/cuối", QMessageBox.AcceptRole)
        btn_img2vid = box.addButton("Đưa sang Ảnh -> Video", QMessageBox.ActionRole)
        box.addButton("Chỉ lưu", QMessageBox.RejectRole)
        box.exec()

        clicked = box.clickedButton()
        if clicked == btn_start_end:
            self.send_frame_requested.emit(out_img, "start_end")
        elif clicked == btn_img2vid:
            self.send_frame_requested.emit(out_img, "image_to_video")

    def _merge_selected_videos(self) -> None:
        ids = self._selected_task_ids()
        video_paths: list[str] = []
        for tid in ids:
            t = self.queue.get_task(tid)
            if t and t.status == TaskStatus.COMPLETED and t.output_path and Path(t.output_path).is_file():
                video_paths.append(t.output_path)

        if len(video_paths) < 2:
            QMessageBox.warning(
                self,
                "Thiếu video",
                "Vui lòng tích chọn ít nhất 2 video đã hoàn thành để ghép.",
            )
            return

        ff = FFmpegService(self.config)
        if not ff.is_available():
            QMessageBox.warning(
                self,
                "Chưa có FFmpeg",
                "Không tìm thấy ffmpeg.exe. Vui lòng cài FFmpeg hoặc copy ffmpeg.exe vào thư mục bin\\ffmpeg.exe của ứng dụng.",
            )
            return

        default_out = str(Path(self.config.output_dir) / f"merged_{time.strftime('%Y%m%d_%H%M%S')}.mp4")
        save_path, _ = QFileDialog.getSaveFileName(
            self, "Lưu video sau khi ghép", default_out, "MP4 Video (*.mp4)"
        )
        if not save_path:
            return

        self.merge_btn.setEnabled(False)
        self.merge_btn.setText("⏳ Đang ghép...")
        self.append_log(f"Đang ghép {len(video_paths)} video bằng FFmpeg...")

        def do_merge() -> tuple[bool, str]:
            return ff.merge_videos(video_paths, save_path)

        self._ffmpeg_thread = AsyncCallThread(do_merge, parent=self)
        self._ffmpeg_thread.finished_ok.connect(
            lambda res: self._on_merge_done(res[0], res[1], save_path)
        )
        self._ffmpeg_thread.finished_err.connect(
            lambda err: self._on_merge_done(False, err, save_path)
        )
        self._ffmpeg_thread.start()

    def _on_merge_done(self, ok: bool, msg: str, save_path: str) -> None:
        self._ffmpeg_thread = None
        self.merge_btn.setEnabled(True)
        self.merge_btn.setText("🎬 Ghép video")
        self.append_log(msg)
        if ok:
            reply = QMessageBox.information(
                self,
                "Ghép thành công",
                f"{msg}\n\nBạn có muốn mở video vừa ghép không?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply == QMessageBox.Yes and Path(save_path).is_file():
                open_path_safely(self, save_path, title="Không thể mở video")
        else:
            QMessageBox.warning(self, "Ghép video thất bại", msg)
