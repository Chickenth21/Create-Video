"""Main application window coordinating all panels and TaskQueueManager."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import (
    AppConfig,
    get_effective_api_key,
    load_config,
    validate_engine_credentials,
)
from app.models import TaskStatus
from app.services.task_queue import TaskQueueManager
from app.ui.panels._desktop_utils import open_path_safely
from app.ui.panels.auto_edit_panel import AutoEditPanel
from app.ui.panels.character_sync_panel import CharacterSyncPanel
from app.ui.panels.image_to_video_panel import ImageToVideoPanel
from app.ui.panels.location_sync_panel import LocationSyncPanel
from app.ui.panels.music_remix_panel import MusicRemixPanel
from app.ui.panels.results_panel import ResultsPanel
from app.ui.panels.settings_panel import SettingsPanel
from app.ui.panels.start_end_panel import StartEndPanel
from app.ui.panels.storyboard_panel import StoryboardPanel
from app.ui.panels.text_to_video_panel import TextToVideoPanel
from app.ui.widgets.elided_label import ElidedLabel


def _apply_windows_dark_titlebar(window: QWidget) -> None:
    """Enable native dark title bar on Windows 10/11 when available."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(window.winId())
        dwmapi = ctypes.windll.dwmapi
        value = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE (20 for Win11/Win10 20H1+, 19 for older Win10)
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
            if res == 0:
                break
    except Exception:
        pass


