"""Storyboard & AI Director panel: Idea -> Shotlist -> Keyframes -> Batch Video."""

from __future__ import annotations

import inspect
import os
import random
import threading
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QIcon, QImageReader, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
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
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig, get_effective_api_key, validate_engine_credentials
from app.core.project_store import (
    delete_project,
    get_project_keyframes_dir,
    list_projects,
    load_project,
    save_project,
)
from app.models import (
    CharacterProfile,
    DramaProject,
    LocationProfile,
    StoryboardShot,
    VideoMode,
    VideoTask,
    load_characters,
    load_locations,
    save_characters,
    save_locations,
)
from app.providers.base import STYLE_PRESETS, get_style_preset
from app.providers.free_image_provider import create_image_provider
from app.providers.gemini_script_provider import GeminiScriptProvider
from app.ui.panels.zoomable_image_dialog import ZoomableImageDialog
from app.ui.widgets.async_worker import AsyncCallThread
from app.ui.widgets.flow_layout import FlowLayout
from app.ui.widgets.image_drop_box import IMAGE_FILTER

SHOT_STATUS_BADGES = {
    "draft": ("Nháp", "#1E293B", "#CBD5E1"),
    "keyframe_ready": ("Có ảnh", "#172E4F", "#7DD3FC"),
    "video_queued": ("Đang render", "#2B1F54", "#C4B5FD"),
    "video_done": ("Xong video", "#0F3325", "#6EE7B7"),
    "error": ("Lỗi ảnh", "#3F151A", "#FCA5A5"),
}

SAMPLE_PREMISE = (
    "Tập 1 — Thức Tỉnh Hệ Thống Võ Đạo:\n"
    "Tại Học viện Võ đạo hiện đại, Tô Minh bị bạn học băng đô đen chế giễu là phế vật không có thiên phú. "
    "Đúng lúc đó, một Tinh linh Hệ thống Chibi bay lơ lửng xuất hiện cùng bảng HUD vàng rực, "
    "tuyên bố chỉ cần tiêu tiền là mở khóa được Thiên phú Cấp S. "
    "Tô Minh lạnh lùng kích hoạt thiên phú Cuồng Lôi, đôi mắt lóe sáng tia sét vàng khiến cả sân đấu choáng váng."
)


