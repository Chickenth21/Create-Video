"""Location Sync panel for maintaining consistent background environments across scenes."""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, QThread, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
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
from app.models import LocationProfile, load_locations, save_locations
from app.providers.base import STYLE_PRESETS
from app.providers.free_image_provider import create_image_provider
from app.ui.panels.zoomable_image_dialog import ZoomableImageDialog
from app.ui.widgets.elided_label import ElidedLabel
from app.ui.widgets.flow_layout import FlowLayout
from app.ui.widgets.image_drop_box import IMAGE_FILTER


class _LocationSheetWorker(QThread):
    """Background worker generating 2 consistent 16:9 location reference views."""

    progress_changed = Signal(str)
    finished_ok = Signal(str, list)  # location_id, image_paths
    finished_err = Signal(str)

    def __init__(
        self,
        config: AppConfig,
        location_id: str,
        name: str,
        description: str,
        style_preset_id: str,
        output_dir: Path,
        base_image: Optional[str],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._location_id = location_id
        self._name = name
        self._description = description
        self._style_preset_id = style_preset_id
        self._output_dir = output_dir
        self._base_image = base_image
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            provider = create_image_provider(self._config)
            paths = provider.generate_location_views(
                location_name=self._name,
                description=self._description,
                style_preset_id=self._style_preset_id,
                output_dir=self._output_dir,
                base_image=self._base_image,
                on_progress=self.progress_changed.emit,
                cancel_event=self.cancel_event,
            )
            self.finished_ok.emit(self._location_id, paths)
        except Exception as exc:
            self.finished_err.emit(str(exc))


class LocationSyncPanel(QWidget):
    """Tab for managing saved Location/Setting profiles and consistent set reference images."""

    locations_updated = Signal()

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.profiles: list[LocationProfile] = load_locations()
        self._current_profile_id: Optional[str] = None
        self._sheet_worker: Optional[_LocationSheetWorker] = None
        self._last_preview_ts: float = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(8)
        splitter.setChildrenCollapsible(False)

        left_pane = self._build_form_pane()
        left_pane.setMinimumWidth(260)
        right_pane = self._build_gallery_pane()
        right_pane.setMinimumWidth(260)

        splitter.addWidget(left_pane)
        splitter.addWidget(right_pane)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)
        splitter.setSizes([430, 450])
        root.addWidget(splitter, 1)

        action_bar = QFrame()
        action_bar.setObjectName("ActionBar")
        action_row = QHBoxLayout(action_bar)
        action_row.setContentsMargins(14, 10, 14, 10)
        action_row.setSpacing(10)

        hint = ElidedLabel(
            "Hồ sơ bối cảnh lưu tại data/locations.json · Tự động tham chiếu khi vẽ Keyframe trong Kịch bản & Phân cảnh"
        )
        hint.setObjectName("MutedLabel")
        action_row.addWidget(hint, 1)

        self.save_btn = QPushButton("💾 Lưu hồ sơ bối cảnh")
        self.save_btn.setProperty("variant", "primary")
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.clicked.connect(self._save_profile)
        action_row.addWidget(self.save_btn)
        root.addWidget(action_bar)

        self._refresh_profile_list()

    def _build_form_pane(self) -> QWidget:
        box = QGroupBox("1. Danh sách & Thông tin Bối cảnh")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        self.profile_list = QListWidget()
        self.profile_list.setMinimumHeight(110)
        self.profile_list.setMaximumHeight(160)
        self.profile_list.setSpacing(2)
        self.profile_list.currentRowChanged.connect(self._on_profile_selected)
        top_row.addWidget(self.profile_list, 1)

        list_btns = QVBoxLayout()
        list_btns.setSpacing(6)
        self.new_btn = QPushButton("➕ Mới")
        self.new_btn.setMinimumHeight(32)
        self.new_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.new_btn.setCursor(Qt.PointingHandCursor)
        self.new_btn.clicked.connect(self._new_profile)

        self.del_btn = QPushButton("🗑 Xóa")
        self.del_btn.setProperty("variant", "danger")
        self.del_btn.setMinimumHeight(32)
        self.del_btn.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.del_btn.setCursor(Qt.PointingHandCursor)
        self.del_btn.clicked.connect(self._delete_profile)

        list_btns.addWidget(self.new_btn)
        list_btns.addWidget(self.del_btn)
        list_btns.addStretch()
        top_row.addLayout(list_btns)
        layout.addLayout(top_row)

        layout.addWidget(QLabel("Tên bối cảnh:"))
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Ví dụ: Sân đấu Học viện Võ đạo, Phòng khách Tô Minh...")
        layout.addWidget(self.name_edit)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        self.time_combo = QComboBox()
        self.time_combo.setEditable(True)
        self.time_combo.setMinimumHeight(34)
        self.time_combo.addItems(
            ["Ban ngày", "Hoàng hôn", "Đêm tối", "Đêm mưa", "Trong nhà / Ánh đèn"]
        )

        self.style_combo = QComboBox()
        self.style_combo.setMinimumHeight(34)
        for pid, preset in STYLE_PRESETS.items():
            self.style_combo.addItem(preset.name_vi, pid)

        meta_row.addWidget(self.time_combo, 1)
        meta_row.addWidget(self.style_combo, 1)
        layout.addLayout(meta_row)

        layout.addWidget(QLabel("Mô tả kiến trúc & ánh sáng cố định (tiếng Anh hoặc Việt):"))
        self.desc_edit = QPlainTextEdit()
        self.desc_edit.setPlaceholderText(
            "Ví dụ: Grand modern martial arts arena with dark obsidian stone floor, "
            "floating holographic banners, towering steel pillars, bright afternoon sunlight..."
        )
        layout.addWidget(self.desc_edit, 1)
        return box

    def _build_gallery_pane(self) -> QWidget:
        box = QGroupBox("2. Ảnh tham chiếu Bối cảnh (≤ 4 ảnh)")
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        tools_wrap = QWidget()
        tools = FlowLayout(tools_wrap, margin=0, h_spacing=6, v_spacing=6)

        self.gen_views_btn = QPushButton("✨ Vẽ 2 góc Bối cảnh chuẩn (AI)")
        self.gen_views_btn.setProperty("compact", True)
        self.gen_views_btn.setProperty("variant", "soft")
        self.gen_views_btn.setCursor(Qt.PointingHandCursor)
        self.gen_views_btn.clicked.connect(self._generate_2_views)

        self.stop_btn = QPushButton("⏹ Dừng")
        self.stop_btn.setProperty("compact", True)
        self.stop_btn.setProperty("variant", "danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_workers)

        self.add_ref_btn = QPushButton("📂 Thêm ảnh")
        self.add_ref_btn.setProperty("compact", True)
        self.add_ref_btn.setCursor(Qt.PointingHandCursor)
        self.add_ref_btn.clicked.connect(self._add_ref_images)

        self.rm_ref_btn = QPushButton("🧹 Xóa ảnh chọn")
        self.rm_ref_btn.setProperty("compact", True)
        self.rm_ref_btn.setCursor(Qt.PointingHandCursor)
        self.rm_ref_btn.clicked.connect(self._remove_ref_image)

        self.zoom_ref_btn = QPushButton("🔍 Xem lớn")
        self.zoom_ref_btn.setProperty("compact", True)
        self.zoom_ref_btn.setCursor(Qt.PointingHandCursor)
        self.zoom_ref_btn.clicked.connect(self._zoom_selected_or_first_ref)

        tools.addWidget(self.gen_views_btn)
        tools.addWidget(self.stop_btn)
        tools.addWidget(self.zoom_ref_btn)
        tools.addWidget(self.add_ref_btn)
        tools.addWidget(self.rm_ref_btn)
        layout.addWidget(tools_wrap)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)

        self.ref_list = QListWidget()
        self.ref_list.setIconSize(QSize(144, 81))
        self.ref_list.setSpacing(6)
        self.ref_list.itemDoubleClicked.connect(self._preview_ref_item)
        scroll.setWidget(self.ref_list)
        layout.addWidget(scroll, 1)

        tip = QLabel(
            "Mẹo: Vẽ trước 2 góc bối cảnh không có người giúp AI giữ nguyên kiến trúc, màu ánh sáng "
            "khi dựng nhiều cảnh tại cùng 1 địa điểm. Bấm vào ảnh để xem lớn & phóng to."
        )
        tip.setObjectName("MutedLabel")
        tip.setWordWrap(True)
        layout.addWidget(tip)
        return box

    def update_config(self, config: AppConfig) -> None:
        self.config = config

    def reload_profiles(self) -> None:
        self.profiles = load_locations()
        if self._current_profile_id and not any(p.id == self._current_profile_id for p in self.profiles):
            self._current_profile_id = None
        self._refresh_profile_list()
        if self._current_profile_id:
            for idx, prof in enumerate(self.profiles):
                if prof.id == self._current_profile_id:
                    self._on_profile_selected(idx)
                    break

    def stop_workers(self) -> None:
        if self._sheet_worker is not None and self._sheet_worker.isRunning():
            self._sheet_worker.cancel_event.set()
            self._sheet_worker.wait(2000)
        self.stop_btn.setEnabled(False)

    def _set_profile_nav_enabled(self, enabled: bool) -> None:
        self.profile_list.setEnabled(enabled)
        self.new_btn.setEnabled(enabled)
        self.del_btn.setEnabled(enabled)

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

        if self.profiles and self._current_profile_id is None:
            self._on_profile_selected(0)

    def _on_profile_selected(self, row: int) -> None:
        if row < 0 or row >= len(self.profiles):
            return
        prof = self.profiles[row]
        self._current_profile_id = prof.id
        self.name_edit.setText(prof.name)
        self.time_combo.setCurrentText(prof.time_of_day or "Ban ngày")
        st_idx = self.style_combo.findData(prof.style_preset)
        self.style_combo.setCurrentIndex(st_idx if st_idx >= 0 else 0)
        self.desc_edit.setPlainText(prof.description)

        self.ref_list.clear()
        for path in prof.image_paths:
            self._add_ref_item(path)

    def _new_profile(self) -> None:
        self._current_profile_id = None
        self.profile_list.clearSelection()
        self.name_edit.clear()
        self.time_combo.setCurrentIndex(0)
        self.style_combo.setCurrentIndex(0)
        self.desc_edit.clear()
        self.ref_list.clear()
        self.name_edit.setFocus()

    def _delete_profile(self) -> None:
        row = self.profile_list.currentRow()
        if row < 0 or row >= len(self.profiles):
            return
        prof = self.profiles[row]
        reply = QMessageBox.question(self, "Xác nhận", f"Xóa hồ sơ bối cảnh '{prof.name}'?")
        if reply != QMessageBox.Yes:
            return
        self.profiles.pop(row)
        save_locations(self.profiles)
        self._current_profile_id = None
        self._new_profile()
        self._refresh_profile_list()
        self.locations_updated.emit()

    def _add_ref_item(self, path: str) -> None:
        item = QListWidgetItem(Path(path).name)
        item.setData(Qt.UserRole, path)
        item.setToolTip(f"{path}\n(Nhấp đúp vào ảnh để xem lớn & phóng to)")
        pix = QPixmap(path)
        if not pix.isNull():
            item.setIcon(QIcon(pix.scaled(144, 81, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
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
            ZoomableImageDialog(
                path,
                title="Ảnh tham chiếu bối cảnh",
                image_paths=self._all_ref_paths(),
                parent=self,
            ).exec()

    def _zoom_selected_or_first_ref(self) -> None:
        items = self.ref_list.selectedItems()
        item = items[0] if items else (self.ref_list.item(0) if self.ref_list.count() > 0 else None)
        if item is not None:
            self._last_preview_ts = 0.0
            self._preview_ref_item(item)

    def _add_ref_images(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Chọn ảnh tham chiếu bối cảnh", "", IMAGE_FILTER
        )
        existing = {
            self.ref_list.item(i).data(Qt.UserRole) for i in range(self.ref_list.count())
        }
        for f in files:
            if self.ref_list.count() >= 4:
                QMessageBox.information(self, "Giới hạn", "Tối đa 4 ảnh tham chiếu cho mỗi bối cảnh.")
                break
            if f not in existing and Path(f).is_file():
                self._add_ref_item(f)
                existing.add(f)

    def _remove_ref_image(self) -> None:
        for item in self.ref_list.selectedItems():
            self.ref_list.takeItem(self.ref_list.row(item))

    def _save_profile_silent(self, warn_duplicate: bool = False) -> Optional[LocationProfile]:
        name = self.name_edit.text().strip()
        if not name:
            return None
        norm_name = name.casefold()
        for existing in self.profiles:
            if existing.id != self._current_profile_id and existing.name.strip().casefold() == norm_name:
                if warn_duplicate:
                    QMessageBox.warning(
                        self,
                        "Trùng tên bối cảnh",
                        f"Đã có hồ sơ bối cảnh mang tên '{existing.name}'. Vui lòng chọn tên khác.",
                    )
                return None
        time_of_day = self.time_combo.currentText().strip()
        style_id = str(self.style_combo.currentData() or "donghua_3d")
        desc = self.desc_edit.toPlainText().strip()
        images = [
            str(self.ref_list.item(i).data(Qt.UserRole))
            for i in range(self.ref_list.count())
        ]

        target: Optional[LocationProfile] = None
        if self._current_profile_id:
            for prof in self.profiles:
                if prof.id == self._current_profile_id:
                    prof.name = name
                    prof.time_of_day = time_of_day
                    prof.style_preset = style_id
                    prof.description = desc
                    prof.image_paths = images
                    target = prof
                    break

        if target is None:
            target = LocationProfile(
                name=name,
                time_of_day=time_of_day,
                style_preset=style_id,
                description=desc,
                image_paths=images,
            )
            self.profiles.append(target)
            self._current_profile_id = target.id

        save_locations(self.profiles)
        self._refresh_profile_list()
        self.locations_updated.emit()
        return target

    def _save_profile(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Thiếu tên", "Vui lòng nhập tên bối cảnh.")
            return
        prof = self._save_profile_silent(warn_duplicate=True)
        if prof is not None:
            QMessageBox.information(self, "Đã lưu", f"Đã lưu hồ sơ bối cảnh '{prof.name}'.")

    def _generate_2_views(self) -> None:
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
                "Vui lòng nhập Tên bối cảnh và Mô tả kiến trúc/ánh sáng trước khi vẽ.",
            )
            return

        prof = self._save_profile_silent(warn_duplicate=True)
        if prof is None:
            return
        lid = prof.id
        style_id = str(self.style_combo.currentData() or "donghua_3d")
        base_image = (
            str(self.ref_list.item(0).data(Qt.UserRole))
            if self.ref_list.count() > 0
            else None
        )
        out_dir = ASSETS_DIR / "locations" / lid

        self.gen_views_btn.setEnabled(False)
        self.gen_views_btn.setText("⏳ Đang vẽ bối cảnh...")
        self.stop_btn.setEnabled(True)
        self._set_profile_nav_enabled(False)

        self._sheet_worker = _LocationSheetWorker(
            config=self.config,
            location_id=lid,
            name=name,
            description=desc,
            style_preset_id=style_id,
            output_dir=out_dir,
            base_image=base_image,
            parent=self,
        )
        self._sheet_worker.progress_changed.connect(
            lambda msg: self.gen_views_btn.setText(f"⏳ {msg}")
        )
        self._sheet_worker.finished_ok.connect(self._on_views_ok)
        self._sheet_worker.finished_err.connect(self._on_views_err)
        self._sheet_worker.start()

    def _on_views_ok(self, location_id: str, paths: list[str]) -> None:
        self.gen_views_btn.setEnabled(True)
        self.gen_views_btn.setText("✨ Vẽ 2 góc Bối cảnh chuẩn (AI)")
        self.stop_btn.setEnabled(False)
        self._set_profile_nav_enabled(True)

        target_prof = next((p for p in self.profiles if p.id == location_id), None)
        if target_prof is None:
            return

        existing_paths = list(target_prof.image_paths)
        for p in paths:
            if p not in existing_paths and Path(p).is_file():
                if len(existing_paths) >= 4:
                    break
                existing_paths.append(p)
        target_prof.image_paths = existing_paths
        save_locations(self.profiles)
        self._refresh_profile_list()
        if self._current_profile_id == location_id:
            self.ref_list.clear()
            for p in target_prof.image_paths:
                self._add_ref_item(p)
        self.locations_updated.emit()
        QMessageBox.information(
            self,
            "Hoàn tất Bối cảnh",
            f"Đã tạo xong {len(paths)} góc bối cảnh đồng bộ cho '{target_prof.name}' và tự động lưu hồ sơ!",
        )

    def _on_views_err(self, err: str) -> None:
        self.gen_views_btn.setEnabled(True)
        self.gen_views_btn.setText("✨ Vẽ 2 góc Bối cảnh chuẩn (AI)")
        self.stop_btn.setEnabled(False)
        self._set_profile_nav_enabled(True)
        QMessageBox.warning(self, "Lỗi vẽ Bối cảnh", err)
