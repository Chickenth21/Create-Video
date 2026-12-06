"""Character Sync panel for maintaining consistent characters and 4-angle sheets."""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, QThread, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.config import ASSETS_DIR, AppConfig, get_effective_api_key
from app.models import CharacterProfile, VideoMode, VideoTask, load_characters, save_characters
from app.providers.base import DEFAULT_VIETNAMESE_VOICES, STYLE_PRESETS
from app.providers.free_image_provider import create_image_provider
from app.ui.panels.zoomable_image_dialog import ZoomableImageDialog
from app.ui.widgets.elided_label import ElidedLabel
from app.ui.widgets.flow_layout import FlowLayout
from app.ui.widgets.image_drop_box import IMAGE_FILTER
from app.ui.widgets.video_options_bar import VideoOptionsBar


class _CharacterSheetWorker(QThread):
    """Background worker generating 4 consistent character turnaround views."""

    progress_changed = Signal(str)
    finished_ok = Signal(str, list)  # profile_id, image_paths
    finished_err = Signal(str)

    def __init__(
        self,
        config: AppConfig,
        profile_id: str,
        name: str,
        description: str,
        style_preset_id: str,
        output_dir: Path,
        base_image: Optional[str],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._profile_id = profile_id
        self._name = name
        self._description = description
        self._style_preset_id = style_preset_id
        self._output_dir = output_dir
        self._base_image = base_image
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            provider = create_image_provider(self._config)
            paths = provider.generate_character_views(
                character_name=self._name,
                description=self._description,
                style_preset_id=self._style_preset_id,
                output_dir=self._output_dir,
                base_image=self._base_image,
                on_progress=self.progress_changed.emit,
                cancel_event=self.cancel_event,
            )
            self.finished_ok.emit(self._profile_id, paths)
        except Exception as exc:
            self.finished_err.emit(str(exc))


class CharacterSyncPanel(QWidget):
    """Tab for saving character profiles, 4-angle sheets, and consistent multi-scene videos."""

    enqueue_requested = Signal(list, bool)
    characters_updated = Signal()

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.profiles: list[CharacterProfile] = load_characters()
        self._current_profile_id: Optional[str] = None
        self._active_checkboxes: dict[str, QCheckBox] = {}
        self._sheet_worker: Optional[_CharacterSheetWorker] = None
        self._last_preview_ts: float = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        content = QWidget()
        content.setMinimumHeight(695)
        body_layout = QVBoxLayout(content)
        body_layout.setContentsMargins(0, 0, 4, 4)
        body_layout.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(8)
        splitter.setChildrenCollapsible(False)
        profiles_pane = self._build_profiles_pane()
        profiles_pane.setMinimumWidth(240)
        scenes_pane = self._build_scenes_pane()
        scenes_pane.setMinimumWidth(240)
        splitter.addWidget(profiles_pane)
        splitter.addWidget(scenes_pane)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([410, 460])
        body_layout.addWidget(splitter, 1)

        self.options_bar = VideoOptionsBar(self.config)
        body_layout.addWidget(self.options_bar)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        action_bar = QFrame()
        action_bar.setObjectName("ActionBar")
        action_row = QHBoxLayout(action_bar)
        action_row.setContentsMargins(14, 10, 14, 10)
        action_row.setSpacing(10)

        hint = ElidedLabel("Hồ sơ nhân vật lưu tại data/characters.json · Bấm vào ảnh để xem lớn & phóng to")
        hint.setObjectName("MutedLabel")
        action_row.addWidget(hint, 1)

        self.add_queue_btn = QPushButton("➕ Tạo hàng loạt cảnh")
        self.add_queue_btn.setProperty("variant", "primary")
        self.add_queue_btn.setCursor(Qt.PointingHandCursor)
        self.add_queue_btn.clicked.connect(lambda: self._submit(auto_start=False))

        self.run_now_btn = QPushButton("🚀 Tạo && Chạy ngay")
        self.run_now_btn.setProperty("variant", "success")
        self.run_now_btn.setCursor(Qt.PointingHandCursor)
        self.run_now_btn.clicked.connect(lambda: self._submit(auto_start=True))

        action_row.addWidget(self.add_queue_btn)
        action_row.addWidget(self.run_now_btn)
        root.addWidget(action_bar)

        self._refresh_profile_list()

    def _build_profiles_pane(self) -> QWidget:
        box = QGroupBox("1. Hồ sơ Nhân vật && Thiết kế 4 góc")
        layout = QVBoxLayout(box)
        layout.setSpacing(7)

        top_row_widget = QWidget()
        top_row_widget.setFixedHeight(86)
        top_row = QHBoxLayout(top_row_widget)
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)
        self.profile_list = QListWidget()
        self.profile_list.setFixedHeight(86)
        self.profile_list.setSpacing(2)
        self.profile_list.currentRowChanged.connect(self._on_profile_selected)
        top_row.addWidget(self.profile_list, 1)

        list_btns = QVBoxLayout()
        list_btns.setContentsMargins(0, 0, 0, 0)
        list_btns.setSpacing(6)
        self.new_profile_btn = QPushButton("➕ Mới")
        self.new_profile_btn.setMinimumHeight(32)
        self.new_profile_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.new_profile_btn.setCursor(Qt.PointingHandCursor)
        self.new_profile_btn.clicked.connect(self._new_profile)
        self.del_profile_btn = QPushButton("🗑 Xóa")
        self.del_profile_btn.setProperty("variant", "danger")
        self.del_profile_btn.setMinimumHeight(32)
        self.del_profile_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.del_profile_btn.setCursor(Qt.PointingHandCursor)
        self.del_profile_btn.clicked.connect(self._delete_profile)
        list_btns.addWidget(self.new_profile_btn)
        list_btns.addWidget(self.del_profile_btn)
        list_btns.addStretch()
        top_row.addLayout(list_btns)
        layout.addWidget(top_row_widget)

        layout.addWidget(QLabel("Tên nhân vật:"))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Ví dụ: Tô Minh, Tinh linh Hệ thống...")
        layout.addWidget(self.name_edit)

        meta_row_widget = QWidget()
        meta_row_widget.setFixedHeight(36)
        meta_row = QHBoxLayout(meta_row_widget)
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)
        self.style_combo = QComboBox()
        self.style_combo.setMinimumHeight(34)
        self.style_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.style_combo.setMinimumContentsLength(8)
        for pid, preset in STYLE_PRESETS.items():
            self.style_combo.addItem(preset.name_vi, pid)

        self.voice_combo = QComboBox()
        self.voice_combo.setMinimumHeight(34)
        self.voice_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.voice_combo.setMinimumContentsLength(8)
        for label, vid in DEFAULT_VIETNAMESE_VOICES:
            self.voice_combo.addItem(label, vid)

        meta_row.addWidget(self.style_combo, 1)
        meta_row.addWidget(self.voice_combo, 1)
        layout.addWidget(meta_row_widget)

        layout.addWidget(QLabel("Mô tả ngoại hình cố định (tiếng Anh hoặc Việt):"))
        self.desc_edit = QPlainTextEdit()
        self.desc_edit.setFixedHeight(66)
        self.desc_edit.setPlaceholderText(
            "Ví dụ: Tall young East Asian man, sharp jawline, messy black hair with caramel highlights, "
            "double silver hoop earrings on left ear, black armored jacket with silver embroidery"
        )
        layout.addWidget(self.desc_edit)

        ref_header_wrap = QWidget()
        ref_header = FlowLayout(ref_header_wrap, margin=0, h_spacing=6, v_spacing=4)
        ref_lbl = QLabel("Ảnh tham chiếu (≤ 6):")
        ref_lbl.setMinimumHeight(26)
        ref_header.addWidget(ref_lbl)

        self.gen_sheet_btn = QPushButton("✨ Tạo 4 góc (AI)")
        self.gen_sheet_btn.setProperty("compact", True)
        self.gen_sheet_btn.setProperty("variant", "soft")
        self.gen_sheet_btn.setToolTip("Dùng Gemini Image tự vẽ 4 góc (Chính diện, 3/4, Toàn thân, Biểu cảm)")
        self.gen_sheet_btn.setCursor(Qt.PointingHandCursor)
        self.gen_sheet_btn.clicked.connect(self._generate_4_views)

        self.stop_sheet_btn = QPushButton("⏹ Dừng")
        self.stop_sheet_btn.setProperty("compact", True)
        self.stop_sheet_btn.setProperty("variant", "danger")
        self.stop_sheet_btn.setEnabled(False)
        self.stop_sheet_btn.setCursor(Qt.PointingHandCursor)
        self.stop_sheet_btn.clicked.connect(self.stop_workers)

        self.add_ref_btn = QPushButton("➕ Thêm")
        self.add_ref_btn.setProperty("compact", True)
        self.add_ref_btn.setCursor(Qt.PointingHandCursor)
        self.add_ref_btn.clicked.connect(self._add_ref_images)
        self.rm_ref_btn = QPushButton("✕ Xóa")
        self.rm_ref_btn.setProperty("compact", True)
        self.rm_ref_btn.setCursor(Qt.PointingHandCursor)
        self.rm_ref_btn.clicked.connect(self._remove_ref_image)

        self.zoom_ref_btn = QPushButton("🔍 Xem lớn")
        self.zoom_ref_btn.setProperty("compact", True)
        self.zoom_ref_btn.setCursor(Qt.PointingHandCursor)
        self.zoom_ref_btn.clicked.connect(self._zoom_selected_or_first_ref)

        ref_header.addWidget(self.gen_sheet_btn)
        ref_header.addWidget(self.stop_sheet_btn)
        ref_header.addWidget(self.zoom_ref_btn)
        ref_header.addWidget(self.add_ref_btn)
        ref_header.addWidget(self.rm_ref_btn)
        layout.addWidget(ref_header_wrap)

        self.ref_list = QListWidget()
        self.ref_list.setIconSize(QSize(84, 84))
        self.ref_list.setSpacing(4)
        self.ref_list.setMinimumHeight(115)
        self.ref_list.itemDoubleClicked.connect(self._preview_ref_item)
        layout.addWidget(self.ref_list, 1)

        self.save_profile_btn = QPushButton("💾 Lưu hồ sơ nhân vật")
        self.save_profile_btn.setProperty("variant", "primary")
        self.save_profile_btn.setCursor(Qt.PointingHandCursor)
        self.save_profile_btn.clicked.connect(self._save_profile)
        layout.addWidget(self.save_profile_btn)
        return box

    def _build_scenes_pane(self) -> QWidget:
        box = QGroupBox("2. Kịch bản nhiều cảnh đồng bộ nhân vật")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        layout.addWidget(QLabel("Chọn nhân vật xuất hiện trong các cảnh:"))
        self.active_chars_container = QWidget()
        self.active_chars_layout = FlowLayout(
            self.active_chars_container, margin=0, h_spacing=12, v_spacing=6
        )
        layout.addWidget(self.active_chars_container)

        scene_bar = QHBoxLayout()
        scene_bar.setSpacing(6)
        scene_bar.addWidget(QLabel("Kịch bản (mỗi dòng 1 cảnh):"))
        scene_bar.addStretch()
        self.import_scenes_btn = QPushButton("📂 Nhập .txt")
        self.import_scenes_btn.setProperty("compact", True)
        self.import_scenes_btn.setCursor(Qt.PointingHandCursor)
        self.import_scenes_btn.clicked.connect(self._import_scenes)
        scene_bar.addWidget(self.import_scenes_btn)
        layout.addLayout(scene_bar)

        self.scenes_edit = QPlainTextEdit()
        self.scenes_edit.setPlaceholderText(
            "Mỗi dòng là 1 cảnh, hệ thống sẽ tự gắn mô tả & ảnh nhân vật đã chọn.\n"
            "Ví dụ:\n"
            "[Tô Minh] standing in a futuristic martial academy courtyard, dramatic daylight\n"
            "[Tô Minh] & [Tinh linh] hovering beside glowing golden system hologram cards in living room\n"
            "[Tô Minh] extreme close-up, eyes glowing with golden lightning energy"
        )
        layout.addWidget(self.scenes_edit, 1)

        self.scene_hint = QLabel(
            "Mẹo: Dùng tab '📖 Kịch bản & Phân cảnh' nếu muốn AI tự chia cảnh + vẽ Keyframe trước rồi mới render video."
        )
        self.scene_hint.setObjectName("MutedLabel")
        self.scene_hint.setWordWrap(True)
        layout.addWidget(self.scene_hint)
        return box

    def update_config(self, config: AppConfig) -> None:
        """Refresh active configuration."""
        self.config = config
        self.options_bar.apply_defaults(config)

    def reload_profiles(self) -> None:
        """Reload character profiles from disk and refresh UI lists."""
        self.profiles = load_characters()
        if self._current_profile_id and not any(p.id == self._current_profile_id for p in self.profiles):
            self._current_profile_id = None
        self._refresh_profile_list()
        if self._current_profile_id:
            for idx, prof in enumerate(self.profiles):
                if prof.id == self._current_profile_id:
                    self._on_profile_selected(idx)
                    break

    def stop_workers(self) -> None:
        """Cancel any active 4-angle sheet generation thread."""
        if self._sheet_worker is not None and self._sheet_worker.isRunning():
            self._sheet_worker.cancel_event.set()
            self._sheet_worker.wait(2000)
        self.stop_sheet_btn.setEnabled(False)

    def _set_profile_nav_enabled(self, enabled: bool) -> None:
        self.profile_list.setEnabled(enabled)
        self.new_profile_btn.setEnabled(enabled)
        self.del_profile_btn.setEnabled(enabled)

    def _refresh_profile_list(self) -> None:
        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        sel_idx = -1
        for idx, prof in enumerate(self.profiles):
            item = QListWidgetItem(f"{prof.name} ({len(prof.image_paths)} ảnh)")
            item.setData(Qt.UserRole, prof.id)
            self.profile_list.addItem(item)
            if self._current_profile_id and prof.id == self._current_profile_id:
                sel_idx = idx
        if sel_idx >= 0:
            self.profile_list.setCurrentRow(sel_idx)
        elif self.profiles and self._current_profile_id is None:
            self.profile_list.setCurrentRow(0)
        self.profile_list.blockSignals(False)

        while self.active_chars_layout.count():
            child = self.active_chars_layout.takeAt(0)
            w = child.widget() if child else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._active_checkboxes.clear()

        if not self.profiles:
            lbl = QLabel("Chưa có nhân vật nào — hãy tạo ở cột bên trái.")
            lbl.setObjectName("MutedLabel")
            self.active_chars_layout.addWidget(lbl)
        else:
            for prof in self.profiles:
                cb = QCheckBox(prof.name)
                cb.setChecked(True)
                self._active_checkboxes[prof.id] = cb
                self.active_chars_layout.addWidget(cb)

        self.active_chars_container.updateGeometry()

        if self.profiles and self._current_profile_id is None:
            self._on_profile_selected(0)

    def _on_profile_selected(self, row: int) -> None:
        if row < 0 or row >= len(self.profiles):
            return
        prof = self.profiles[row]
        self._current_profile_id = prof.id
        self.name_edit.setText(prof.name)
        self.desc_edit.setPlainText(prof.description)

        st_idx = self.style_combo.findData(prof.style_preset)
        self.style_combo.setCurrentIndex(st_idx if st_idx >= 0 else 0)

        v_idx = self.voice_combo.findData(prof.voice_id)
        self.voice_combo.setCurrentIndex(v_idx if v_idx >= 0 else 0)

        self.ref_list.clear()
        for path in prof.image_paths:
            self._add_ref_item(path)

    def _new_profile(self) -> None:
        self._current_profile_id = None
        self.profile_list.clearSelection()
        self.name_edit.clear()
        self.desc_edit.clear()
        self.style_combo.setCurrentIndex(0)
        self.voice_combo.setCurrentIndex(0)
        self.ref_list.clear()
        self.name_edit.setFocus()

    def _delete_profile(self) -> None:
        row = self.profile_list.currentRow()
        if row < 0 or row >= len(self.profiles):
            return
        prof = self.profiles[row]
        reply = QMessageBox.question(
            self, "Xác nhận", f"Xóa hồ sơ nhân vật '{prof.name}'?"
        )
        if reply != QMessageBox.Yes:
            return
        self.profiles.pop(row)
        save_characters(self.profiles)
        self._current_profile_id = None
        self._new_profile()
        self._refresh_profile_list()
        self.characters_updated.emit()

    def _add_ref_item(self, path: str) -> None:
        item = QListWidgetItem(Path(path).name)
        item.setData(Qt.UserRole, path)
        item.setToolTip(f"{path}\n(Nhấp đúp vào ảnh để xem lớn & phóng to)")
        pix = QPixmap(path)
        if not pix.isNull():
            item.setIcon(QIcon(pix.scaled(84, 84, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        self.ref_list.addItem(item)

    def _all_ref_paths(self) -> list[str]:
        return [
            str(self.ref_list.item(i).data(Qt.UserRole) or "")
            for i in range(self.ref_list.count())
            if self.ref_list.item(i).data(Qt.UserRole)
        ]

    def _preview_ref_item(self, item: QListWidgetItem) -> None:
        now = time.monotonic()
        if now - self._last_preview_ts < 0.45:
            return
        path = str(item.data(Qt.UserRole) or "")
        if path and Path(path).is_file():
            self._last_preview_ts = now
            dlg = ZoomableImageDialog(
                path,
                title="Ảnh tham chiếu nhân vật",
                image_paths=self._all_ref_paths(),
                parent=self,
            )
            dlg.exec()

    def _zoom_selected_or_first_ref(self) -> None:
        items = self.ref_list.selectedItems()
        item = items[0] if items else (self.ref_list.item(0) if self.ref_list.count() > 0 else None)
        if item is not None:
            self._last_preview_ts = 0.0
            self._preview_ref_item(item)

    def _add_ref_images(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Chọn ảnh tham chiếu nhân vật", "", IMAGE_FILTER
        )
        existing = {
            self.ref_list.item(i).data(Qt.UserRole) for i in range(self.ref_list.count())
        }
        for f in files:
            if self.ref_list.count() >= 6:
                QMessageBox.information(self, "Giới hạn", "Tối đa 6 ảnh tham chiếu cho mỗi nhân vật.")
                break
            if f not in existing and Path(f).is_file():
                self._add_ref_item(f)
                existing.add(f)

    def _remove_ref_image(self) -> None:
        for item in self.ref_list.selectedItems():
            self.ref_list.takeItem(self.ref_list.row(item))

    def _save_profile_silent(self, warn_duplicate: bool = False) -> Optional[CharacterProfile]:
        name = self.name_edit.text().strip()
        if not name:
            return None
        norm_name = name.casefold()
        for existing in self.profiles:
            if existing.id != self._current_profile_id and existing.name.strip().casefold() == norm_name:
                if warn_duplicate:
                    QMessageBox.warning(
                        self,
                        "Trùng tên nhân vật",
                        f"Đã có hồ sơ nhân vật mang tên '{existing.name}'. Vui lòng chọn tên khác.",
                    )
                return None
        desc = self.desc_edit.toPlainText().strip()
        style_id = str(self.style_combo.currentData() or "donghua_3d")
        voice_id = str(self.voice_combo.currentData() or "vi-VN-NamMinhNeural")
        images = [
            str(self.ref_list.item(i).data(Qt.UserRole))
            for i in range(self.ref_list.count())
        ]

        target: Optional[CharacterProfile] = None
        if self._current_profile_id:
            for prof in self.profiles:
                if prof.id == self._current_profile_id:
                    prof.name = name
                    prof.description = desc
                    prof.style_preset = style_id
                    prof.voice_id = voice_id
                    prof.image_paths = images
                    target = prof
                    break

        if target is None:
            target = CharacterProfile(
                name=name,
                description=desc,
                image_paths=images,
                style_preset=style_id,
                voice_id=voice_id,
            )
            self.profiles.append(target)
            self._current_profile_id = target.id

        save_characters(self.profiles)
        self._refresh_profile_list()
        self.characters_updated.emit()
        return target

    def _save_profile(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Thiếu tên", "Vui lòng nhập tên nhân vật.")
            return
        prof = self._save_profile_silent(warn_duplicate=True)
        if prof is not None:
            QMessageBox.information(self, "Đã lưu", f"Đã lưu hồ sơ nhân vật '{prof.name}'.")

    def _generate_4_views(self) -> None:
        if self._sheet_worker is not None and self._sheet_worker.isRunning():
            return
        if self.config.image_provider == "gemini" and not get_effective_api_key(self.config):
            QMessageBox.warning(
                self, "Chưa có API Key", "Vui lòng nhập Gemini API Key trong tab ⚙ Cài đặt trước."
            )
            return

        name = self.name_edit.text().strip()
        desc = self.desc_edit.toPlainText().strip()
        if not name or not desc:
            QMessageBox.warning(
                self,
                "Thiếu thông tin",
                "Vui lòng nhập Tên nhân vật và Mô tả ngoại hình cố định trước khi tạo 4 góc.",
            )
            return

        prof = self._save_profile_silent(warn_duplicate=True)
        if prof is None:
            return
        pid = prof.id
        style_id = str(self.style_combo.currentData() or "donghua_3d")
        base_image = (
            str(self.ref_list.item(0).data(Qt.UserRole))
            if self.ref_list.count() > 0
            else None
        )
        out_dir = ASSETS_DIR / "characters" / pid

        self.gen_sheet_btn.setEnabled(False)
        self.gen_sheet_btn.setText("⏳ Đang tạo 4 góc...")
        self.stop_sheet_btn.setEnabled(True)
        self._set_profile_nav_enabled(False)

        self._sheet_worker = _CharacterSheetWorker(
            config=self.config,
            profile_id=pid,
            name=name,
            description=desc,
            style_preset_id=style_id,
            output_dir=out_dir,
            base_image=base_image,
            parent=self,
        )
        self._sheet_worker.progress_changed.connect(
            lambda msg: self.gen_sheet_btn.setText(f"⏳ {msg}")
        )
        self._sheet_worker.finished_ok.connect(self._on_sheet_ok)
        self._sheet_worker.finished_err.connect(self._on_sheet_err)
        self._sheet_worker.start()

    def _on_sheet_ok(self, profile_id: str, paths: list[str]) -> None:
        self.gen_sheet_btn.setEnabled(True)
        self.gen_sheet_btn.setText("✨ Tạo 4 góc (AI)")
        self.stop_sheet_btn.setEnabled(False)
        self._set_profile_nav_enabled(True)

        target_prof = next((p for p in self.profiles if p.id == profile_id), None)
        if target_prof is None:
            return

        existing_paths = list(target_prof.image_paths)
        for p in paths:
            if p not in existing_paths and Path(p).is_file():
                if len(existing_paths) >= 6:
                    break
                existing_paths.append(p)
        target_prof.image_paths = existing_paths
        save_characters(self.profiles)
        self._refresh_profile_list()
        if self._current_profile_id == profile_id:
            self.ref_list.clear()
            for p in target_prof.image_paths:
                self._add_ref_item(p)
        self.characters_updated.emit()
        QMessageBox.information(
            self,
            "Hoàn tất Character Sheet",
            f"Đã tạo xong {len(paths)} góc tham chiếu đồng bộ cho '{target_prof.name}' và tự động lưu hồ sơ!",
        )

    def _on_sheet_err(self, err: str) -> None:
        self.gen_sheet_btn.setEnabled(True)
        self.gen_sheet_btn.setText("✨ Tạo 4 góc (AI)")
        self.stop_sheet_btn.setEnabled(False)
        self._set_profile_nav_enabled(True)
        QMessageBox.warning(self, "Lỗi tạo 4 góc nhân vật", err)

    def _import_scenes(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Nhập kịch bản", "", "Text (*.txt);;Tất cả (*.*)"
        )
        if not file_path:
            return
        content = Path(file_path).read_text(encoding="utf-8-sig")
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        if lines:
            self.scenes_edit.setPlainText("\n".join(lines))

    def _submit(self, auto_start: bool) -> None:
        scenes = [ln.strip() for ln in self.scenes_edit.toPlainText().splitlines() if ln.strip()]
        if not scenes:
            QMessageBox.warning(self, "Thiếu kịch bản", "Vui lòng nhập ít nhất 1 dòng mô tả cảnh.")
            return

        selected_profiles = [
            prof
            for prof in self.profiles
            if prof.id in self._active_checkboxes and self._active_checkboxes[prof.id].isChecked()
        ]
        if not selected_profiles:
            QMessageBox.warning(
                self,
                "Chưa chọn nhân vật",
                "Vui lòng tạo và tích chọn ít nhất 1 nhân vật để đồng bộ.",
            )
            return

        ref_images: list[str] = []
        char_descriptions: list[str] = []
        for prof in selected_profiles:
            if prof.description.strip():
                char_descriptions.append(f"{prof.name}: {prof.description.strip()}")
            for img in prof.image_paths:
                if img and Path(img).is_file() and img not in ref_images:
                    ref_images.append(img)

        max_refs = 3 if self.config.engine == "veo" else 6
        ref_images = ref_images[:max_refs]
        char_prefix = (
            "Characters: " + "; ".join(char_descriptions) + ". "
            if char_descriptions
            else ""
        )

        opts = self.options_bar.get_values()
        tasks = [
            VideoTask(
                mode=VideoMode.CHARACTER_SYNC,
                prompt=f"{char_prefix}Scene action: {scene}",
                negative_prompt=opts["negative_prompt"],
                engine=self.config.engine,
                model=self.config.model,
                aspect_ratio=opts["aspect_ratio"],
                duration_seconds=opts["duration_seconds"],
                resolution=opts["resolution"],
                reference_images=list(ref_images),
            )
            for scene in scenes
        ]
        self.enqueue_requested.emit(tasks, auto_start)