class _ScriptSplitWorker(QThread):
    """Runs GeminiScriptProvider.generate_storyboard with live act progress & cancellation."""

    progress_changed = Signal(str)
    finished_ok = Signal(dict)
    finished_err = Signal(str)

    def __init__(
        self,
        config: AppConfig,
        premise: str,
        style_preset_id: str,
        num_shots: int,
        aspect_ratio: str,
        existing_characters: list[CharacterProfile],
        existing_locations: list[LocationProfile],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._premise = premise
        self._style_preset_id = style_preset_id
        self._num_shots = num_shots
        self._aspect_ratio = aspect_ratio
        self._existing_chars = existing_characters
        self._existing_locs = existing_locations
        self.cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            provider = GeminiScriptProvider(self._config)
            data = provider.generate_storyboard(
                premise=self._premise,
                style_preset_id=self._style_preset_id,
                num_shots=self._num_shots,
                aspect_ratio=self._aspect_ratio,
                existing_characters=self._existing_chars,
                existing_locations=self._existing_locs,
                on_progress=self.progress_changed.emit,
                cancel_event=self.cancel_event,
            )
            self.finished_ok.emit(data)
        except Exception as exc:
            self.finished_err.emit(str(exc) or exc.__class__.__name__)


class _BatchKeyframeWorker(QThread):
    """Sequentially generates storyboard keyframe PNGs for selected shots."""

    progress_changed = Signal(int, int, str)  # current_idx, total, status_text
    shot_done = Signal(str, str)  # shot_id, image_path
    shot_error = Signal(str, str)  # shot_id, error_message
    batch_finished = Signal(bool)  # cancelled

    def __init__(
        self,
        config: AppConfig,
        project_id: str,
        shots: list[StoryboardShot],
        style_preset_id: str,
        aspect_ratio: str,
        profiles: list[CharacterProfile],
        locations: Optional[list[LocationProfile]] = None,
        force_random_seed: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._project_id = project_id
        self._shots = list(shots)
        self._style_preset_id = style_preset_id
        self._aspect_ratio = aspect_ratio
        self._profiles = profiles
        self._locations = locations or []
        self._force_random_seed = force_random_seed
        self.cancel_event = threading.Event()

    def _resolve_refs_for_shot(self, shot: StoryboardShot) -> tuple[list[str], str, str]:
        per_char_refs: list[list[str]] = []
        extra_descs: list[str] = []
        wanted = {c.strip().lower() for c in shot.characters if c.strip()}
        shot_vars = {k.strip().lower(): v.strip() for k, v in (shot.character_variants or {}).items()}
        for prof in self._profiles:
            pname_low = prof.name.strip().lower()
            if pname_low in wanted:
                details: list[str] = []
                if prof.face_features.strip():
                    details.append(f"Immutable face: {prof.face_features.strip()}")
                if prof.description.strip():
                    details.append(prof.description.strip())

                var_key = shot_vars.get(pname_low, "")
                variant = prof.get_variant(var_key) if var_key else None
                if variant and variant.description.strip():
                    details.append(f"Variant ({var_key}): {variant.description.strip()}")

                if details:
                    extra_descs.append(f"{prof.name}: {', '.join(details)}")

                imgs: list[str] = []
                for p in prof.effective_face_anchors():
                    if p and Path(p).is_file() and p not in imgs:
                        imgs.append(p)
                if variant:
                    for p in variant.ref_images:
                        if p and Path(p).is_file() and p not in imgs:
                            imgs.append(p)
                for p in prof.image_paths:
                    if p and Path(p).is_file() and p not in imgs:
                        imgs.append(p)
                if imgs:
                    per_char_refs.append(imgs)

        char_refs: list[str] = []
        max_rounds = max((len(imgs) for imgs in per_char_refs), default=0)
        for r_idx in range(max_rounds):
            for imgs in per_char_refs:
                if r_idx < len(imgs):
                    p = imgs[r_idx]
                    if p not in char_refs:
                        char_refs.append(p)
                if len(char_refs) >= 4:
                    break
            if len(char_refs) >= 4:
                break

        loc_refs: list[str] = []
        loc_desc = ""
        loc_name = (shot.location or "").strip().lower()
        if loc_name:
            for loc in self._locations:
                if loc.name.strip().lower() == loc_name:
                    if loc.description.strip():
                        loc_desc = f"{loc.name}: {loc.description.strip()}"
                    for p in loc.image_paths:
                        if p and Path(p).is_file() and p not in loc_refs and p not in char_refs:
                            loc_refs.append(p)
                    break

        combined_refs = (char_refs[:4] + loc_refs[:2])[:6]
        return combined_refs, "; ".join(extra_descs), loc_desc

    def run(self) -> None:
        provider = create_image_provider(self._config)
        preset = get_style_preset(self._style_preset_id)
        kf_dir = get_project_keyframes_dir(self._project_id)
        total = len(self._shots)

        for i, shot in enumerate(self._shots, start=1):
            if self.cancel_event.is_set():
                self.batch_finished.emit(True)
                return

            self.progress_changed.emit(i, total, shot.id)
            refs, char_desc, loc_desc = self._resolve_refs_for_shot(shot)
            base_prompt = (shot.image_prompt or shot.dialogue or f"Scene {shot.index}").strip()
            prompt_parts = [f"Camera framing: {shot.camera}.", base_prompt]
            if loc_desc:
                prompt_parts.append(f"Consistent environment setting: {loc_desc}.")
            if char_desc:
                prompt_parts.append(f"Character visual details: {char_desc}.")
            if preset.prompt_suffix.lower()[:20] not in base_prompt.lower():
                prompt_parts.append(f"Art style: {preset.prompt_suffix}.")
            full_prompt = " ".join(prompt_parts)

            out_file = kf_dir / f"shot_{shot.index:03d}_{shot.id}.png"
            try:
                gen_kwargs: dict = {
                    "prompt": full_prompt,
                    "output_path": out_file,
                    "aspect_ratio": self._aspect_ratio,
                    "reference_images": refs,
                    "negative_prompt": preset.negative_prompt,
                    "cancel_event": self.cancel_event,
                    "on_progress": lambda msg, idx=i, tot=total: self.progress_changed.emit(
                        idx, tot, msg
                    ),
                }
                if "style_preset_id" in inspect.signature(provider.generate_image).parameters:
                    gen_kwargs["style_preset_id"] = self._style_preset_id
                if self._force_random_seed:
                    gen_kwargs["seed"] = random.randint(1, 2**31 - 1)
                saved = provider.generate_image(**gen_kwargs)
                self.shot_done.emit(shot.id, saved)
            except Exception as exc:
                self.shot_error.emit(shot.id, str(exc) or exc.__class__.__name__)

        self.batch_finished.emit(self.cancel_event.is_set())


class _ClickablePreviewLabel(QLabel):
    """Clickable QLabel emitting clicked on left-click for instant zoom preview."""

    clicked = Signal()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class StoryboardPanel(QWidget):
    """Flagship AI Short Drama panel: Story -> AI Shotlist -> Keyframes -> Video Queue."""

    enqueue_requested = Signal(list, bool)
    characters_updated = Signal()
    locations_updated = Signal()
    open_characters_requested = Signal()
    open_locations_requested = Signal()
    open_auto_edit_requested = Signal(str)
    project_saved = Signal(str)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._projects: list[DramaProject] = []
        self._project: DramaProject = DramaProject()
        self._loading_inspector = False
        self._loading_project_ui = False
        self._script_worker: Optional[AsyncCallThread] = None
        self._script_target_project_id: str = ""
        self._kf_worker: Optional[_BatchKeyframeWorker] = None
        self._kf_target_project_id: str = ""
        self._kf_batch_errors: list[str] = []
        self._thumb_icon_cache: dict[tuple[str, int], QIcon] = {}
        self._inspector_save_timer = QTimer(self)
        self._inspector_save_timer.setSingleShot(True)
        self._inspector_save_timer.setInterval(350)
        self._inspector_save_timer.timeout.connect(self._commit_inspector_to_shot)
        self._preview_pixmap: Optional[QPixmap] = None
        self._last_preview_ts: float = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # 1. Top Project Bar
        proj_bar = QFrame()
        proj_bar.setObjectName("ActionBar")
        proj_flow = FlowLayout(proj_bar, margin=8, h_spacing=8, v_spacing=6)

        proj_flow.addWidget(QLabel("Dự án / Tập:"))
        self.project_combo = QComboBox()
        self.project_combo.setMinimumWidth(185)
        self.project_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.project_combo.setMinimumContentsLength(14)
        self.project_combo.currentIndexChanged.connect(self._on_project_combo_changed)
        proj_flow.addWidget(self.project_combo)

        self.new_proj_btn = QPushButton("➕ Tập mới")
        self.new_proj_btn.setProperty("compact", True)
        self.new_proj_btn.setCursor(Qt.PointingHandCursor)
        self.new_proj_btn.clicked.connect(self._create_new_project)
        proj_flow.addWidget(self.new_proj_btn)

        self.save_proj_btn = QPushButton("💾 Lưu")
        self.save_proj_btn.setProperty("compact", True)
        self.save_proj_btn.setProperty("variant", "soft")
        self.save_proj_btn.setCursor(Qt.PointingHandCursor)
        self.save_proj_btn.clicked.connect(self._save_current_project_clicked)
        proj_flow.addWidget(self.save_proj_btn)

        self.del_proj_btn = QPushButton("🗑 Xóa")
        self.del_proj_btn.setProperty("compact", True)
        self.del_proj_btn.setProperty("variant", "ghost")
        self.del_proj_btn.setCursor(Qt.PointingHandCursor)
        self.del_proj_btn.clicked.connect(self._delete_current_project)
        proj_flow.addWidget(self.del_proj_btn)

        style_wrap = QWidget()
        style_row = QHBoxLayout(style_wrap)
        style_row.setContentsMargins(0, 0, 0, 0)
        style_row.setSpacing(6)
        style_row.addWidget(QLabel("Phong cách:"))
        self.style_combo = QComboBox()
        self.style_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.style_combo.setMinimumContentsLength(12)
        for pid, preset in STYLE_PRESETS.items():
            self.style_combo.addItem(preset.name_vi, pid)
        self.style_combo.currentIndexChanged.connect(self._on_project_meta_changed)
        style_row.addWidget(self.style_combo)
        proj_flow.addWidget(style_wrap)

        self.aspect_combo = QComboBox()
        self.aspect_combo.addItem("16:9 Ngang", "16:9")
        self.aspect_combo.addItem("9:16 Dọc", "9:16")
        self.aspect_combo.currentIndexChanged.connect(self._on_project_meta_changed)
        proj_flow.addWidget(self.aspect_combo)

        self.shots_spin = QSpinBox()
        self.shots_spin.setRange(4, 120)
        self.shots_spin.setValue(10)
        self.shots_spin.setSuffix(" cảnh")
        self.shots_spin.setMinimumWidth(98)
        proj_flow.addWidget(self.shots_spin)

        root.addWidget(proj_bar)

        # 2. Sub-tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_idea_tab(), "📝 1. Ý tưởng && Chia cảnh AI")
        self.tabs.addTab(self._build_shots_tab(), "🎬 2. Bảng Phân cảnh · Keyframe → Video")
        root.addWidget(self.tabs, 1)

        self._init_projects()

    def _build_idea_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Nhập ý tưởng, tóm tắt hoặc chương truyện (Tiếng Việt hoặc Anh):"))
        top_row.addStretch()
        self.sample_btn = QPushButton("💡 Chèn ví dụ mẫu")
        self.sample_btn.setProperty("compact", True)
        self.sample_btn.setCursor(Qt.PointingHandCursor)
        self.sample_btn.clicked.connect(self._insert_sample_premise)
        top_row.addWidget(self.sample_btn)
        layout.addLayout(top_row)

        self.premise_edit = QPlainTextEdit()
        self.premise_edit.setMinimumHeight(170)
        self.premise_edit.setPlaceholderText(
            "Dán cốt truyện hoặc ý tưởng tập phim vào đây...\n"
            "AI Đạo diễn sẽ tự trích xuất nhân vật, viết prompt ảnh Keyframe tiếng Anh chuẩn phong cách, "
            "prompt chuyển động Video, và chia thành danh sách cảnh kèm lời thoại tiếng Việt."
        )
        self.premise_edit.textChanged.connect(self._on_premise_changed)
        layout.addWidget(self.premise_edit, 1)

        gen_row = QHBoxLayout()
        gen_row.setSpacing(10)
        self.auto_add_chars_cb = QCheckBox("Tự động lưu nhân vật && bối cảnh mới vào Hồ sơ")
        self.auto_add_chars_cb.setChecked(True)
        gen_row.addWidget(self.auto_add_chars_cb)
        gen_row.addStretch()
        self.ai_split_btn = QPushButton("✨ AI Đạo diễn tách kịch bản && phân cảnh")
        self.ai_split_btn.setProperty("variant", "primary")
        self.ai_split_btn.setMinimumHeight(38)
        self.ai_split_btn.setCursor(Qt.PointingHandCursor)
        self.ai_split_btn.clicked.connect(self._generate_storyboard_ai)
        gen_row.addWidget(self.ai_split_btn)
        layout.addLayout(gen_row)

        summary_box = QGroupBox("Tổng quan Tập && Nhân vật phát hiện")
        s_layout = QVBoxLayout(summary_box)
        s_layout.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.addWidget(QLabel("Tên tập:"))
        self.episode_title_edit = QLineEdit()
        self.episode_title_edit.setPlaceholderText("Ví dụ: Tập 1 — Thức Tỉnh Hệ Thống")
        self.episode_title_edit.textChanged.connect(self._on_title_changed)
        title_row.addWidget(self.episode_title_edit, 1)
        s_layout.addLayout(title_row)

        self.chars_summary_label = QLabel(
            "Chưa có phân cảnh. Nhập ý tưởng ở trên và bấm 'AI Đạo diễn tách kịch bản' để bắt đầu."
        )
        self.chars_summary_label.setObjectName("MutedLabel")
        self.chars_summary_label.setWordWrap(True)
        s_layout.addWidget(self.chars_summary_label)

        nav_row = QHBoxLayout()
        nav_row.setSpacing(8)
        self.open_chars_btn = QPushButton("🧑 Mở Hồ sơ nhân vật để vẽ 4 góc")
        self.open_chars_btn.setProperty("variant", "soft")
        self.open_chars_btn.setCursor(Qt.PointingHandCursor)
        self.open_chars_btn.clicked.connect(self.open_characters_requested.emit)

        self.open_locs_btn = QPushButton("🏛 Mở Hồ sơ Bối cảnh")
        self.open_locs_btn.setProperty("variant", "soft")
        self.open_locs_btn.setCursor(Qt.PointingHandCursor)
        self.open_locs_btn.clicked.connect(self.open_locations_requested.emit)

        self.goto_auto_edit_btn = QPushButton("✂️ Mở Auto-Edit && Dựng phim")
        self.goto_auto_edit_btn.setProperty("variant", "primary")
        self.goto_auto_edit_btn.setCursor(Qt.PointingHandCursor)
        self.goto_auto_edit_btn.clicked.connect(
            lambda: self.open_auto_edit_requested.emit(self._project.id)
        )

        self.goto_shots_btn = QPushButton("🎬 Sang Bảng Phân cảnh →")
        self.goto_shots_btn.setProperty("variant", "success")
        self.goto_shots_btn.setCursor(Qt.PointingHandCursor)
        self.goto_shots_btn.clicked.connect(lambda: self.tabs.setCurrentIndex(1))

        nav_row.addWidget(self.open_chars_btn)
        nav_row.addWidget(self.open_locs_btn)
        nav_row.addStretch()
        nav_row.addWidget(self.goto_auto_edit_btn)
        nav_row.addWidget(self.goto_shots_btn)
        s_layout.addLayout(nav_row)

        layout.addWidget(summary_box)
        return widget

    def _build_shots_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)

        # Toolbar
        tools_bar = QFrame()
        tools_bar.setObjectName("ActionBar")
        tools_flow = FlowLayout(tools_bar, margin=8, h_spacing=6, v_spacing=6)

        self.add_shot_btn = QPushButton("➕ Thêm cảnh")
        self.del_shot_btn = QPushButton("🗑 Xóa cảnh")
        self.draw_sel_btn = QPushButton("🎨 Vẽ Keyframe chọn")
        self.draw_all_btn = QPushButton("🎨 Vẽ TẤT CẢ Keyframe")
        self.draw_all_btn.setProperty("variant", "soft")
        self.stop_kf_btn = QPushButton("⏹ Dừng")
        self.stop_kf_btn.setProperty("variant", "danger")
        self.stop_kf_btn.setEnabled(False)
        self.shot_engine_combo = QComboBox()
        self.shot_engine_combo.setToolTip("Chọn Engine tạo Video cho Bảng phân cảnh")
        self.shot_engine_combo.addItem("Engine Video: Theo Cài đặt", "")
        self.shot_engine_combo.addItem("🎬 ComfyUI Wan 2.1/2.2 (0đ)", "comfyui_wan")
        self.shot_engine_combo.addItem("⚡ fal.ai Kling v2.1", "fal_kling")
        self.shot_engine_combo.addItem("⚡ fal.ai Wan 2.1", "fal_wan")
        self.shot_engine_combo.addItem("✨ Gemini Interactions", "interactions")
        self.shot_engine_combo.addItem("✨ Veo API", "veo")
        self.render_video_btn = QPushButton("🎥 Render Video (Ảnh → Video)")
        self.render_video_btn.setProperty("variant", "success")

        self.auto_edit_btn = QPushButton("✂️ Sang Auto-Edit")
        self.auto_edit_btn.setProperty("variant", "primary")

        self.add_shot_btn.clicked.connect(self._add_blank_shot)
        self.del_shot_btn.clicked.connect(self._delete_selected_shot)
        self.draw_sel_btn.clicked.connect(self._draw_selected_keyframe)
        self.draw_all_btn.clicked.connect(self._draw_all_keyframes)
        self.stop_kf_btn.clicked.connect(self._stop_keyframe_batch)
        self.render_video_btn.clicked.connect(self._render_all_ready_shots)
        self.auto_edit_btn.clicked.connect(
            lambda: self.open_auto_edit_requested.emit(self._project.id)
        )

        for btn in (
            self.add_shot_btn,
            self.del_shot_btn,
            self.draw_sel_btn,
            self.draw_all_btn,
            self.stop_kf_btn,
            self.render_video_btn,
            self.auto_edit_btn,
        ):
            btn.setProperty("compact", True)
            btn.setCursor(Qt.PointingHandCursor)
            tools_flow.addWidget(btn)

        tools_flow.addWidget(self.shot_engine_combo)
        self.stats_pill = QLabel("Cảnh: 0 · Có ảnh: 0 · Xong video: 0")
        self.stats_pill.setObjectName("StatsPill")
        tools_flow.addWidget(self.stats_pill)

        layout.addWidget(tools_bar)

        # Splitter: Left shot table | Right shot inspector
        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(8)
        splitter.setChildrenCollapsible(False)

        self.shot_table = QTableWidget(0, 6)
        self.shot_table.setMinimumWidth(330)
        self.shot_table.setHorizontalHeaderLabels(
            ["#", "Ảnh", "Góc máy / NV", "Lời thoại", "Giây", "Trạng thái"]
        )
        hdr = self.shot_table.horizontalHeader()
        hdr.setMinimumSectionSize(32)
        hdr.setSectionResizeMode(0, QHeaderView.Fixed)
        self.shot_table.setColumnWidth(0, 32)
        hdr.setSectionResizeMode(1, QHeaderView.Fixed)
        self.shot_table.setColumnWidth(1, 96)
        hdr.setSectionResizeMode(2, QHeaderView.Interactive)
        self.shot_table.setColumnWidth(2, 118)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.Fixed)
        self.shot_table.setColumnWidth(4, 44)
        hdr.setSectionResizeMode(5, QHeaderView.Fixed)
        self.shot_table.setColumnWidth(5, 98)
        self.shot_table.setTextElideMode(Qt.ElideRight)
        self.shot_table.verticalHeader().setVisible(False)
        self.shot_table.verticalHeader().setDefaultSectionSize(58)
        self.shot_table.setIconSize(QSize(88, 50))
        self.shot_table.setAlternatingRowColors(True)
        self.shot_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.shot_table.setSelectionMode(QTableWidget.SingleSelection)
        self.shot_table.setShowGrid(False)
        self.shot_table.currentCellChanged.connect(self._on_shot_row_changed)
        self.shot_table.cellDoubleClicked.connect(self._on_shot_cell_clicked)
        splitter.addWidget(self.shot_table)

        # Right inspector inside QScrollArea
        inspector_scroll = QScrollArea()
        inspector_scroll.setWidgetResizable(True)
        inspector_scroll.setFrameShape(QFrame.NoFrame)
        inspector_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        inspector_scroll.setMinimumWidth(260)

        insp_box = QGroupBox("Chi tiết Cảnh đang chọn")
        insp = QVBoxLayout(insp_box)
        insp.setSpacing(8)

        self.kf_preview = _ClickablePreviewLabel("Chưa có ảnh Keyframe\n(Bấm 'Vẽ Keyframe' hoặc chọn ảnh tay)")
        self.kf_preview.setAlignment(Qt.AlignCenter)
        self.kf_preview.setWordWrap(True)
        self.kf_preview.setMinimumHeight(160)
        self.kf_preview.setMaximumHeight(225)
        self.kf_preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.kf_preview.setCursor(Qt.PointingHandCursor)
        self.kf_preview.setToolTip("Bấm vào ảnh để xem lớn & phóng to")
        self.kf_preview.setStyleSheet(
            "background-color: #090C12; border: 1px dashed #334155; border-radius: 10px; color: #64748B;"
        )
        self.kf_preview.clicked.connect(self._zoom_selected_keyframe)
        insp.addWidget(self.kf_preview)

        kf_btns_wrap = QWidget()
        kf_btns = FlowLayout(kf_btns_wrap, margin=0, h_spacing=6, v_spacing=6)
        self.redraw_one_btn = QPushButton("🎨 Vẽ lại")
        self.redraw_one_btn.setProperty("compact", True)
        self.redraw_one_btn.setProperty("variant", "soft")
        self.redraw_one_btn.setCursor(Qt.PointingHandCursor)
        self.redraw_one_btn.clicked.connect(self._draw_selected_keyframe)

        self.pick_kf_btn = QPushButton("📂 Chọn ảnh")
        self.pick_kf_btn.setProperty("compact", True)
        self.pick_kf_btn.setCursor(Qt.PointingHandCursor)
        self.pick_kf_btn.clicked.connect(self._pick_manual_keyframe)

        self.zoom_kf_btn = QPushButton("🔍 Phóng to")
        self.zoom_kf_btn.setProperty("compact", True)
        self.zoom_kf_btn.setCursor(Qt.PointingHandCursor)
        self.zoom_kf_btn.clicked.connect(self._zoom_selected_keyframe)

        kf_btns.addWidget(self.redraw_one_btn)
        kf_btns.addWidget(self.pick_kf_btn)
        kf_btns.addWidget(self.zoom_kf_btn)
        insp.addWidget(kf_btns_wrap)

        row_meta = QHBoxLayout()
        row_meta.setSpacing(6)
        self.camera_edit = QLineEdit()
        self.camera_edit.setMinimumWidth(72)
        self.camera_edit.setPlaceholderText("Góc máy (vd: Close-Up)")
        self.dur_spin = QSpinBox()
        self.dur_spin.setRange(3, 15)
        self.dur_spin.setSuffix("s")
        self.dur_spin.setMinimumWidth(58)
        self.trans_combo = QComboBox()
        self.trans_combo.addItems(["cut", "fade", "dissolve"])
        self.trans_combo.setMinimumWidth(64)
        row_meta.addWidget(self.camera_edit, 2)
        row_meta.addWidget(self.dur_spin)
        row_meta.addWidget(self.trans_combo)
        insp.addLayout(row_meta)

        chars_lbl = QLabel("Nhân vật trong cảnh (cách nhau dấu phẩy):")
        chars_lbl.setWordWrap(True)
        insp.addWidget(chars_lbl)
        self.shot_chars_edit = QLineEdit()
        self.shot_chars_edit.setPlaceholderText("Ví dụ: Tô Minh, Tinh linh Hệ thống")
        insp.addWidget(self.shot_chars_edit)

        self.char_variants_edit = QLineEdit()
        self.char_variants_edit.setPlaceholderText(
            "Biến thể nhân vật (vd: Tô Minh=co_trang, Sư tôn=thuong_tich)"
        )
        insp.addWidget(self.char_variants_edit)

        self.saved_chars_hint = QLabel("")
        self.saved_chars_hint.setObjectName("MutedLabel")
        self.saved_chars_hint.setWordWrap(True)
        insp.addWidget(self.saved_chars_hint)

        insp.addWidget(QLabel("Bối cảnh (Location Sync):"))
        self.shot_location_combo = QComboBox()
        self.shot_location_combo.setEditable(True)
        self.shot_location_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.shot_location_combo.setMinimumContentsLength(8)
        self.shot_location_combo.setPlaceholderText("Ví dụ: Sân đấu Học viện Võ đạo")
        insp.addWidget(self.shot_location_combo)

        self.saved_locs_hint = QLabel("")
        self.saved_locs_hint.setObjectName("MutedLabel")
        self.saved_locs_hint.setWordWrap(True)
        insp.addWidget(self.saved_locs_hint)

        row_speak = QHBoxLayout()
        row_speak.setSpacing(6)
        self.speaker_edit = QLineEdit()
        self.speaker_edit.setPlaceholderText("Người nói (vd: Tô Minh)")
        self.emotion_edit = QLineEdit()
        self.emotion_edit.setPlaceholderText("Cảm xúc (vd: lạnh lùng)")
        row_speak.addWidget(self.speaker_edit, 1)
        row_speak.addWidget(self.emotion_edit, 1)
        insp.addLayout(row_speak)

        insp.addWidget(QLabel("Lời thoại / Thuyết minh (Tiếng Việt):"))
        self.dialogue_edit = QPlainTextEdit()
        self.dialogue_edit.setFixedHeight(56)
        insp.addWidget(self.dialogue_edit)

        hud_lbl = QLabel("Chữ HUD Hệ thống (tùy chọn — chèn khi Edit):")
        hud_lbl.setWordWrap(True)
        insp.addWidget(hud_lbl)
        self.hud_edit = QLineEdit()
        self.hud_edit.setPlaceholderText("Ví dụ: HỆ THỐNG: MỞ KHÓA THIÊN PHÚ [CUỒNG LÔI - HẠNG S]")
        insp.addWidget(self.hud_edit)

        intro_card_row = QHBoxLayout()
        intro_card_row.setSpacing(6)
        self.intro_card_name_edit = QLineEdit()
        self.intro_card_name_edit.setPlaceholderText("Thẻ giới thiệu Nhân vật (vd: Diệp Phàm)")
        self.intro_card_title_edit = QLineEdit()
        self.intro_card_title_edit.setPlaceholderText("Danh hiệu / Tu vi (vd: Thái Cổ Thánh Thể)")
        intro_card_row.addWidget(self.intro_card_name_edit, 1)
        intro_card_row.addWidget(self.intro_card_title_edit, 1)
        insp.addLayout(intro_card_row)

        insp.addWidget(QLabel("Prompt vẽ ảnh Keyframe (Tiếng Anh):"))
        self.img_prompt_edit = QPlainTextEdit()
        self.img_prompt_edit.setFixedHeight(72)
        insp.addWidget(self.img_prompt_edit)

        insp.addWidget(QLabel("Prompt chuyển động Video (Tiếng Anh):"))
        self.motion_prompt_edit = QPlainTextEdit()
        self.motion_prompt_edit.setFixedHeight(62)
        insp.addWidget(self.motion_prompt_edit)

        self.render_one_btn = QPushButton("🎥 Render riêng cảnh này")
        self.render_one_btn.setProperty("variant", "primary")
        self.render_one_btn.setCursor(Qt.PointingHandCursor)
        self.render_one_btn.clicked.connect(self._render_selected_shot)
        insp.addWidget(self.render_one_btn)

        for field_widget in (
            self.camera_edit,
            self.shot_chars_edit,
            self.char_variants_edit,
            self.speaker_edit,
            self.emotion_edit,
            self.hud_edit,
            self.intro_card_name_edit,
            self.intro_card_title_edit,
        ):
            field_widget.textChanged.connect(self._save_inspector_to_shot)
        self.dur_spin.valueChanged.connect(self._save_inspector_to_shot)
        self.trans_combo.currentIndexChanged.connect(self._save_inspector_to_shot)
        self.shot_location_combo.currentTextChanged.connect(self._save_inspector_to_shot)
        self.dialogue_edit.textChanged.connect(self._save_inspector_to_shot)
        self.img_prompt_edit.textChanged.connect(self._save_inspector_to_shot)
        self.motion_prompt_edit.textChanged.connect(self._save_inspector_to_shot)

        inspector_scroll.setWidget(insp_box)
        splitter.addWidget(inspector_scroll)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([520, 420])
        layout.addWidget(splitter, 1)

        self.refresh_character_hints()
        self.refresh_location_hints()
        return widget

    def update_config(self, config: AppConfig) -> None:
        """Refresh active configuration."""
        self.config = config

    def stop_workers(self) -> None:
        """Cancel any active batch keyframe or script generation threads."""
        self._inspector_save_timer.stop()
        if self._kf_worker is not None and self._kf_worker.isRunning():
            self._kf_worker.cancel_event.set()
            self._kf_worker.wait(2000)
        if self._script_worker is not None:
            try:
                if self._script_worker.isRunning():
                    self._script_worker.request_cancel()
                    self._script_worker.wait(1500)
            except RuntimeError:
                pass
            self._script_worker = None

    def _is_busy(self) -> bool:
        kf_running = bool(self._kf_worker is not None and self._kf_worker.isRunning())
        script_running = False
        if self._script_worker is not None:
            try:
                script_running = self._script_worker.isRunning()
            except RuntimeError:
                script_running = False
        return kf_running or script_running

    def _set_project_controls_enabled(self, enabled: bool) -> None:
        self.project_combo.setEnabled(enabled)
        self.new_proj_btn.setEnabled(enabled)
        self.del_proj_btn.setEnabled(enabled)

    def refresh_character_hints(self) -> None:
        """Update helper label showing currently saved character profiles."""
        profiles = load_characters()
        if profiles:
            names = ", ".join(p.name for p in profiles)
            self.saved_chars_hint.setText(f"Hồ sơ nhân vật sẵn có: {names}")
        else:
            self.saved_chars_hint.setText(
                "Chưa có hồ sơ nhân vật nào — hãy tạo hoặc chạy AI tách kịch bản ở tab 1."
            )

    def refresh_location_hints(self) -> None:
        """Update location combo and helper label showing saved location profiles."""
        locations = load_locations()
        cur_txt = self.shot_location_combo.currentText()
        self._loading_inspector = True
        self.shot_location_combo.clear()
        self.shot_location_combo.addItem("")
        for loc in locations:
            self.shot_location_combo.addItem(loc.name)
        if cur_txt:
            self.shot_location_combo.setCurrentText(cur_txt)
        self._loading_inspector = False

        if locations:
            names = ", ".join(loc.name for loc in locations)
            self.saved_locs_hint.setText(f"Bối cảnh sẵn có: {names}")
        else:
            self.saved_locs_hint.setText(
                "Chưa có hồ sơ bối cảnh — hãy tạo hoặc chạy AI tách kịch bản ở tab 1."
            )

    def _init_projects(self) -> None:
        self._projects = list_projects()
        if self._projects:
            self._project = self._projects[0]
        else:
            self._project = DramaProject(
                style_preset=self.config.default_style_preset or "donghua_3d",
                aspect_ratio=self.config.default_aspect_ratio or "16:9",
                resolution=self.config.default_resolution or "720p",
            )
            self._projects = [self._project]
        self._refresh_project_combo()
        self._load_project_into_ui(self._project)

    def _refresh_project_combo(self) -> None:
        self._loading_project_ui = True
        self.project_combo.clear()
        for proj in self._projects:
            label = f"{proj.title} ({len(proj.shots)} cảnh)"
            self.project_combo.addItem(label, proj.id)
        idx = self.project_combo.findData(self._project.id)
        if idx >= 0:
            self.project_combo.setCurrentIndex(idx)
        self._loading_project_ui = False

    def _load_project_into_ui(self, proj: DramaProject) -> None:
        self._loading_project_ui = True
        self._project = proj
        self.premise_edit.setPlainText(proj.premise)
        self.episode_title_edit.setText(proj.title)

        st_idx = self.style_combo.findData(proj.style_preset)
        self.style_combo.setCurrentIndex(st_idx if st_idx >= 0 else 0)

        ar_idx = self.aspect_combo.findData(proj.aspect_ratio)
        self.aspect_combo.setCurrentIndex(ar_idx if ar_idx >= 0 else 0)
        self._loading_project_ui = False

        self._refresh_shot_table()
        if proj.shots:
            self.shot_table.selectRow(0)
            self._load_shot_into_inspector(proj.shots[0])
        else:
            self._clear_inspector()
        self._update_summary_label()

    def _on_project_combo_changed(self, idx: int) -> None:
        if self._loading_project_ui or idx < 0:
            return
        if self._is_busy():
            return
        pid = str(self.project_combo.itemData(idx) or "")
        for p in self._projects:
            if p.id == pid:
                fresh = load_project(pid) or p
                self._load_project_into_ui(fresh)
                break

    def _create_new_project(self) -> None:
        if self._is_busy():
            QMessageBox.information(self, "Đang xử lý", "Vui lòng đợi tác vụ đang chạy hoàn tất hoặc bấm Dừng.")
            return
        new_num = len(self._projects) + 1
        proj = DramaProject(
            title=f"Tập {new_num} — Chưa đặt tên",
            style_preset=str(self.style_combo.currentData() or "donghua_3d"),
            aspect_ratio=str(self.aspect_combo.currentData() or "16:9"),
            resolution=self.config.default_resolution or "720p",
        )
        self._projects.insert(0, proj)
        self._project = proj
        save_project(proj)
        self._refresh_project_combo()
        self._load_project_into_ui(proj)
        self.tabs.setCurrentIndex(0)

    def _save_current_project_clicked(self) -> None:
        self._flush_inspector_edits()
        save_project(self._project)
        self._refresh_project_combo()
        self.project_saved.emit(self._project.id)
        QMessageBox.information(self, "Đã lưu", f"Đã lưu dự án '{self._project.title}'.")

    def _delete_current_project(self) -> None:
        if self._is_busy():
            QMessageBox.information(self, "Đang xử lý", "Vui lòng đợi tác vụ đang chạy hoàn tất hoặc bấm Dừng.")
            return
        reply = QMessageBox.question(
            self, "Xác nhận xóa", f"Xóa dự án '{self._project.title}' và toàn bộ Keyframe của tập này?"
        )
        if reply != QMessageBox.Yes:
            return
        delete_project(self._project.id)
        self._projects = [p for p in self._projects if p.id != self._project.id]
        if not self._projects:
            self._projects = [
                DramaProject(
                    style_preset=self.config.default_style_preset or "donghua_3d",
                    aspect_ratio=self.config.default_aspect_ratio or "16:9",
                )
            ]
        self._project = self._projects[0]
        self._refresh_project_combo()
        self._load_project_into_ui(self._project)

    def _on_project_meta_changed(self) -> None:
        if self._loading_project_ui:
            return
        self._project.style_preset = str(self.style_combo.currentData() or "donghua_3d")
        self._project.aspect_ratio = str(self.aspect_combo.currentData() or "16:9")

    def _on_premise_changed(self) -> None:
        if self._loading_project_ui:
            return
        self._project.premise = self.premise_edit.toPlainText()

    def _on_title_changed(self) -> None:
        if self._loading_project_ui:
            return
        self._project.title = self.episode_title_edit.text().strip() or "Tập 1"

    def _insert_sample_premise(self) -> None:
        self.premise_edit.setPlainText(SAMPLE_PREMISE)

    def _update_summary_label(self) -> None:
        n_shots = len(self._project.shots)
        if n_shots == 0:
            self.chars_summary_label.setText(
                "Chưa có phân cảnh. Nhập ý tưởng ở trên và bấm 'AI Đạo diễn tách kịch bản' để bắt đầu."
            )
            return
        char_names: list[str] = []
        for s in self._project.shots:
            for c in s.characters:
                if c not in char_names:
                    char_names.append(c)
        chars_str = ", ".join(char_names) if char_names else "Chưa gắn nhân vật"
        self.chars_summary_label.setText(
            f"Đã có {n_shots} cảnh · Nhân vật xuất hiện: {chars_str}"
        )

    def _generate_storyboard_ai(self) -> None:
        if self._script_worker is not None and self._script_worker.isRunning():
            return
        if not get_effective_api_key(self.config):
            QMessageBox.warning(
                self, "Chưa có API Key", "Vui lòng nhập Gemini API Key trong tab ⚙ Cài đặt trước."
            )
            return

        premise = self.premise_edit.toPlainText().strip()
        if not premise:
            QMessageBox.warning(self, "Thiếu nội dung", "Vui lòng nhập ý tưởng hoặc truyện trước.")
            return

        style_id = str(self.style_combo.currentData() or "donghua_3d")
        aspect = str(self.aspect_combo.currentData() or "16:9")
        num_shots = self.shots_spin.value()
        existing_chars = load_characters()
        existing_locs = load_locations()

        self._script_target_project_id = self._project.id
        self.ai_split_btn.setEnabled(False)
        self.ai_split_btn.setText("⏳ AI Đạo diễn đang phân cảnh...")
        self._set_project_controls_enabled(False)

        self._script_worker = _ScriptSplitWorker(
            config=self.config,
            premise=premise,
            style_preset_id=style_id,
            num_shots=num_shots,
            aspect_ratio=aspect,
            existing_characters=existing_chars,
            existing_locations=existing_locs,
            parent=self,
        )
        self._script_worker.progress_changed.connect(
            lambda msg: self.ai_split_btn.setText(f"⏳ {msg}")
        )
        self._script_worker.finished_ok.connect(self._on_storyboard_ok)
        self._script_worker.finished_err.connect(self._on_storyboard_err)
        self._script_worker.start()

    def _on_storyboard_ok(self, data: dict) -> None:
        self._script_worker = None
        self.ai_split_btn.setEnabled(True)
        self.ai_split_btn.setText("✨ AI Đạo diễn tách kịch bản && phân cảnh")
        self._set_project_controls_enabled(True)
        if not isinstance(data, dict) or (
            self._script_target_project_id and self._project.id != self._script_target_project_id
        ):
            return

        style_id = str(self.style_combo.currentData() or "donghua_3d")
        self._project.title = data.get("episode_title") or self._project.title
        self._project.premise = self.premise_edit.toPlainText().strip()
        self._project.style_preset = style_id
        self._project.aspect_ratio = str(self.aspect_combo.currentData() or "16:9")

        # Auto-add newly extracted characters & locations
        added_names: list[str] = []
        added_locs: list[str] = []
        if self.auto_add_chars_cb.isChecked():
            profiles = load_characters()
            existing_names = {p.name.strip().lower(): p for p in profiles}
            for ch in data.get("characters") or []:
                cname = (ch.get("name") or "").strip()
                if not cname:
                    continue
                if cname.lower() not in existing_names:
                    new_prof = CharacterProfile(
                        name=cname,
                        role=ch.get("role") or "",
                        description=ch.get("description") or "",
                        style_preset="chibi_3d" if "tinh linh" in cname.lower() or "chibi" in (ch.get("description") or "").lower() else style_id,
                        voice_id=ch.get("voice_hint") or "vi-VN-NamMinhNeural",
                    )
                    profiles.append(new_prof)
                    existing_names[cname.lower()] = new_prof
                    added_names.append(cname)
                if existing_names[cname.lower()].id not in self._project.character_ids:
                    self._project.character_ids.append(existing_names[cname.lower()].id)
            if added_names:
                save_characters(profiles)
                self.characters_updated.emit()
                self.refresh_character_hints()

            locs = load_locations()
            existing_loc_names = {loc.name.strip().lower(): loc for loc in locs}
            for raw_loc in data.get("locations") or []:
                lname = (raw_loc.get("name") or "").strip()
                if not lname:
                    continue
                if lname.lower() not in existing_loc_names:
                    new_loc = LocationProfile(
                        name=lname,
                        time_of_day=raw_loc.get("time_of_day") or "",
                        description=raw_loc.get("description") or "",
                        style_preset=style_id,
                    )
                    locs.append(new_loc)
                    existing_loc_names[lname.lower()] = new_loc
                    added_locs.append(lname)
                if existing_loc_names[lname.lower()].id not in self._project.location_ids:
                    self._project.location_ids.append(existing_loc_names[lname.lower()].id)
            if added_locs:
                save_locations(locs)
                self.locations_updated.emit()
                self.refresh_location_hints()

        # Build shots
        new_shots: list[StoryboardShot] = []
        raw_shots = data.get("shots")
        if not isinstance(raw_shots, list):
            raw_shots = []
        for raw_sh in raw_shots:
            if not isinstance(raw_sh, dict):
                continue
            try:
                idx_val = int(raw_sh.get("index", len(new_shots) + 1) or (len(new_shots) + 1))
            except (TypeError, ValueError):
                idx_val = len(new_shots) + 1
            try:
                dur_val = max(2, min(30, int(raw_sh.get("duration_seconds", 4) or 4)))
            except (TypeError, ValueError):
                dur_val = 4
            chars_raw = raw_sh.get("characters")
            chars_list = [str(c).strip() for c in chars_raw] if isinstance(chars_raw, list) else []
            new_shots.append(
                StoryboardShot(
                    index=idx_val,
                    camera=str(raw_sh.get("camera") or "Medium Shot"),
                    characters=chars_list,
                    location=str(raw_sh.get("location") or ""),
                    image_prompt=str(raw_sh.get("image_prompt") or ""),
                    motion_prompt=str(raw_sh.get("motion_prompt") or ""),
                    dialogue=str(raw_sh.get("dialogue") or ""),
                    speaker=str(raw_sh.get("speaker") or ""),
                    emotion=str(raw_sh.get("emotion") or ""),
                    duration_seconds=dur_val,
                    transition=str(raw_sh.get("transition") or "cut"),
                    hud_text=str(raw_sh.get("hud_text") or ""),
                    status="draft",
                )
            )
        self._project.shots = new_shots
        save_project(self._project)
        self.project_saved.emit(self._project.id)

        self._loading_project_ui = True
        self.episode_title_edit.setText(self._project.title)
        self._loading_project_ui = False
        self._refresh_project_combo()
        self._refresh_shot_table()
        if new_shots:
            self.shot_table.selectRow(0)
            self._load_shot_into_inspector(new_shots[0])
        self._update_summary_label()

        msg = f"Đã tạo {len(new_shots)} phân cảnh cho '{self._project.title}'."
        if added_names:
            msg += f"\nĐã tự thêm {len(added_names)} nhân vật mới ({', '.join(added_names)})."
        if added_locs:
            msg += f"\nĐã tự thêm {len(added_locs)} bối cảnh mới ({', '.join(added_locs)})."
        QMessageBox.information(self, "Hoàn tất tách kịch bản", msg)

    def _on_storyboard_err(self, err: str) -> None:
        self._script_worker = None
        self.ai_split_btn.setEnabled(True)
        self.ai_split_btn.setText("✨ AI Đạo diễn tách kịch bản && phân cảnh")
        self._set_project_controls_enabled(True)
        QMessageBox.warning(self, "Lỗi tách kịch bản", err)

    def _get_cached_thumb_icon(self, path: str) -> Optional[QIcon]:
        p = Path(path)
        if not path or not p.is_file():
            return None
        try:
            mtime_ns = p.stat().st_mtime_ns
        except OSError:
            return None
        key = (str(p), mtime_ns)
        cached = self._thumb_icon_cache.get(key)
        if cached is not None:
            return cached
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        src_sz = reader.size()
        if src_sz.isValid():
            reader.setScaledSize(src_sz.scaled(QSize(88, 50), Qt.KeepAspectRatio))
        qimg = reader.read()
        if qimg.isNull():
            return None
        icon = QIcon(QPixmap.fromImage(qimg))
        if len(self._thumb_icon_cache) >= 256:
            self._thumb_icon_cache.clear()
        self._thumb_icon_cache[key] = icon
        return icon

    def _update_shot_row_text(self, row: int, shot: StoryboardShot) -> None:
        chars_str = ", ".join(shot.characters) if shot.characters else "(Chưa gắn)"
        cam_item = QTableWidgetItem(f"{shot.camera}\n{chars_str}")
        cam_item.setToolTip(f"Góc máy: {shot.camera}\nNhân vật: {chars_str}")
        cam_item.setFlags(cam_item.flags() & ~Qt.ItemIsEditable)
        self.shot_table.setItem(row, 2, cam_item)

        dlg_text = shot.dialogue or shot.image_prompt or "(Trống)"
        dlg_item = QTableWidgetItem(dlg_text[:90] + ("..." if len(dlg_text) > 90 else ""))
        dlg_item.setToolTip(dlg_text)
        dlg_item.setFlags(dlg_item.flags() & ~Qt.ItemIsEditable)
        self.shot_table.setItem(row, 3, dlg_item)

        dur_item = QTableWidgetItem(f"{shot.duration_seconds}s")
        dur_item.setTextAlignment(Qt.AlignCenter)
        dur_item.setFlags(dur_item.flags() & ~Qt.ItemIsEditable)
        self.shot_table.setItem(row, 4, dur_item)

    def _refresh_shot_table(self) -> None:
        prev_row = self.shot_table.currentRow()
        self.shot_table.setUpdatesEnabled(False)
        self.shot_table.blockSignals(True)
        try:
            self.shot_table.setRowCount(0)
            for shot in self._project.shots:
                row = self.shot_table.rowCount()
                self.shot_table.insertRow(row)
                self._populate_shot_row(row, shot)
        finally:
            self.shot_table.blockSignals(False)
            self.shot_table.setUpdatesEnabled(True)
        if 0 <= prev_row < self.shot_table.rowCount():
            self.shot_table.selectRow(prev_row)
        self._update_shot_stats()

    def _populate_shot_row(self, row: int, shot: StoryboardShot) -> None:
        num_item = QTableWidgetItem(str(shot.index))
        num_item.setTextAlignment(Qt.AlignCenter)
        num_item.setData(Qt.UserRole, shot.id)
        num_item.setFlags(num_item.flags() & ~Qt.ItemIsEditable)
        self.shot_table.setItem(row, 0, num_item)

        thumb_item = QTableWidgetItem()
        icon = self._get_cached_thumb_icon(shot.keyframe_path) if shot.keyframe_path else None
        if icon is not None:
            thumb_item.setIcon(icon)
            thumb_item.setToolTip("Nhấp đúp vào ảnh để xem lớn & phóng to")
        else:
            thumb_item.setText("—")
            thumb_item.setTextAlignment(Qt.AlignCenter)
        thumb_item.setFlags(thumb_item.flags() & ~Qt.ItemIsEditable)
        self.shot_table.setItem(row, 1, thumb_item)

        self._update_shot_row_text(row, shot)

        label, bg_hex, fg_hex = SHOT_STATUS_BADGES.get(
            shot.status, ("Nháp", "#1E293B", "#CBD5E1")
        )
        badge_container = QWidget()
        badge_layout = QHBoxLayout(badge_container)
        badge_layout.setContentsMargins(4, 4, 4, 4)
        badge_layout.setAlignment(Qt.AlignCenter)
        badge_lbl = QLabel(label)
        badge_lbl.setAlignment(Qt.AlignCenter)
        badge_lbl.setStyleSheet(
            f"background-color: {bg_hex}; color: {fg_hex}; "
            "border-radius: 10px; padding: 3px 9px; "
            "font-size: 11px; font-weight: 700;"
        )
        badge_layout.addWidget(badge_lbl)
        self.shot_table.setCellWidget(row, 5, badge_container)

    def _update_shot_stats(self) -> None:
        total = len(self._project.shots)
        with_kf = sum(
            1 for s in self._project.shots if s.keyframe_path and Path(s.keyframe_path).is_file()
        )
        with_vid = sum(
            1
            for s in self._project.shots
            if s.status == "video_done" or (s.video_path and Path(s.video_path).is_file())
        )
        self.stats_pill.setText(f"Cảnh: {total} · Có ảnh: {with_kf} · Xong video: {with_vid}")

    def _current_shot(self) -> Optional[StoryboardShot]:
        row = self.shot_table.currentRow()
        if 0 <= row < len(self._project.shots):
            return self._project.shots[row]
        return None

    def _on_shot_row_changed(self, current_row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        self._flush_inspector_edits()
        if 0 <= current_row < len(self._project.shots):
            self._load_shot_into_inspector(self._project.shots[current_row])
        else:
            self._clear_inspector()

    def _all_keyframe_paths(self) -> list[str]:
        return [
            s.keyframe_path
            for s in self._project.shots
            if s.keyframe_path and Path(s.keyframe_path).is_file()
        ]

    def _on_shot_cell_clicked(self, row: int, col: int) -> None:
        if col == 1 and 0 <= row < len(self._project.shots):
            now = time.monotonic()
            if now - self._last_preview_ts < 0.45:
                return
            shot = self._project.shots[row]
            if shot.keyframe_path and Path(shot.keyframe_path).is_file():
                self._last_preview_ts = now
                ZoomableImageDialog(
                    shot.keyframe_path,
                    title=f"Keyframe Cảnh #{shot.index}",
                    image_paths=self._all_keyframe_paths(),
                    parent=self,
                ).exec()

    def _clear_inspector(self) -> None:
        self._loading_inspector = True
        self._preview_pixmap = None
        self.kf_preview.setPixmap(QPixmap())
        self.kf_preview.setText("Chọn 1 cảnh bên trái để xem và chỉnh sửa chi tiết")
        self.camera_edit.clear()
        self.dur_spin.setValue(4)
        self.trans_combo.setCurrentIndex(0)
        self.shot_chars_edit.clear()
        self.char_variants_edit.clear()
        self.shot_location_combo.setCurrentText("")
        self.speaker_edit.clear()
        self.emotion_edit.clear()
        self.dialogue_edit.clear()
        self.hud_edit.clear()
        self.intro_card_name_edit.clear()
        self.intro_card_title_edit.clear()
        self.img_prompt_edit.clear()
        self.motion_prompt_edit.clear()
        self._loading_inspector = False

    def _load_shot_into_inspector(self, shot: StoryboardShot) -> None:
        self._loading_inspector = True
        self.camera_edit.setText(shot.camera)
        self.camera_edit.setCursorPosition(0)
        self.dur_spin.setValue(max(3, min(15, int(shot.duration_seconds))))
        t_idx = self.trans_combo.findText(shot.transition)
        self.trans_combo.setCurrentIndex(t_idx if t_idx >= 0 else 0)
        self.shot_chars_edit.setText(", ".join(shot.characters))
        var_pairs = [f"{k}={v}" for k, v in (shot.character_variants or {}).items() if k and v]
        self.char_variants_edit.setText(", ".join(var_pairs))
        self.shot_location_combo.setCurrentText(shot.location)
        self.speaker_edit.setText(shot.speaker)
        self.emotion_edit.setText(shot.emotion)
        self.dialogue_edit.setPlainText(shot.dialogue)
        self.hud_edit.setText(shot.hud_text)
        self.intro_card_name_edit.setText(getattr(shot, "intro_card_name", ""))
        self.intro_card_title_edit.setText(getattr(shot, "intro_card_title", ""))
        self.img_prompt_edit.setPlainText(shot.image_prompt)
        self.motion_prompt_edit.setPlainText(shot.motion_prompt)

        if shot.keyframe_path and Path(shot.keyframe_path).is_file():
            pix = QPixmap(shot.keyframe_path)
            if not pix.isNull():
                self._preview_pixmap = pix
                self._update_inspector_pixmap()
            else:
                self._preview_pixmap = None
                self.kf_preview.setPixmap(QPixmap())
                self.kf_preview.setText("Không đọc được ảnh Keyframe")
        else:
            self._preview_pixmap = None
            self.kf_preview.setPixmap(QPixmap())
            self.kf_preview.setText("Chưa có ảnh Keyframe\n(Bấm 'Vẽ Keyframe' hoặc chọn ảnh tay)")
        self._loading_inspector = False

    def _update_inspector_pixmap(self) -> None:
        if self._preview_pixmap is None or self._preview_pixmap.isNull():
            return
        w = max(120, self.kf_preview.width() - 12)
        h = max(90, self.kf_preview.height() - 12)
        scaled = self._preview_pixmap.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.kf_preview.setPixmap(scaled)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_inspector_pixmap()

    def _save_inspector_to_shot(self) -> None:
        if self._loading_inspector:
            return
        self._inspector_save_timer.start()

    def _flush_inspector_edits(self) -> None:
        if self._inspector_save_timer.isActive():
            self._inspector_save_timer.stop()
            self._commit_inspector_to_shot()

    def _commit_inspector_to_shot(self) -> None:
        if self._loading_inspector:
            return
        shot = self._current_shot()
        if shot is None:
            return
        shot.camera = self.camera_edit.text().strip() or "Medium Shot"
        shot.duration_seconds = self.dur_spin.value()
        shot.transition = self.trans_combo.currentText()
        shot.characters = [c.strip() for c in self.shot_chars_edit.text().split(",") if c.strip()]
        parsed_vars: dict[str, str] = {}
        for part in self.char_variants_edit.text().split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() and v.strip():
                    parsed_vars[k.strip()] = v.strip()
        shot.character_variants = parsed_vars
        shot.location = self.shot_location_combo.currentText().strip()
        shot.speaker = self.speaker_edit.text().strip()
        shot.emotion = self.emotion_edit.text().strip()
        shot.dialogue = self.dialogue_edit.toPlainText().strip()
        shot.hud_text = self.hud_edit.text().strip()
        shot.intro_card_name = self.intro_card_name_edit.text().strip()
        shot.intro_card_title = self.intro_card_title_edit.text().strip()
        shot.image_prompt = self.img_prompt_edit.toPlainText().strip()
        shot.motion_prompt = self.motion_prompt_edit.toPlainText().strip()

        row = self.shot_table.currentRow()
        if row >= 0:
            self._update_shot_row_text(row, shot)

    def _add_blank_shot(self) -> None:
        if self._is_busy():
            QMessageBox.information(self, "Đang xử lý", "Vui lòng đợi tác vụ đang chạy hoàn tất hoặc bấm Dừng.")
            return
        self._flush_inspector_edits()
        idx = len(self._project.shots) + 1
        shot = StoryboardShot(
            index=idx,
            camera="Medium Shot",
            duration_seconds=4,
        )
        self._project.shots.append(shot)
        save_project(self._project)
        self._refresh_shot_table()
        self.shot_table.selectRow(idx - 1)
        self._load_shot_into_inspector(shot)
        self._update_summary_label()

    def _delete_selected_shot(self) -> None:
        if self._is_busy():
            QMessageBox.information(self, "Đang xử lý", "Không thể xóa cảnh khi đang vẽ Keyframe hoặc tách kịch bản.")
            return
        self._inspector_save_timer.stop()
        row = self.shot_table.currentRow()
        if row < 0 or row >= len(self._project.shots):
            return
        self._project.shots.pop(row)
        for i, s in enumerate(self._project.shots, start=1):
            s.index = i
        save_project(self._project)
        self._refresh_shot_table()
        if self._project.shots:
            new_row = min(row, len(self._project.shots) - 1)
            self.shot_table.selectRow(new_row)
            self._load_shot_into_inspector(self._project.shots[new_row])
        else:
            self._clear_inspector()
        self._update_summary_label()

    def _pick_manual_keyframe(self) -> None:
        shot = self._current_shot()
        if shot is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Chọn ảnh Keyframe", "", IMAGE_FILTER)
        if not path:
            return
        shot.keyframe_path = path
        if shot.status in ("draft", "error"):
            shot.status = "keyframe_ready"
        save_project(self._project)
        self._load_shot_into_inspector(shot)
        row = self.shot_table.currentRow()
        if row >= 0:
            self._populate_shot_row(row, shot)
        self._update_shot_stats()

    def _zoom_selected_keyframe(self) -> None:
        shot = self._current_shot()
        if shot and shot.keyframe_path and Path(shot.keyframe_path).is_file():
            self._last_preview_ts = time.monotonic()
            ZoomableImageDialog(
                shot.keyframe_path,
                title=f"Keyframe Cảnh #{shot.index}",
                image_paths=self._all_keyframe_paths(),
                parent=self,
            ).exec()

    def _start_keyframe_batch(
        self,
        shots: list[StoryboardShot],
        force_random_seed: bool = False,
    ) -> None:
        if self._kf_worker is not None and self._kf_worker.isRunning():
            return
        if self.config.image_provider == "gemini" and not get_effective_api_key(self.config):
            QMessageBox.warning(
                self, "Chưa có API Key", "Vui lòng nhập Gemini API Key trong tab ⚙ Cài đặt trước."
            )
            return
        if not shots:
            QMessageBox.information(self, "Thông báo", "Không có cảnh nào để vẽ Keyframe.")
            return

        self._flush_inspector_edits()
        save_project(self._project)
        self._kf_target_project_id = self._project.id
        self._kf_batch_errors = []
        self.draw_sel_btn.setEnabled(False)
        self.draw_all_btn.setEnabled(False)
        self.redraw_one_btn.setEnabled(False)
        self.stop_kf_btn.setEnabled(True)
        self._set_project_controls_enabled(False)

        self._kf_worker = _BatchKeyframeWorker(
            config=self.config,
            project_id=self._project.id,
            shots=shots,
            style_preset_id=self._project.style_preset,
            aspect_ratio=self._project.aspect_ratio,
            profiles=load_characters(),
            locations=load_locations(),
            force_random_seed=force_random_seed,
            parent=self,
        )
        self._kf_worker.progress_changed.connect(
            lambda cur, tot, msg: self.draw_all_btn.setText(
                f"⏳ {cur}/{tot} · {msg}" if msg and len(msg) > 8 else f"⏳ Đang vẽ {cur}/{tot}..."
            )
        )
        self._kf_worker.shot_done.connect(self._on_kf_shot_done)
        self._kf_worker.shot_error.connect(self._on_kf_shot_err)
        self._kf_worker.batch_finished.connect(self._on_kf_batch_finished)
        self._kf_worker.start()

    def _draw_selected_keyframe(self) -> None:
        shot = self._current_shot()
        if shot is None:
            QMessageBox.information(self, "Chưa chọn", "Vui lòng chọn 1 cảnh trong bảng bên trái.")
            return
        self._start_keyframe_batch([shot], force_random_seed=True)

    def _draw_all_keyframes(self) -> None:
        if not self._project.shots:
            QMessageBox.information(self, "Chưa có cảnh", "Hãy thêm cảnh hoặc dùng AI tách kịch bản trước.")
            return
        missing = [
            s for s in self._project.shots
            if not s.keyframe_path or not Path(s.keyframe_path).is_file()
        ]
        targets = missing if missing else list(self._project.shots)
        if not missing:
            reply = QMessageBox.question(
                self,
                "Vẽ lại tất cả?",
                "Tất cả cảnh đều đã có ảnh Keyframe. Bạn muốn vẽ lại toàn bộ không?",
            )
            if reply != QMessageBox.Yes:
                return
        self._start_keyframe_batch(targets)

    def _stop_keyframe_batch(self) -> None:
        if self._kf_worker is not None and self._kf_worker.isRunning():
            self._kf_worker.cancel_event.set()
            self.stop_kf_btn.setEnabled(False)

    def _on_kf_shot_done(self, shot_id: str, image_path: str) -> None:
        if self._kf_target_project_id and self._project.id != self._kf_target_project_id:
            return
        for row, shot in enumerate(self._project.shots):
            if shot.id == shot_id:
                shot.keyframe_path = image_path
                if shot.status in ("draft", "error"):
                    shot.status = "keyframe_ready"
                self._populate_shot_row(row, shot)
                if row == self.shot_table.currentRow():
                    self._load_shot_into_inspector(shot)
                break
        save_project(self._project)
        self._update_shot_stats()
        self.project_saved.emit(self._project.id)

    def _on_kf_shot_err(self, shot_id: str, err: str) -> None:
        if self._kf_target_project_id and self._project.id != self._kf_target_project_id:
            return
        idx_label = shot_id
        for row, shot in enumerate(self._project.shots):
            if shot.id == shot_id:
                shot.status = "error"
                idx_label = f"Cảnh #{shot.index} [{shot_id}]"
                self._populate_shot_row(row, shot)
                break
        save_project(self._project)
        self._kf_batch_errors.append(f"• {idx_label}: {err}")

    def _on_kf_batch_finished(self, cancelled: bool) -> None:
        self.draw_sel_btn.setEnabled(True)
        self.draw_all_btn.setEnabled(True)
        self.redraw_one_btn.setEnabled(True)
        self.stop_kf_btn.setEnabled(False)
        self._set_project_controls_enabled(True)
        self.draw_all_btn.setText("🎨 Vẽ TẤT CẢ Keyframe")
        self._update_shot_stats()
        if self._kf_batch_errors:
            preview_errs = "\n".join(self._kf_batch_errors[:8])
            if len(self._kf_batch_errors) > 8:
                preview_errs += f"\n... và {len(self._kf_batch_errors) - 8} lỗi khác."
            QMessageBox.warning(
                self,
                f"Có {len(self._kf_batch_errors)} lỗi khi vẽ Keyframe",
                preview_errs,
            )
            return
        if not cancelled:
            QMessageBox.information(
                self, "Hoàn tất vẽ Keyframe", "Đã vẽ xong các ảnh Keyframe cho bảng phân cảnh."
            )

    def _build_video_task_for_shot(self, shot: StoryboardShot, mark_queued: bool = True) -> VideoTask:
        preset = get_style_preset(self._project.style_preset)
        motion = (shot.motion_prompt or shot.image_prompt or shot.dialogue or "Smooth cinematic motion").strip()
        override_engine = str(self.shot_engine_combo.currentData() or "").strip() if hasattr(self, "shot_engine_combo") else ""
        chosen_engine = override_engine or self.config.engine
        chosen_model = self.config.model
        if chosen_engine == "comfyui_wan":
            chosen_model = self.config.comfyui_wan_model
        elif chosen_engine == "fal_kling":
            chosen_model = self.config.fal_video_model
        elif chosen_engine == "fal_wan":
            chosen_model = "fal-ai/wan-i2v"
        task = VideoTask(
            mode=VideoMode.IMAGE_TO_VIDEO,
            prompt=motion,
            negative_prompt=preset.negative_prompt,
            engine=chosen_engine,
            model=chosen_model,
            aspect_ratio=self._project.aspect_ratio or self.config.default_aspect_ratio,
            duration_seconds=shot.duration_seconds or self.config.default_duration,
            resolution=self._project.resolution or self.config.default_resolution,
            start_image=shot.keyframe_path,
            project_id=self._project.id,
            shot_id=shot.id,
        )
        if mark_queued:
            shot.video_task_id = task.id
            shot.status = "video_queued"
        return task

    def _render_selected_shot(self) -> None:
        self._flush_inspector_edits()
        shot = self._current_shot()
        if shot is None:
            return
        if not shot.keyframe_path or not Path(shot.keyframe_path).is_file():
            QMessageBox.warning(
                self, "Chưa có Keyframe", "Cảnh này chưa có ảnh Keyframe. Hãy vẽ hoặc chọn ảnh trước."
            )
            return
        preview_task = self._build_video_task_for_shot(shot, mark_queued=False)
        creds_ok, _ = validate_engine_credentials(self.config, preview_task.engine)
        task = self._build_video_task_for_shot(shot, mark_queued=creds_ok)
        if creds_ok:
            save_project(self._project)
            self._refresh_shot_table()
        self.enqueue_requested.emit([task], True)

    def _render_all_ready_shots(self) -> None:
        self._flush_inspector_edits()
        ready_shots = [
            s
            for s in self._project.shots
            if s.keyframe_path and Path(s.keyframe_path).is_file()
        ]
        if not ready_shots:
            QMessageBox.warning(
                self,
                "Chưa có ảnh Keyframe",
                "Chưa có cảnh nào có ảnh Keyframe. Hãy bấm '🎨 Vẽ TẤT CẢ Keyframe' trước.",
            )
            return
        sample_task = self._build_video_task_for_shot(ready_shots[0], mark_queued=False)
        creds_ok, _ = validate_engine_credentials(self.config, sample_task.engine)
        tasks = [self._build_video_task_for_shot(s, mark_queued=creds_ok) for s in ready_shots]
        if creds_ok:
            save_project(self._project)
            self._refresh_shot_table()
        self.enqueue_requested.emit(tasks, True)

    def on_shot_video_completed(self, project_id: str, shot_id: str, output_path: str) -> None:
        """Update storyboard shot state when a queued video task finishes."""
        if self._project.id == project_id:
            for row, shot in enumerate(self._project.shots):
                if shot.id == shot_id:
                    shot.video_path = output_path
                    shot.status = "video_done"
                    self._populate_shot_row(row, shot)
                    break
            save_project(self._project)
            self._update_shot_stats()
            return

        proj = load_project(project_id)
        if proj is not None:
            changed = False
            for shot in proj.shots:
                if shot.id == shot_id:
                    shot.video_path = output_path
                    shot.status = "video_done"
                    changed = True
                    break
            if changed:
                save_project(proj)
