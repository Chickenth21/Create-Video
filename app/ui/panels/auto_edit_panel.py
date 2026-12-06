"""Auto-Edit & Post-Production Studio panel: TTS, Animatic, Timeline JSON, FFmpeg & CapCut Export."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig, get_effective_api_key
from app.core.project_store import (
    get_project_audio_dir,
    get_project_dir,
    get_project_exports_dir,
    list_projects,
    load_project,
    load_timeline,
    save_project,
    save_timeline,
)
from app.core.timeline import (
    EditTimeline,
    KEN_BURNS_MODES,
    SubtitleCue,
    TRANSITION_MODES,
    TimelineClip,
    build_timeline_from_project,
    resolve_dimensions,
)
from app.models import CharacterProfile, DramaProject, load_characters
from app.providers.base import DEFAULT_VIETNAMESE_VOICES
from app.providers.tts_provider import TTSProvider, split_text_to_timed_segments
from app.services.ai_edit_planner import AIEditPlanner
from app.services.auto_edit_service import AutoEditService
from app.services.capcut_export_service import CapCutExportService, detect_capcut_drafts_dir
from app.ui.panels._desktop_utils import open_path_safely
from app.ui.widgets.async_worker import AsyncCallThread
from app.ui.widgets.flow_layout import FlowLayout


class _BatchTTSWorker(QThread):
    """Synthesizes Vietnamese TTS audio for one or all shots in a DramaProject."""

    progress_changed = Signal(int, int, str)  # current, total, message
    shot_tts_done = Signal(str, str, float, list)  # shot_id, audio_path, duration, segments
    shot_tts_error = Signal(str, str)  # shot_id, err
    finished_all = Signal(bool)  # cancelled

    def __init__(
        self,
        config: AppConfig,
        project_id: str,
        shots_payload: list[tuple[str, str, str, str]],  # (shot_id, dialogue, speaker, emotion)
        profiles: list[CharacterProfile],
        default_voice: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._project_id = project_id
        self._shots_payload = shots_payload
        self._profiles = profiles
        self._default_voice = default_voice
        self.cancel_event = threading.Event()

    def run(self) -> None:
        provider = TTSProvider(self._config)
        audio_dir = get_project_audio_dir(self._project_id)
        total = len(self._shots_payload)

        for idx, (shot_id, dialogue, speaker, emotion) in enumerate(self._shots_payload, start=1):
            if self.cancel_event.is_set():
                self.finished_all.emit(True)
                return

            self.progress_changed.emit(idx, total, f"Đang tạo giọng đọc cảnh {idx}/{total}...")
            voice_id = self._default_voice
            voice_rate = "+0%"
            if speaker.strip():
                for p in self._profiles:
                    if p.name.strip().lower() == speaker.strip().lower():
                        voice_id = (p.voice_id or "").strip() or self._default_voice
                        voice_rate = (p.voice_rate or "").strip() or "+0%"
                        break

            try:
                res = provider.synthesize(
                    text=dialogue,
                    output_dir=audio_dir,
                    stem=f"shot_{shot_id}",
                    voice_id=voice_id,
                    voice_rate=voice_rate,
                    emotion=emotion,
                    cancel_event=self.cancel_event,
                )
                self.shot_tts_done.emit(shot_id, res.audio_path, res.duration_seconds, res.segments)
            except Exception as exc:
                self.shot_tts_error.emit(shot_id, str(exc))

            if idx < total and self.cancel_event.wait(0.6):
                self.finished_all.emit(True)
                return

        self.finished_all.emit(self.cancel_event.is_set())


class _RenderWorker(QThread):
    """Background worker executing AutoEditService.render_timeline."""

    progress_changed = Signal(str, int)
    finished_result = Signal(bool, str, dict, str)  # ok, msg, artifacts, mode

    def __init__(
        self,
        config: AppConfig,
        timeline: EditTimeline,
        output_path: str,
        render_mode: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._timeline = timeline
        self._output_path = output_path
        self._render_mode = render_mode
        self.cancel_event = threading.Event()

    def run(self) -> None:
        svc = AutoEditService(self._config)
        ok, msg, artifacts = svc.render_timeline(
            timeline=self._timeline,
            output_path=self._output_path,
            on_progress=self.progress_changed.emit,
            cancel_event=self.cancel_event,
        )
        self.finished_result.emit(ok, msg, artifacts, self._render_mode)


class AutoEditPanel(QWidget):
    """Tab for TTS synthesis, Animatic draft preview, AI Edit Planner, FFmpeg Auto-Edit, and CapCut export."""

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._projects: list[DramaProject] = []
        self._project: Optional[DramaProject] = None
        self._timeline: EditTimeline = EditTimeline()
        self._loading_ui = False
        self._loading_inspector = False
        self._tts_worker: Optional[_BatchTTSWorker] = None
        self._render_worker: Optional[_RenderWorker] = None
        self._ai_worker: Optional[AsyncCallThread] = None
        self._capcut_worker: Optional[AsyncCallThread] = None
        self._last_output_video: str = ""
        self._inspector_save_timer = QTimer(self)
        self._inspector_save_timer.setSingleShot(True)
        self._inspector_save_timer.setInterval(350)
        self._inspector_save_timer.timeout.connect(self._commit_inspector_to_clip)
        self._bgm_save_timer = QTimer(self)
        self._bgm_save_timer.setSingleShot(True)
        self._bgm_save_timer.setInterval(300)
        self._bgm_save_timer.timeout.connect(self._on_mastering_changed)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # 1. Top Bar: Project, Mode, Resolution, FPS
        top_bar = QFrame()
        top_bar.setObjectName("ActionBar")
        top_flow = FlowLayout(top_bar, margin=8, h_spacing=8, v_spacing=6)

        top_flow.addWidget(QLabel("Tập phim:"))
        self.project_combo = QComboBox()
        self.project_combo.setMinimumWidth(190)
        self.project_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.project_combo.setMinimumContentsLength(14)
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)
        top_flow.addWidget(self.project_combo)

        self.reload_btn = QPushButton("🔄 Tải lại")
        self.reload_btn.setProperty("compact", True)
        self.reload_btn.setCursor(Qt.PointingHandCursor)
        self.reload_btn.clicked.connect(lambda: self.refresh_projects(self._project.id if self._project else None))
        top_flow.addWidget(self.reload_btn)

        top_flow.addWidget(QLabel("Chế độ:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("🎬 Bản hoàn chỉnh (Video + fallback Ảnh)", "final")
        self.mode_combo.addItem("🎞 Nháp Animatic (Chỉ dùng Keyframe)", "animatic")
        self.mode_combo.currentIndexChanged.connect(self._on_output_settings_changed)
        top_flow.addWidget(self.mode_combo)

        self.res_combo = QComboBox()
        self.res_combo.addItems(["720p", "1080p", "4k"])
        self.res_combo.currentIndexChanged.connect(self._on_output_settings_changed)
        top_flow.addWidget(self.res_combo)

        self.fps_combo = QComboBox()
        self.fps_combo.addItem("24 fps", 24)
        self.fps_combo.addItem("30 fps", 30)
        self.fps_combo.currentIndexChanged.connect(self._on_output_settings_changed)
        top_flow.addWidget(self.fps_combo)

        self.total_dur_pill = QLabel("Tổng: 0.0s")
        self.total_dur_pill.setObjectName("StatsPill")
        top_flow.addWidget(self.total_dur_pill)

        root.addWidget(top_bar)

        # 2. Sub-tabs: Timeline & TTS | Edit Plan JSON
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_timeline_tab(), "🎙 1. Giọng đọc TTS && Timeline")
        self.tabs.addTab(self._build_json_tab(), "📄 2. Edit Plan JSON")
        root.addWidget(self.tabs, 1)

        # 3. Bottom Progress + Log + Export Action Bar
        bottom_box = QFrame()
        bottom_box.setObjectName("ActionBar")
        b_layout = QVBoxLayout(bottom_box)
        b_layout.setContentsMargins(10, 8, 10, 8)
        b_layout.setSpacing(6)

        prog_row = QHBoxLayout()
        prog_row.setSpacing(10)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFixedHeight(18)
        self.status_lbl = QLabel("Sẵn sàng dựng phim tự động.")
        self.status_lbl.setObjectName("MutedLabel")
        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.status_lbl, 2)
        b_layout.addLayout(prog_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(82)
        b_layout.addWidget(self.log_view)

        export_wrap = QWidget()
        export_flow = FlowLayout(export_wrap, margin=0, h_spacing=8, v_spacing=6)

        self.render_animatic_btn = QPushButton("🎞 Dựng nháp Animatic (MP4)")
        self.render_animatic_btn.setProperty("variant", "soft")
        self.render_animatic_btn.setCursor(Qt.PointingHandCursor)
        self.render_animatic_btn.clicked.connect(lambda: self._start_render("animatic"))

        self.render_final_btn = QPushButton("🎬 Xuất Video hoàn chỉnh (MP4)")
        self.render_final_btn.setProperty("variant", "success")
        self.render_final_btn.setCursor(Qt.PointingHandCursor)
        self.render_final_btn.clicked.connect(lambda: self._start_render("final"))

        self.export_capcut_btn = QPushButton("✂️ Xuất sang CapCut Draft")
        self.export_capcut_btn.setProperty("variant", "primary")
        self.export_capcut_btn.setCursor(Qt.PointingHandCursor)
        self.export_capcut_btn.clicked.connect(self._export_capcut_draft)

        self.play_out_btn = QPushButton("▶ Xem Video")
        self.play_out_btn.setProperty("compact", True)
        self.play_out_btn.setEnabled(False)
        self.play_out_btn.setCursor(Qt.PointingHandCursor)
        self.play_out_btn.clicked.connect(self._open_last_video)

        self.open_out_dir_btn = QPushButton("📁 Mở thư mục")
        self.open_out_dir_btn.setProperty("compact", True)
        self.open_out_dir_btn.setCursor(Qt.PointingHandCursor)
        self.open_out_dir_btn.clicked.connect(self._open_exports_dir)

        export_flow.addWidget(self.render_animatic_btn)
        export_flow.addWidget(self.render_final_btn)
        export_flow.addWidget(self.export_capcut_btn)
        export_flow.addWidget(self.play_out_btn)
        export_flow.addWidget(self.open_out_dir_btn)
        b_layout.addWidget(export_wrap)

        root.addWidget(bottom_box)

        self.refresh_projects()

    def _build_timeline_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)

        # Toolbar
        tools_bar = QFrame()
        tools_bar.setObjectName("ActionBar")
        tools = FlowLayout(tools_bar, margin=8, h_spacing=6, v_spacing=6)

        tools.addWidget(QLabel("Giọng mặc định:"))
        self.voice_combo = QComboBox()
        for label, vid in DEFAULT_VIETNAMESE_VOICES:
            self.voice_combo.addItem(label, vid)
        v_idx = self.voice_combo.findData(self.config.default_voice_id)
        if v_idx >= 0:
            self.voice_combo.setCurrentIndex(v_idx)
        tools.addWidget(self.voice_combo)

        self.tts_all_btn = QPushButton("🎙 Tạo TTS tất cả cảnh")
        self.tts_all_btn.setProperty("compact", True)
        self.tts_all_btn.setProperty("variant", "primary")
        self.tts_all_btn.setCursor(Qt.PointingHandCursor)
        self.tts_all_btn.clicked.connect(self._generate_all_tts)

        self.sync_btn = QPushButton("🔄 Đồng bộ từ Kịch bản")
        self.sync_btn.setProperty("compact", True)
        self.sync_btn.setCursor(Qt.PointingHandCursor)
        self.sync_btn.clicked.connect(self._sync_from_project_clicked)

        self.ai_plan_btn = QPushButton("✨ AI Biên tập tối ưu nhịp")
        self.ai_plan_btn.setProperty("compact", True)
        self.ai_plan_btn.setProperty("variant", "soft")
        self.ai_plan_btn.setCursor(Qt.PointingHandCursor)
        self.ai_plan_btn.clicked.connect(self._run_ai_edit_planner)

        self.stop_btn = QPushButton("⏹ Dừng")
        self.stop_btn.setProperty("compact", True)
        self.stop_btn.setProperty("variant", "danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_workers)

        tools.addWidget(self.tts_all_btn)
        tools.addWidget(self.sync_btn)
        tools.addWidget(self.ai_plan_btn)
        tools.addWidget(self.stop_btn)
        layout.addWidget(tools_bar)

        # Splitter: Left clip table | Right clip inspector + Mastering options
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(8)
        splitter.setChildrenCollapsible(False)

        self.clip_table = QTableWidget(0, 9)
        self.clip_table.setMinimumWidth(420)
        self.clip_table.setHorizontalHeaderLabels(
            ["#", "Nguồn", "Giây", "TTS", "Chuyển cảnh", "Ken Burns", "Lời thoại", "HUD", "Nghe"]
        )
        hdr = self.clip_table.horizontalHeader()
        hdr.setMinimumSectionSize(32)
        hdr.setSectionResizeMode(0, QHeaderView.Fixed)
        self.clip_table.setColumnWidth(0, 32)
        hdr.setSectionResizeMode(1, QHeaderView.Fixed)
        self.clip_table.setColumnWidth(1, 70)
        hdr.setSectionResizeMode(2, QHeaderView.Fixed)
        self.clip_table.setColumnWidth(2, 52)
        hdr.setSectionResizeMode(3, QHeaderView.Fixed)
        self.clip_table.setColumnWidth(3, 56)
        hdr.setSectionResizeMode(4, QHeaderView.Fixed)
        self.clip_table.setColumnWidth(4, 84)
        hdr.setSectionResizeMode(5, QHeaderView.Fixed)
        self.clip_table.setColumnWidth(5, 84)
        hdr.setSectionResizeMode(6, QHeaderView.Stretch)
        hdr.setSectionResizeMode(7, QHeaderView.Interactive)
        self.clip_table.setColumnWidth(7, 90)
        hdr.setSectionResizeMode(8, QHeaderView.Fixed)
        self.clip_table.setColumnWidth(8, 56)
        self.clip_table.verticalHeader().setVisible(False)
        self.clip_table.verticalHeader().setDefaultSectionSize(38)
        self.clip_table.setAlternatingRowColors(True)
        self.clip_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.clip_table.setSelectionMode(QTableWidget.SingleSelection)
        self.clip_table.setShowGrid(False)
        self.clip_table.currentCellChanged.connect(self._on_clip_row_changed)
        splitter.addWidget(self.clip_table)

        # Right inspector inside QScrollArea
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setMinimumWidth(280)

        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 4, 0)
        right_layout.setSpacing(8)

        # Clip Inspector Group
        clip_box = QGroupBox("Chi tiết Cảnh trên Timeline")
        ci = QVBoxLayout(clip_box)
        ci.setSpacing(7)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Thời lượng (s):"))
        self.clip_dur_spin = QDoubleSpinBox()
        self.clip_dur_spin.setRange(1.0, 60.0)
        self.clip_dur_spin.setSingleStep(0.25)
        self.clip_dur_spin.setDecimals(2)
        r1.addWidget(self.clip_dur_spin)

        r1.addWidget(QLabel("Ken Burns:"))
        self.clip_kb_combo = QComboBox()
        self.clip_kb_combo.addItems(list(KEN_BURNS_MODES))
        r1.addWidget(self.clip_kb_combo, 1)
        ci.addLayout(r1)

        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Chuyển cảnh:"))
        self.clip_trans_combo = QComboBox()
        self.clip_trans_combo.addItems(list(TRANSITION_MODES))
        r2.addWidget(self.clip_trans_combo, 1)

        r2.addWidget(QLabel("Độ dài (s):"))
        self.clip_trans_dur_spin = QDoubleSpinBox()
        self.clip_trans_dur_spin.setRange(0.0, 2.0)
        self.clip_trans_dur_spin.setSingleStep(0.05)
        self.clip_trans_dur_spin.setDecimals(2)
        r2.addWidget(self.clip_trans_dur_spin)
        ci.addLayout(r2)

        ci.addWidget(QLabel("Lời thoại (hiển thị phụ đề & đọc TTS):"))
        self.clip_dialogue_edit = QPlainTextEdit()
        self.clip_dialogue_edit.setFixedHeight(56)
        ci.addWidget(self.clip_dialogue_edit)

        ci.addWidget(QLabel("Chữ HUD Hệ thống (tùy chọn):"))
        self.clip_hud_edit = QLineEdit()
        ci.addWidget(self.clip_hud_edit)

        self.regen_one_tts_btn = QPushButton("🎙 Tạo lại TTS riêng cảnh này")
        self.regen_one_tts_btn.setProperty("compact", True)
        self.regen_one_tts_btn.setProperty("variant", "soft")
        self.regen_one_tts_btn.setCursor(Qt.PointingHandCursor)
        self.regen_one_tts_btn.clicked.connect(self._regenerate_selected_tts)
        ci.addWidget(self.regen_one_tts_btn)

        self.clip_dur_spin.valueChanged.connect(self._save_inspector_to_clip)
        self.clip_kb_combo.currentIndexChanged.connect(self._save_inspector_to_clip)
        self.clip_trans_combo.currentIndexChanged.connect(self._save_inspector_to_clip)
        self.clip_trans_dur_spin.valueChanged.connect(self._save_inspector_to_clip)
        self.clip_dialogue_edit.textChanged.connect(self._schedule_inspector_save)
        self.clip_hud_edit.textChanged.connect(self._schedule_inspector_save)

        right_layout.addWidget(clip_box)

        # Mastering Options Group
        master_box = QGroupBox("Âm thanh, Phụ đề && Hiệu ứng")
        ml = QVBoxLayout(master_box)
        ml.setSpacing(7)

        bgm_row = QHBoxLayout()
        self.bgm_edit = QLineEdit()
        self.bgm_edit.setPlaceholderText("Chọn file nhạc nền (.mp3 / .wav) — tùy chọn")
        self.bgm_edit.setReadOnly(True)
        self.pick_bgm_btn = QPushButton("🎵 Chọn nhạc")
        self.pick_bgm_btn.setProperty("compact", True)
        self.pick_bgm_btn.setCursor(Qt.PointingHandCursor)
        self.pick_bgm_btn.clicked.connect(self._pick_bgm)
        self.clear_bgm_btn = QPushButton("✕")
        self.clear_bgm_btn.setProperty("compact", True)
        self.clear_bgm_btn.setFixedWidth(30)
        self.clear_bgm_btn.clicked.connect(self._clear_bgm)
        bgm_row.addWidget(self.bgm_edit, 1)
        bgm_row.addWidget(self.pick_bgm_btn)
        bgm_row.addWidget(self.clear_bgm_btn)
        ml.addLayout(bgm_row)

        vol_row = QHBoxLayout()
        vol_row.addWidget(QLabel("Âm lượng nhạc nền:"))
        self.bgm_vol_slider = QSlider(Qt.Horizontal)
        self.bgm_vol_slider.setRange(0, 60)
        self.bgm_vol_slider.setValue(18)
        self.bgm_vol_lbl = QLabel("18%")
        self.bgm_vol_lbl.setFixedWidth(36)
        self.bgm_vol_slider.valueChanged.connect(self._on_bgm_slider_moved)
        self.bgm_vol_slider.sliderReleased.connect(self._flush_bgm_slider)
        vol_row.addWidget(self.bgm_vol_slider, 1)
        vol_row.addWidget(self.bgm_vol_lbl)
        ml.addLayout(vol_row)

        self.ducking_cb = QCheckBox("Auto-Ducking (tự hạ nhạc nền khi có lời thoại)")
        self.ducking_cb.setChecked(True)
        self.audio_pacing_cb = QCheckBox("Khớp thời lượng cảnh theo độ dài TTS")
        self.audio_pacing_cb.setChecked(True)
        self.burn_sub_cb = QCheckBox("Gắn phụ đề Tiếng Việt (.ass) lên video")
        self.burn_sub_cb.setChecked(True)
        self.burn_hud_cb = QCheckBox("Chèn khung chữ HUD Hệ thống nổi bật")
        self.burn_hud_cb.setChecked(True)

        for cb in (self.ducking_cb, self.audio_pacing_cb, self.burn_sub_cb, self.burn_hud_cb):
            cb.toggled.connect(self._on_mastering_changed)
            ml.addWidget(cb)

        right_layout.addWidget(master_box)
        right_layout.addStretch()

        scroll.setWidget(right_container)
        splitter.addWidget(scroll)
        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([560, 360])
        layout.addWidget(splitter, 1)
        return widget

    def _build_json_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Edit Plan JSON (timeline.json) — có thể sửa trực tiếp rồi bấm Áp dụng:"))
        bar.addStretch()

        self.reload_json_btn = QPushButton("🔄 Tải lại từ Timeline")
        self.reload_json_btn.setProperty("compact", True)
        self.reload_json_btn.clicked.connect(self._sync_json_editor_from_timeline)

        self.apply_json_btn = QPushButton("💾 Áp dụng && Lưu JSON")
        self.apply_json_btn.setProperty("compact", True)
        self.apply_json_btn.setProperty("variant", "primary")
        self.apply_json_btn.clicked.connect(self._apply_json_editor)

        self.open_proj_dir_btn = QPushButton("📂 Mở thư mục dự án")
        self.open_proj_dir_btn.setProperty("compact", True)
        self.open_proj_dir_btn.clicked.connect(self._open_project_folder)

        bar.addWidget(self.reload_json_btn)
        bar.addWidget(self.apply_json_btn)
        bar.addWidget(self.open_proj_dir_btn)
        layout.addLayout(bar)

        self.json_edit = QPlainTextEdit()
        self.json_edit.setObjectName("LogView")
        layout.addWidget(self.json_edit, 1)
        return widget

    def _append_log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {msg}")

    def update_config(self, config: AppConfig) -> None:
        self.config = config
        v_idx = self.voice_combo.findData(config.default_voice_id)
        if v_idx >= 0:
            self.voice_combo.setCurrentIndex(v_idx)

    def stop_workers(self) -> None:
        self._inspector_save_timer.stop()
        self._bgm_save_timer.stop()
        if self._tts_worker is not None and self._tts_worker.isRunning():
            self._tts_worker.cancel_event.set()
            self._tts_worker.wait(2000)
        if self._render_worker is not None and self._render_worker.isRunning():
            self._render_worker.cancel_event.set()
            self._render_worker.wait(2000)
        for attr in ("_ai_worker", "_capcut_worker"):
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        worker.request_cancel()
                        worker.wait(1500)
                except RuntimeError:
                    pass
                setattr(self, attr, None)
        self.stop_btn.setEnabled(False)

    def _is_busy(self) -> bool:
        if self._tts_worker is not None and self._tts_worker.isRunning():
            return True
        if self._render_worker is not None and self._render_worker.isRunning():
            return True
        for attr in ("_ai_worker", "_capcut_worker"):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    if w.isRunning():
                        return True
                except RuntimeError:
                    pass
        return False

    def on_external_project_updated(self, project_id: str) -> None:
        """Refresh project list without disrupting active edits unless matching current episode."""
        if self._is_busy():
            return
        cur_id = self._project.id if self._project else None
        self._projects = list_projects()

        self._loading_ui = True
        self.project_combo.clear()
        for p in self._projects:
            self.project_combo.addItem(f"{p.title} ({len(p.shots)} cảnh)", p.id)
        if cur_id:
            idx = self.project_combo.findData(cur_id)
            if idx >= 0:
                self.project_combo.setCurrentIndex(idx)
        self._loading_ui = False

        if cur_id and cur_id == project_id:
            self._flush_inspector_edits()
            self._load_project_by_id(cur_id)
        elif not cur_id and self._projects:
            first_id = str(self.project_combo.currentData() or self._projects[0].id)
            self._load_project_by_id(first_id)

    def refresh_projects(self, select_project_id: Optional[str] = None) -> None:
        """Reload project list from disk and select target project."""
        target_id = select_project_id or (self._project.id if self._project else None)
        self._projects = list_projects()

        self._loading_ui = True
        self.project_combo.clear()
        for p in self._projects:
            self.project_combo.addItem(f"{p.title} ({len(p.shots)} cảnh)", p.id)

        if target_id:
            idx = self.project_combo.findData(target_id)
            if idx >= 0:
                self.project_combo.setCurrentIndex(idx)
        self._loading_ui = False

        if self._projects:
            cur_id = str(self.project_combo.currentData() or self._projects[0].id)
            self._load_project_by_id(cur_id)
        else:
            self._project = None
            self._timeline = EditTimeline()
            self._refresh_clip_table()
            self._sync_json_editor_from_timeline()

    def _on_project_changed(self, idx: int) -> None:
        if self._loading_ui or idx < 0:
            return
        pid = str(self.project_combo.itemData(idx) or "")
        if pid:
            self._load_project_by_id(pid)

    def _load_project_by_id(self, project_id: str) -> None:
        proj = load_project(project_id)
        if proj is None:
            return
        self._project = proj
        existing_tl = load_timeline(proj.id)
        if existing_tl is not None and existing_tl.clips:
            self._timeline = self._merge_project_media_into_timeline(proj, existing_tl)
        else:
            self._timeline = build_timeline_from_project(
                proj,
                mode=str(self.mode_combo.currentData() or "final"),
                resolution=self.res_combo.currentText() or proj.resolution,
                fps=int(self.fps_combo.currentData() or 24),
            )
            save_timeline(proj.id, self._timeline)

        self._apply_timeline_controls_to_ui()
        self._refresh_clip_table()
        self._sync_json_editor_from_timeline()
        last_vid = proj.last_export_path or proj.last_animatic_path
        self._last_output_video = last_vid if (last_vid and Path(last_vid).is_file()) else ""
        self.play_out_btn.setEnabled(bool(self._last_output_video))

    @staticmethod
    def _res_label_for_dims(width: int, height: int) -> str:
        max_dim = max(int(width or 0), int(height or 0))
        if max_dim >= 3840:
            return "4k"
        if max_dim >= 1920:
            return "1080p"
        return "720p"

    def _merge_project_media_into_timeline(
        self, proj: DramaProject, tl: EditTimeline
    ) -> EditTimeline:
        """Keep edited timeline timing/transitions while refreshing updated video/keyframe/TTS paths."""
        shot_map = {s.id: s for s in proj.shots}
        clip_map = {c.shot_id: c for c in tl.clips}
        fresh = build_timeline_from_project(
            proj,
            mode=tl.mode,
            resolution=self._res_label_for_dims(tl.width, tl.height),
            fps=tl.fps,
            audio_driven_pacing=tl.audio_driven_pacing,
            pad_seconds=tl.pad_seconds,
            enable_ducking=tl.enable_ducking,
            burn_subtitles=tl.burn_subtitles,
            burn_hud=tl.burn_hud,
        )
        merged_clips: list[TimelineClip] = []
        for fc in fresh.clips:
            old = clip_map.get(fc.shot_id)
            shot = shot_map.get(fc.shot_id)
            if old and shot:
                fc.transition = old.transition
                fc.transition_duration = old.transition_duration
                if fc.source_type == "keyframe" and old.ken_burns in (
                    "none",
                    "zoom_in",
                    "zoom_out",
                    "pan_left",
                    "pan_right",
                ):
                    fc.ken_burns = old.ken_burns
                fc.trim_start = old.trim_start
                fc.trim_end = old.trim_end
                fc.speed = old.speed
                if not tl.audio_driven_pacing:
                    fc.duration = old.duration
                elif fc.audio_duration <= 0:
                    fc.duration = old.duration
            merged_clips.append(fc)
        fresh.clips = merged_clips
        fresh.bgm_path = tl.bgm_path or proj.bgm_path
        fresh.bgm_volume = tl.bgm_volume if tl.bgm_path else proj.bgm_volume
        return fresh

    def _apply_timeline_controls_to_ui(self) -> None:
        self._loading_ui = True
        m_idx = self.mode_combo.findData(self._timeline.mode)
        if m_idx >= 0:
            self.mode_combo.setCurrentIndex(m_idx)
        res_str = self._res_label_for_dims(self._timeline.width, self._timeline.height)
        self.res_combo.setCurrentText(res_str)
        f_idx = self.fps_combo.findData(self._timeline.fps)
        if f_idx >= 0:
            self.fps_combo.setCurrentIndex(f_idx)
        self.bgm_edit.setText(self._timeline.bgm_path)
        vol_pct = int(round(self._timeline.bgm_volume * 100))
        self.bgm_vol_slider.setValue(max(0, min(60, vol_pct)))
        self.bgm_vol_lbl.setText(f"{self.bgm_vol_slider.value()}%")
        self.ducking_cb.setChecked(self._timeline.enable_ducking)
        self.audio_pacing_cb.setChecked(self._timeline.audio_driven_pacing)
        self.burn_sub_cb.setChecked(self._timeline.burn_subtitles)
        self.burn_hud_cb.setChecked(self._timeline.burn_hud)
        self._loading_ui = False
        self._update_total_duration_pill()

    def _update_total_duration_pill(self) -> None:
        playable = len(self._timeline.playable_clips())
        total = len(self._timeline.clips)
        dur = self._timeline.total_duration()
        self.total_dur_pill.setText(f"Tổng: {dur:.1f}s · Sẵn sàng: {playable}/{total} cảnh")

    def _sync_from_project_clicked(self) -> None:
        if not self._project:
            return
        fresh_proj = load_project(self._project.id) or self._project
        self._project = fresh_proj
        self._timeline = build_timeline_from_project(
            fresh_proj,
            mode=str(self.mode_combo.currentData() or "final"),
            resolution=self.res_combo.currentText(),
            fps=int(self.fps_combo.currentData() or 24),
            audio_driven_pacing=self.audio_pacing_cb.isChecked(),
            enable_ducking=self.ducking_cb.isChecked(),
            burn_subtitles=self.burn_sub_cb.isChecked(),
            burn_hud=self.burn_hud_cb.isChecked(),
        )
        self._save_timeline_and_refresh()
        self._append_log("Đã đồng bộ lại Timeline từ Kịch bản & Phân cảnh.")

    def _on_output_settings_changed(self) -> None:
        if self._loading_ui or not self._project:
            return
        mode = str(self.mode_combo.currentData() or "final")
        res = self.res_combo.currentText() or "720p"
        fps = int(self.fps_combo.currentData() or 24)
        self._timeline.mode = mode
        w, h = resolve_dimensions(self._project.aspect_ratio, res)
        self._timeline.width = w
        self._timeline.height = h
        self._timeline.fps = fps
        self._timeline = self._merge_project_media_into_timeline(self._project, self._timeline)
        self._save_timeline_and_refresh()

    def _on_bgm_slider_moved(self) -> None:
        if self._loading_ui:
            return
        self.bgm_vol_lbl.setText(f"{self.bgm_vol_slider.value()}%")
        self._bgm_save_timer.start()

    def _flush_bgm_slider(self) -> None:
        if self._bgm_save_timer.isActive():
            self._bgm_save_timer.stop()
        self._on_mastering_changed()

    def _on_mastering_changed(self) -> None:
        if self._loading_ui:
            return
        self.bgm_vol_lbl.setText(f"{self.bgm_vol_slider.value()}%")
        self._timeline.bgm_volume = round(self.bgm_vol_slider.value() / 100.0, 2)
        self._timeline.enable_ducking = self.ducking_cb.isChecked()
        self._timeline.audio_driven_pacing = self.audio_pacing_cb.isChecked()
        self._timeline.burn_subtitles = self.burn_sub_cb.isChecked()
        self._timeline.burn_hud = self.burn_hud_cb.isChecked()

        if self._project:
            self._project.bgm_path = self._timeline.bgm_path
            self._project.bgm_volume = self._timeline.bgm_volume
            save_project(self._project)

        if self._timeline.audio_driven_pacing:
            for c in self._timeline.clips:
                if c.audio_path and Path(c.audio_path).is_file() and c.audio_duration > 0:
                    c.duration = round(max(2.0, c.audio_duration + self._timeline.pad_seconds), 2)

        self._save_timeline_and_refresh()

    def _save_timeline_and_refresh(self) -> None:
        if self._project:
            tl_path = save_timeline(self._project.id, self._timeline)
            self._project.last_timeline_path = str(tl_path)
        self._refresh_clip_table()
        self._sync_json_editor_from_timeline()
        self._update_total_duration_pill()

    def _refresh_clip_table(self) -> None:
        prev_row = self.clip_table.currentRow()
        self.clip_table.blockSignals(True)
        self.clip_table.setRowCount(0)
        for clip in self._timeline.clips:
            row = self.clip_table.rowCount()
            self.clip_table.insertRow(row)
            self._populate_clip_row(row, clip)
        self.clip_table.blockSignals(False)

        if self._timeline.clips:
            target = prev_row if 0 <= prev_row < len(self._timeline.clips) else 0
            self.clip_table.selectRow(target)
            self._load_clip_into_inspector(self._timeline.clips[target])
        else:
            self._clear_clip_inspector()
        self._update_total_duration_pill()

    def _populate_clip_row(self, row: int, clip: TimelineClip) -> None:
        def ro(text: str, align_center: bool = False) -> QTableWidgetItem:
            item = QTableWidgetItem(text)
            if align_center:
                item.setTextAlignment(Qt.AlignCenter)
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            return item

        has_media = bool(clip.media_path and Path(clip.media_path).is_file())
        src_lbl = "Video" if clip.source_type == "video" else ("Ảnh KF" if has_media else "Thiếu")
        has_tts = bool(clip.audio_path and Path(clip.audio_path).is_file())
        tts_lbl = f"{clip.audio_duration:.1f}s" if has_tts and clip.audio_duration > 0 else ("Có" if has_tts else "—")

        self.clip_table.setItem(row, 0, ro(str(clip.index), True))
        self.clip_table.setItem(row, 1, ro(src_lbl, True))
        self.clip_table.setItem(row, 2, ro(f"{clip.duration:.2f}s", True))
        self.clip_table.setItem(row, 3, ro(tts_lbl, True))
        self.clip_table.setItem(row, 4, ro(clip.transition, True))
        self.clip_table.setItem(row, 5, ro(clip.ken_burns, True))
        self.clip_table.setItem(row, 6, ro(clip.dialogue.replace("\n", " ")))
        self.clip_table.setItem(row, 7, ro(clip.hud_text))

        play_btn = QPushButton("🔊")
        play_btn.setProperty("tight", True)
        play_btn.setFixedHeight(26)
        play_btn.setEnabled(has_tts)
        play_btn.setToolTip("Nghe thử file giọng đọc TTS")
        play_btn.clicked.connect(lambda _=False, p=clip.audio_path: self._play_audio_file(p))
        self.clip_table.setCellWidget(row, 8, play_btn)

    def _play_audio_file(self, path: str) -> None:
        if path:
            open_path_safely(self, path, title="Không thể phát âm thanh")

    def _current_clip(self) -> Optional[TimelineClip]:
        row = self.clip_table.currentRow()
        if 0 <= row < len(self._timeline.clips):
            return self._timeline.clips[row]
        return None

    def _on_clip_row_changed(self, row: int, _c: int, _pr: int, _pc: int) -> None:
        self._flush_inspector_edits()
        if 0 <= row < len(self._timeline.clips):
            self._load_clip_into_inspector(self._timeline.clips[row])
        else:
            self._clear_clip_inspector()

    def _clear_clip_inspector(self) -> None:
        self._loading_inspector = True
        self.clip_dur_spin.setValue(4.0)
        self.clip_kb_combo.setCurrentIndex(0)
        self.clip_trans_combo.setCurrentIndex(0)
        self.clip_trans_dur_spin.setValue(0.0)
        self.clip_dialogue_edit.clear()
        self.clip_hud_edit.clear()
        self._loading_inspector = False

    def _load_clip_into_inspector(self, clip: TimelineClip) -> None:
        self._loading_inspector = True
        self.clip_dur_spin.setValue(clip.duration)
        k_idx = self.clip_kb_combo.findText(clip.ken_burns)
        self.clip_kb_combo.setCurrentIndex(k_idx if k_idx >= 0 else 0)
        t_idx = self.clip_trans_combo.findText(clip.transition)
        self.clip_trans_combo.setCurrentIndex(t_idx if t_idx >= 0 else 0)
        self.clip_trans_dur_spin.setValue(clip.transition_duration)
        self.clip_dialogue_edit.setPlainText(clip.dialogue)
        self.clip_hud_edit.setText(clip.hud_text)
        self._loading_inspector = False

    def _schedule_inspector_save(self) -> None:
        if self._loading_inspector:
            return
        self._inspector_save_timer.start()

    def _flush_inspector_edits(self) -> None:
        if self._inspector_save_timer.isActive():
            self._inspector_save_timer.stop()
            self._commit_inspector_to_clip()

    def _save_inspector_to_clip(self) -> None:
        if self._loading_inspector:
            return
        self._commit_inspector_to_clip()

    def _commit_inspector_to_clip(self) -> None:
        if self._loading_inspector:
            return
        clip = self._current_clip()
        if clip is None:
            return
        clip.duration = round(self.clip_dur_spin.value(), 2)
        clip.ken_burns = self.clip_kb_combo.currentText()
        clip.transition = self.clip_trans_combo.currentText()
        clip.transition_duration = round(self.clip_trans_dur_spin.value(), 2) if clip.transition != "cut" else 0.0
        new_dlg = self.clip_dialogue_edit.toPlainText().strip()
        if new_dlg != clip.dialogue:
            clip.dialogue = new_dlg
            cue_dur = clip.audio_duration if clip.audio_duration > 0 else max(1.0, clip.duration - 0.2)
            clip.subtitle_cues = [
                SubtitleCue(start=float(s["start"]), end=float(s["end"]), text=str(s["text"]), speaker=clip.speaker)
                for s in split_text_to_timed_segments(new_dlg, cue_dur)
            ]
        clip.hud_text = self.clip_hud_edit.text().strip()

        row = self.clip_table.currentRow()
        if row >= 0:
            self._populate_clip_row(row, clip)
        if self._project:
            save_timeline(self._project.id, self._timeline)
        self._sync_json_editor_from_timeline()
        self._update_total_duration_pill()

    def _pick_bgm(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn nhạc nền", "", "Audio (*.mp3 *.wav *.m4a *.aac *.ogg);;Tất cả (*.*)"
        )
        if not path:
            return
        self.bgm_edit.setText(path)
        self._timeline.bgm_path = path
        self._on_mastering_changed()

    def _clear_bgm(self) -> None:
        self.bgm_edit.clear()
        self._timeline.bgm_path = ""
        self._on_mastering_changed()

    def set_bgm_path(self, path: str) -> None:
        """Set background music file externally (e.g., from MusicRemixPanel)."""
        if not path or not Path(path).is_file():
            return
        self.bgm_edit.setText(path)
        self._timeline.bgm_path = path
        self._on_mastering_changed()
        self._append_log(f"Đã nhận nhạc nền từ tab Đổi thể loại Nhạc: {Path(path).name}")

    def _sync_json_editor_from_timeline(self) -> None:
        self.json_edit.setPlainText(self._timeline.to_json())

    def _apply_json_editor(self) -> None:
        try:
            parsed = EditTimeline.from_json(self.json_edit.toPlainText())
        except Exception as exc:
            QMessageBox.warning(self, "JSON không hợp lệ", f"Không thể đọc Edit Plan JSON:\n{exc}")
            return
        self._timeline = parsed
        self._apply_timeline_controls_to_ui()
        self._save_timeline_and_refresh()
        self._append_log("Đã áp dụng và lưu Edit Plan JSON.")
        QMessageBox.information(self, "Đã áp dụng", "Đã cập nhật Timeline từ Edit Plan JSON.")

    def _set_busy(self, busy: bool) -> None:
        for ctrl in (
            self.project_combo,
            self.reload_btn,
            self.mode_combo,
            self.res_combo,
            self.fps_combo,
            self.tts_all_btn,
            self.regen_one_tts_btn,
            self.sync_btn,
            self.ai_plan_btn,
            self.render_animatic_btn,
            self.render_final_btn,
            self.export_capcut_btn,
        ):
            ctrl.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)

    def _generate_all_tts(self) -> None:
        if not self._project or not self._project.shots:
            QMessageBox.information(self, "Chưa có cảnh", "Hãy chọn tập phim có phân cảnh trước.")
            return
        payload = [
            (s.id, s.dialogue.strip(), s.speaker, s.emotion)
            for s in self._project.shots
            if s.dialogue.strip()
        ]
        if not payload:
            QMessageBox.information(self, "Không có lời thoại", "Các cảnh hiện tại đều chưa có lời thoại.")
            return
        self._launch_tts_worker(payload)

    def _regenerate_selected_tts(self) -> None:
        clip = self._current_clip()
        if not self._project or clip is None:
            return
        if not clip.dialogue.strip():
            QMessageBox.information(self, "Trống", "Cảnh này chưa có lời thoại để đọc TTS.")
            return
        self._launch_tts_worker([(clip.shot_id, clip.dialogue.strip(), clip.speaker, clip.emotion)])

    def _launch_tts_worker(self, payload: list[tuple[str, str, str, str]]) -> None:
        if self._tts_worker is not None and self._tts_worker.isRunning():
            return
        assert self._project is not None
        default_voice = str(self.voice_combo.currentData() or self.config.default_voice_id or "vi-VN-NamMinhNeural")
        self._set_busy(True)
        self.progress_bar.setValue(0)
        self.status_lbl.setText(f"Đang tạo giọng đọc TTS cho {len(payload)} cảnh...")
        self._append_log(f"Bắt đầu tạo TTS ({len(payload)} cảnh, mặc định: {default_voice})...")

        self._tts_worker = _BatchTTSWorker(
            config=self.config,
            project_id=self._project.id,
            shots_payload=payload,
            profiles=load_characters(),
            default_voice=default_voice,
            parent=self,
        )
        self._tts_worker.progress_changed.connect(
            lambda cur, tot, msg: (
                self.progress_bar.setValue(int(cur * 100 / max(1, tot))),
                self.status_lbl.setText(msg),
            )
        )
        self._tts_worker.shot_tts_done.connect(self._on_shot_tts_done)
        self._tts_worker.shot_tts_error.connect(
            lambda sid, err: self._append_log(f"[Lỗi TTS {sid}] {err}")
        )
        self._tts_worker.finished_all.connect(self._on_tts_finished)
        self._tts_worker.start()

    def _on_shot_tts_done(self, shot_id: str, audio_path: str, duration: float, segments: list) -> None:
        if not self._project:
            return
        for s in self._project.shots:
            if s.id == shot_id:
                s.audio_path = audio_path
                s.audio_duration = duration
                s.subtitle_segments = segments
                break
        for c in self._timeline.clips:
            if c.shot_id == shot_id:
                c.audio_path = audio_path
                c.audio_duration = duration
                if self._timeline.audio_driven_pacing and duration > 0:
                    c.duration = round(max(2.0, duration + self._timeline.pad_seconds), 2)
                c.subtitle_cues = [
                    SubtitleCue(start=float(seg["start"]), end=float(seg["end"]), text=str(seg["text"]), speaker=c.speaker)
                    for seg in segments
                    if str(seg.get("text") or "").strip()
                ]
                break
        self._append_log(f"[TTS {shot_id}] Xong ({duration:.2f}s) -> {Path(audio_path).name}")

    def _on_tts_finished(self, cancelled: bool) -> None:
        self._set_busy(False)
        if self._project:
            save_project(self._project)
        self._save_timeline_and_refresh()
        self.status_lbl.setText("Đã hủy tạo TTS." if cancelled else "Hoàn tất tạo giọng đọc TTS!")
        self.progress_bar.setValue(0 if cancelled else 100)

    def _run_ai_edit_planner(self) -> None:
        if self._is_busy():
            return
        if not self._timeline.clips:
            return
        if not get_effective_api_key(self.config):
            QMessageBox.warning(self, "Chưa có API Key", "Vui lòng nhập Gemini API Key trong tab ⚙ Cài đặt.")
            return

        self._flush_inspector_edits()
        self._set_busy(True)
        self.status_lbl.setText("AI Biên tập đang tối ưu nhịp cắt & chuyển cảnh...")
        self._append_log("Đang gửi Edit Plan JSON sang Gemini AI Biên tập...")

        tl_copy = EditTimeline.from_dict(self._timeline.to_dict())
        planner = AIEditPlanner(self.config)
        self._ai_worker = AsyncCallThread(planner.optimize_timeline, tl_copy, parent=self)
        self._ai_worker.finished_ok.connect(self._on_ai_plan_ok)
        self._ai_worker.finished_err.connect(self._on_ai_plan_err)
        self._ai_worker.start()

    def _on_ai_plan_ok(self, optimized: EditTimeline) -> None:
        self._ai_worker = None
        self._set_busy(False)
        self._timeline = optimized
        self._save_timeline_and_refresh()
        self.status_lbl.setText("AI Biên tập đã tối ưu nhịp & chuyển cảnh.")
        self._append_log("AI Biên tập đã cập nhật Edit Plan JSON.")
        QMessageBox.information(
            self,
            "Hoàn tất AI Biên tập",
            "Gemini đã tối ưu thời lượng, chuyển cảnh (cut/fade/dissolve) và chuyển động Ken Burns.",
        )

    def _on_ai_plan_err(self, err: str) -> None:
        self._ai_worker = None
        self._set_busy(False)
        self.status_lbl.setText("Lỗi AI Biên tập.")
        self._append_log(f"Lỗi AI Biên tập: {err}")
        QMessageBox.warning(self, "Lỗi AI Biên tập", err)

    def _start_render(self, render_mode: str) -> None:
        if self._is_busy():
            return
        if not self._project:
            QMessageBox.information(self, "Chưa có dự án", "Hãy chọn một tập phim trước.")
            return

        self._flush_inspector_edits()
        self._flush_bgm_slider()
        self._timeline.mode = render_mode
        w, h = resolve_dimensions(self._project.aspect_ratio, self.res_combo.currentText())
        self._timeline.width = w
        self._timeline.height = h
        self._timeline.fps = int(self.fps_combo.currentData() or 24)
        self._timeline = self._merge_project_media_into_timeline(self._project, self._timeline)
        self._apply_timeline_controls_to_ui()
        self._save_timeline_and_refresh()

        if not self._timeline.playable_clips():
            QMessageBox.warning(
                self,
                "Thiếu ảnh / video",
                "Các cảnh chưa có ảnh Keyframe hoặc file Video. Hãy vẽ Keyframe ở tab Kịch bản trước.",
            )
            return

        exports_dir = get_project_exports_dir(self._project.id)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        suffix = "animatic" if render_mode == "animatic" else "final"
        out_path = str(exports_dir / f"{self._project.id}_{suffix}_{stamp}.mp4")

        self._set_busy(True)
        self.progress_bar.setValue(5)
        self.status_lbl.setText("Đang khởi tạo FFmpeg Auto-Edit...")
        self._append_log(f"Bắt đầu dựng {suffix.upper()} -> {out_path}")

        tl_copy = EditTimeline.from_dict(self._timeline.to_dict())
        self._render_worker = _RenderWorker(
            config=self.config,
            timeline=tl_copy,
            output_path=out_path,
            render_mode=render_mode,
            parent=self,
        )
        self._render_worker.progress_changed.connect(
            lambda msg, pct: (self.status_lbl.setText(msg), self.progress_bar.setValue(pct))
        )
        self._render_worker.finished_result.connect(self._on_render_done)
        self._render_worker.start()

    def _on_render_done(self, ok: bool, msg: str, artifacts: dict, render_mode: str) -> None:
        self._set_busy(False)
        self._append_log(msg)
        if ok and artifacts.get("video"):
            vid_path = artifacts["video"]
            self._last_output_video = vid_path
            self.play_out_btn.setEnabled(True)
            if self._project:
                if render_mode == "animatic":
                    self._project.last_animatic_path = vid_path
                else:
                    self._project.last_export_path = vid_path
                save_project(self._project)

            reply = QMessageBox.information(
                self,
                "Dựng phim hoàn tất",
                f"{msg}\n\nBạn có muốn mở xem video ngay không?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply == QMessageBox.Yes and Path(vid_path).is_file():
                open_path_safely(self, vid_path, title="Không thể mở video")
        else:
            self.progress_bar.setValue(0)
            QMessageBox.warning(self, "Dựng phim thất bại", msg)

    def _export_capcut_draft(self) -> None:
        if self._is_busy():
            return
        if not self._project:
            return
        self._flush_inspector_edits()
        self._flush_bgm_slider()
        if not self._timeline.playable_clips():
            QMessageBox.warning(
                self,
                "Thiếu dữ liệu",
                "Chưa có cảnh nào có Keyframe hoặc Video để xuất sang CapCut.",
            )
            return

        detected = detect_capcut_drafts_dir()
        target_parent: Optional[str] = None
        if detected is not None:
            box = QMessageBox(self)
            box.setWindowTitle("Chọn nơi xuất CapCut Draft")
            box.setText(
                f"Phát hiện thư mục CapCut Drafts trên máy:\n{detected}\n\n"
                "Xuất thẳng vào đây để mở CapCut lên là thấy ngay project!"
            )
            btn_direct = box.addButton("Xuất thẳng vào CapCut", QMessageBox.AcceptRole)
            btn_custom = box.addButton("Chọn thư mục khác...", QMessageBox.ActionRole)
            box.addButton("Hủy", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_direct:
                target_parent = str(detected)
            elif clicked == btn_custom:
                target_parent = QFileDialog.getExistingDirectory(
                    self, "Chọn thư mục lưu CapCut Draft", str(get_project_exports_dir(self._project.id))
                )
            else:
                return
        else:
            target_parent = QFileDialog.getExistingDirectory(
                self,
                "Chọn thư mục lưu CapCut Draft",
                str(get_project_exports_dir(self._project.id)),
            )

        if not target_parent:
            return

        self._set_busy(True)
        self.status_lbl.setText("Đang xuất CapCut Draft...")
        tl_copy = EditTimeline.from_dict(self._timeline.to_dict())

        def do_export() -> tuple[bool, str, str]:
            return CapCutExportService().export_timeline(
                tl_copy, target_parent_dir=target_parent, copy_media=True
            )

        self._capcut_worker = AsyncCallThread(do_export, parent=self)
        self._capcut_worker.finished_ok.connect(
            lambda res: self._on_capcut_done(res[0], res[1], res[2])
        )
        self._capcut_worker.finished_err.connect(
            lambda err: self._on_capcut_done(False, err, "")
        )
        self._capcut_worker.start()

    def _on_capcut_done(self, ok: bool, msg: str, draft_dir: str) -> None:
        self._capcut_worker = None
        self._set_busy(False)
        self._append_log(msg)
        if ok:
            self.status_lbl.setText("Xuất CapCut Draft hoàn tất!")
            if self._project:
                self._project.last_capcut_draft_path = draft_dir
                save_project(self._project)
            reply = QMessageBox.information(
                self,
                "Xuất CapCut Draft thành công",
                f"{msg}\n\nMở thư mục Draft vừa tạo không?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply == QMessageBox.Yes and draft_dir and Path(draft_dir).is_dir():
                open_path_safely(self, draft_dir, title="Không thể mở thư mục Draft")
        else:
            self.status_lbl.setText("Xuất CapCut thất bại.")
            QMessageBox.warning(self, "Xuất CapCut thất bại", msg)

    def _open_last_video(self) -> None:
        if self._last_output_video:
            open_path_safely(self, self._last_output_video, title="Không thể mở video")

    def _open_exports_dir(self) -> None:
        if self._project:
            ex_dir = get_project_exports_dir(self._project.id)
            ex_dir.mkdir(parents=True, exist_ok=True)
            open_path_safely(self, ex_dir, title="Không thể mở thư mục Export")

    def _open_project_folder(self) -> None:
        if self._project:
            pdir = get_project_dir(self._project.id)
            pdir.mkdir(parents=True, exist_ok=True)
            open_path_safely(self, pdir, title="Không thể mở thư mục Dự án")