class MainWindow(QMainWindow):
    """Primary desktop window for Gemini Video Studio (AI Short Drama Studio)."""

    def __init__(self, config: Optional[AppConfig] = None, parent=None) -> None:
        super().__init__(parent)
        self.config = config or load_config()
        self.queue_manager = TaskQueueManager(self.config, parent=self)

        self.setWindowTitle("Gemini Video Studio — AI Short Drama Studio")
        self.setMinimumSize(960, 640)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(min(1320, avail.width() - 40), min(840, avail.height() - 40))
        else:
            self.resize(1320, 840)
        _apply_windows_dark_titlebar(self)

        central = QWidget()
        self.setCentralWidget(central)
        shell_layout = QHBoxLayout(central)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        # 1. Left Navigation Sidebar
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(240)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(12, 14, 12, 14)
        side_layout.setSpacing(6)

        brand_box = QFrame()
        brand_box.setObjectName("BrandBox")
        brand_layout = QHBoxLayout(brand_box)
        brand_layout.setContentsMargins(6, 4, 6, 14)
        brand_layout.setSpacing(10)

        brand_icon = QLabel("▶")
        brand_icon.setObjectName("BrandIcon")
        brand_icon.setFixedSize(36, 36)
        brand_icon.setAlignment(Qt.AlignCenter)
        brand_layout.addWidget(brand_icon)

        brand_text = QVBoxLayout()
        brand_text.setSpacing(3)
        brand_title = QLabel("Gemini Studio")
        brand_title.setObjectName("BrandTitle")
        brand_tag = QLabel("AI DRAMA STUDIO")
        brand_tag.setObjectName("BrandTag")
        brand_tag.setFixedWidth(104)
        brand_tag.setAlignment(Qt.AlignCenter)
        brand_text.addWidget(brand_title)
        brand_text.addWidget(brand_tag)
        brand_layout.addLayout(brand_text)
        brand_layout.addStretch()
        side_layout.addWidget(brand_box)

        create_lbl = QLabel("SÁNG TẠO VIDEO")
        create_lbl.setObjectName("NavSectionLabel")
        side_layout.addWidget(create_lbl)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []
        self._page_meta: list[tuple[str, str]] = [
            (
                "Kịch bản & Phân cảnh",
                "AI Đạo diễn tách kịch bản, vẽ Keyframe đồng bộ nhân vật & bối cảnh, đẩy render hàng loạt",
            ),
            (
                "Auto-Edit & Dựng phim",
                "Tạo TTS Tiếng Việt, dựng nháp Animatic, tối ưu Edit Plan JSON, Auto-Ducking BGM & xuất CapCut Draft",
            ),
            (
                "Đổi thể loại Nhạc (Remix)",
                "Phối lại bài hát sang thể loại mới qua Cloud API (Google Lyria / fal.ai / Suno) hoặc Local GPU / FFmpeg",
            ),
            (
                "Văn bản → Video",
                "Biến ý tưởng hoặc danh sách prompt thành video điện ảnh hàng loạt",
            ),
            (
                "Ảnh → Video",
                "Tạo chuyển động mượt mà từ ảnh đơn hoặc hàng loạt nhiều ảnh",
            ),
            (
                "Khung hình đầu / cuối",
                "Nội suy chuyển cảnh liền mạch giữa 2 khung hình keyframe",
            ),
            (
                "Đồng bộ nhân vật",
                "Thiết kế 4 góc nhân vật & giữ nhất quán ngoại hình xuyên suốt nhiều cảnh",
            ),
            (
                "Đồng bộ bối cảnh",
                "Lưu hồ sơ bối cảnh & kiến trúc chuẩn để giữ đồng nhất nền cảnh quay",
            ),
            (
                "Hàng đợi & Kết quả",
                "Theo dõi tiến độ render, nối tiếp cảnh, trích frame cuối và ghép video",
            ),
            (
                "Cài đặt Studio",
                "Cấu hình Gemini API Key, Engine/Model video, ảnh, TTS, nhạc, thư mục xuất và FFmpeg",
            ),
        ]

        nav_items = [
            ("📖  Kịch bản && Phân cảnh", 0),
            ("✂️  Auto-Edit && Dựng phim", 1),
            ("🎵  Đổi thể loại Nhạc", 2),
            ("📝  Văn bản → Video", 3),
            ("🖼  Ảnh → Video", 4),
            ("🎞  Khung đầu / cuối", 5),
            ("🧑  Đồng bộ nhân vật", 6),
            ("🏛  Đồng bộ bối cảnh", 7),
        ]
        for label, idx in nav_items:
            btn = self._make_nav_button(label, idx)
            side_layout.addWidget(btn)

        manage_lbl = QLabel("QUẢN LÝ & HỆ THỐNG")
        manage_lbl.setObjectName("NavSectionLabel")
        side_layout.addWidget(manage_lbl)

        self.results_nav_btn = self._make_nav_button("🎬  Hàng đợi && Kết quả", 8)
        side_layout.addWidget(self.results_nav_btn)

        self.settings_nav_btn = self._make_nav_button("⚙  Cài đặt", 9)
        side_layout.addWidget(self.settings_nav_btn)

        side_layout.addStretch()

        divider = QFrame()
        divider.setObjectName("SidebarDivider")
        side_layout.addWidget(divider)
        side_layout.addSpacing(4)

        self.open_out_btn = QPushButton("📁  Mở thư mục Output")
        self.open_out_btn.setProperty("variant", "soft")
        self.open_out_btn.setCursor(Qt.PointingHandCursor)
        self.open_out_btn.clicked.connect(self._open_output_folder)
        side_layout.addWidget(self.open_out_btn)

        shell_layout.addWidget(sidebar)

        # 2. Right Workspace (Top Studio Bar + Content Stack)
        workspace = QWidget()
        workspace.setObjectName("Workspace")
        ws_layout = QVBoxLayout(workspace)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(0)

        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(20, 12, 20, 12)
        top_layout.setSpacing(12)

        page_col = QVBoxLayout()
        page_col.setSpacing(2)
        self.page_title_lbl = QLabel()
        self.page_title_lbl.setObjectName("PageTitle")
        self.page_subtitle_lbl = ElidedLabel()
        self.page_subtitle_lbl.setObjectName("PageSubtitle")
        page_col.addWidget(self.page_title_lbl)
        page_col.addWidget(self.page_subtitle_lbl)
        top_layout.addLayout(page_col, 1)

        self.engine_badge = QLabel()
        self.engine_badge.setObjectName("EngineBadge")
        top_layout.addWidget(self.engine_badge)

        self.api_badge = QPushButton()
        self.api_badge.setCursor(Qt.PointingHandCursor)
        self.api_badge.setToolTip("Bấm để mở tab Cài đặt API Key")
        self.api_badge.clicked.connect(lambda: self._switch_page(self._settings_page_index))
        top_layout.addWidget(self.api_badge)

        ws_layout.addWidget(top_bar)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(16, 14, 16, 16)
        body_layout.setSpacing(0)

        self.stack = QStackedWidget()
        self.storyboard_panel = StoryboardPanel(self.config)
        self.auto_edit_panel = AutoEditPanel(self.config)
        self.music_remix_panel = MusicRemixPanel(self.config)
        self.text_panel = TextToVideoPanel(self.config)
        self.image_panel = ImageToVideoPanel(self.config)
        self.start_end_panel = StartEndPanel(self.config)
        self.char_panel = CharacterSyncPanel(self.config)
        self.location_panel = LocationSyncPanel(self.config)
        self.results_panel = ResultsPanel(self.config, self.queue_manager)
        self.settings_panel = SettingsPanel(self.config)

        self.stack.addWidget(self.storyboard_panel)
        self.stack.addWidget(self.auto_edit_panel)
        self.stack.addWidget(self.music_remix_panel)
        self.stack.addWidget(self.text_panel)
        self.stack.addWidget(self.image_panel)
        self.stack.addWidget(self.start_end_panel)
        self.stack.addWidget(self.char_panel)
        self.stack.addWidget(self.location_panel)
        self._results_tab_index = self.stack.addWidget(self.results_panel)
        self._settings_page_index = self.stack.addWidget(self.settings_panel)

        body_layout.addWidget(self.stack)
        ws_layout.addWidget(body, 1)
        shell_layout.addWidget(workspace, 1)

        # Connect signals
        self.nav_group.idClicked.connect(self._switch_page)
        for panel in (
            self.storyboard_panel,
            self.text_panel,
            self.image_panel,
            self.start_end_panel,
            self.char_panel,
        ):
            panel.enqueue_requested.connect(self._on_enqueue_requested)

        self.storyboard_panel.characters_updated.connect(self.char_panel.reload_profiles)
        self.storyboard_panel.locations_updated.connect(self.location_panel.reload_profiles)
        self.storyboard_panel.open_characters_requested.connect(
            lambda: self._switch_to_widget(self.char_panel)
        )
        self.storyboard_panel.open_locations_requested.connect(
            lambda: self._switch_to_widget(self.location_panel)
        )
        self.storyboard_panel.open_auto_edit_requested.connect(self._open_auto_edit_for_project)
        self.storyboard_panel.project_saved.connect(self.auto_edit_panel.on_external_project_updated)

        self.char_panel.characters_updated.connect(self.storyboard_panel.refresh_character_hints)
        self.location_panel.locations_updated.connect(self.storyboard_panel.refresh_location_hints)
        self.music_remix_panel.send_bgm_to_auto_edit.connect(self._on_send_bgm_to_auto_edit)
        self.queue_manager.shot_video_completed.connect(self._on_shot_video_completed)

        self.results_panel.send_frame_requested.connect(self._on_send_frame_requested)
        self.settings_panel.settings_saved.connect(self._on_settings_saved)
        self.queue_manager.tasks_changed.connect(self._update_results_tab_badge)
        self.queue_manager.task_updated.connect(lambda _tid: self._update_results_tab_badge())

        self._switch_page(0)
        self._refresh_header_badges()
        self._update_results_tab_badge()

    def _make_nav_button(self, text: str, index: int) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName("NavButton")
        btn.setCheckable(True)
        btn.setCursor(Qt.PointingHandCursor)
        self.nav_group.addButton(btn, index)
        self._nav_buttons.append(btn)
        return btn

    def _switch_page(self, index: int) -> None:
        if index < 0 or index >= self.stack.count():
            return
        self.stack.setCurrentIndex(index)
        btn = self.nav_group.button(index)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        if 0 <= index < len(self._page_meta):
            title, subtitle = self._page_meta[index]
            self.page_title_lbl.setText(title)
            self.page_subtitle_lbl.setText(subtitle)

    def _switch_to_widget(self, widget: QWidget) -> None:
        idx = self.stack.indexOf(widget)
        if idx >= 0:
            self._switch_page(idx)

    def _on_enqueue_requested(self, tasks: list, auto_start: bool) -> None:
        if auto_start and tasks:
            seen_engines: set[str] = set()
            for t in tasks:
                eng = (getattr(t, "engine", "") or self.config.engine or "interactions").strip()
                if eng in seen_engines:
                    continue
                seen_engines.add(eng)
                ok, err_msg = validate_engine_credentials(self.config, eng)
                if not ok:
                    QMessageBox.warning(
                        self,
                        "Thiếu cấu hình Engine Video",
                        f"{err_msg}\n\nVui lòng kiểm tra tab ⚙ Cài đặt trước khi chạy.",
                    )
                    self._switch_to_widget(self.settings_panel)
                    return

        self.queue_manager.add_tasks(tasks, auto_start=auto_start)
        self._switch_page(self._results_tab_index)

    def _on_send_frame_requested(self, image_path: str, target: str) -> None:
        if target == "start_end":
            self.start_end_panel.set_start_image(image_path)
            self._switch_to_widget(self.start_end_panel)
        elif target == "image_to_video":
            self.image_panel.set_single_image(image_path)
            self._switch_to_widget(self.image_panel)

    def _on_settings_saved(self, new_config: AppConfig) -> None:
        self.config = new_config
        self.queue_manager.update_config(new_config)
        self.storyboard_panel.update_config(new_config)
        self.auto_edit_panel.update_config(new_config)
        self.music_remix_panel.update_config(new_config)
        self.text_panel.update_config(new_config)
        self.image_panel.update_config(new_config)
        self.start_end_panel.update_config(new_config)
        self.char_panel.update_config(new_config)
        self.location_panel.update_config(new_config)
        self.results_panel.update_config(new_config)
        self._refresh_header_badges()

    def _open_auto_edit_for_project(self, project_id: str) -> None:
        self.auto_edit_panel.refresh_projects(select_project_id=project_id)
        self._switch_to_widget(self.auto_edit_panel)

    def _on_send_bgm_to_auto_edit(self, audio_path: str) -> None:
        self.auto_edit_panel.set_bgm_path(audio_path)
        self._switch_to_widget(self.auto_edit_panel)

    def _on_shot_video_completed(self, project_id: str, shot_id: str, output_path: str) -> None:
        self.storyboard_panel.on_shot_video_completed(project_id, shot_id, output_path)
        self.auto_edit_panel.on_external_project_updated(project_id)

    def _refresh_header_badges(self) -> None:
        engine_names = {
            "interactions": "Gemini Interactions",
            "veo": "Veo",
            "comfyui_wan": "ComfyUI Wan 2.1/2.2",
            "fal_kling": "fal.ai Kling",
            "fal_wan": "fal.ai Wan",
            "fal": "fal.ai Video",
        }
        engine_label = engine_names.get(self.config.engine, self.config.engine or "Interactions")
        img_labels = {
            "pollinations_free": f"Pollinations Free ({self.config.pollinations_model})",
            "comfyui_free": f"ComfyUI Local ({self.config.comfyui_checkpoint or 'Auto'})",
            "aihorde_free": "AI Horde Free",
            "auto": "Auto (Gemini -> Free)",
            "gemini": f"Gemini ({self.config.image_model})",
        }
        img_label = img_labels.get(self.config.image_provider, self.config.image_provider)
        self.engine_badge.setText(f"{engine_label} · Ảnh: {img_label}")
        self.engine_badge.setToolTip(
            f"Video Engine: {engine_label} | Model: {self.config.model}\n"
            f"Image Provider: {img_label}"
        )

        ok, _err = validate_engine_credentials(self.config, self.config.engine)
        if ok:
            self.api_badge.setText(f"✅ {engine_label}: Sẵn sàng")
            self.api_badge.setObjectName("StatusBadgeOk")
        else:
            self.api_badge.setText(f"⚠️ Chưa cấu hình {engine_label}")
            self.api_badge.setObjectName("StatusBadgeWarn")
        self.api_badge.style().unpolish(self.api_badge)
        self.api_badge.style().polish(self.api_badge)

    def _update_results_tab_badge(self) -> None:
        tasks = self.queue_manager.list_tasks_snapshot()
        total = len(tasks)
        active = sum(
            1
            for t in tasks
            if t.status in (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.DOWNLOADING)
        )
        if active > 0:
            title = f"🎬  Hàng đợi && Kết quả ({active}/{total})"
        elif total > 0:
            title = f"🎬  Hàng đợi && Kết quả ({total})"
        else:
            title = "🎬  Hàng đợi && Kết quả"
        self.results_nav_btn.setText(title)

    def _open_output_folder(self) -> None:
        out_dir = Path(self.config.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        open_path_safely(self, out_dir, title="Không thể mở thư mục Output")

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.queue_manager.is_running():
            reply = QMessageBox.question(
                self,
                "Đang có tác vụ chạy",
                "Đang có video được tạo. Bạn có chắc muốn dừng và thoát ứng dụng?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return
        try:
            self.storyboard_panel._flush_inspector_edits()
        except Exception:
            pass
        self.storyboard_panel.stop_workers()
        self.auto_edit_panel.stop_workers()
        self.music_remix_panel.stop_workers()
        self.char_panel.stop_workers()
        self.location_panel.stop_workers()
        self.settings_panel.stop_workers()
        self.results_panel.stop_workers()
        self.text_panel.stop_workers()
        self.queue_manager.shutdown()
        event.accept()
