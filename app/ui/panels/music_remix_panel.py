"""Music Genre Remix / Cover panel supporting Cloud APIs (Lyria, fal.ai ACE-Step, Suno) and Local GPU/FFmpeg."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig, get_effective_api_key
from app.services.music_remix_service import (
    DEFAULT_LYRIA_MODELS,
    MUSIC_GENRE_PRESETS,
    MusicRemixService,
    detect_local_music_env,
)
from app.ui.panels._desktop_utils import open_path_safely
from app.ui.widgets.async_worker import AsyncCallThread
from app.ui.widgets.flow_layout import FlowLayout

AUDIO_FILTER = "Audio Files (*.mp3 *.wav *.m4a *.flac *.ogg *.aac);;Tất cả (*.*)"


class _RemixWorker(QThread):
    """Background worker executing a Cloud or Local remix function."""

    progress_changed = Signal(str, int)
    finished_result = Signal(bool, str, str)  # ok, msg, output_path

    def __init__(
        self,
        fn: Callable[[Callable[[str, int], None], threading.Event], tuple[bool, str, str]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._fn = fn
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            ok, msg, out_path = self._fn(self.progress_changed.emit, self.cancel_event)
            self.finished_result.emit(ok, msg, out_path)
        except Exception as exc:
            self.finished_result.emit(False, f"Lỗi xử lý remix: {exc}", "")


class MusicRemixPanel(QWidget):
    """Tab for changing song genre / remixing music via Cloud API or Local GPU/FFmpeg."""

    send_bgm_to_auto_edit = Signal(str)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._analysis: dict[str, Any] = {}
        self._last_output_audio: str = ""
        self._analyze_worker: Optional[AsyncCallThread] = None
        self._stems_worker: Optional[AsyncCallThread] = None
        self._env_worker: Optional[AsyncCallThread] = None
        self._remix_worker: Optional[_RemixWorker] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 4, 4)
        body.setSpacing(10)

        # 1. Source Song Card
        src_box = QGroupBox("1. Bài hát gốc & Phân tích AI")
        src_layout = QVBoxLayout(src_box)
        src_layout.setSpacing(8)

        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        self.audio_path_edit = QLineEdit()
        self.audio_path_edit.setPlaceholderText("Chọn file bài hát gốc (.mp3, .wav, .m4a, .flac)...")
        self.audio_path_edit.textChanged.connect(
            lambda txt: self.play_src_btn.setEnabled(bool(txt.strip() and Path(txt.strip()).is_file()))
        )
        self.pick_audio_btn = QPushButton("📂 Chọn bài hát")
        self.pick_audio_btn.setProperty("compact", True)
        self.pick_audio_btn.setCursor(Qt.PointingHandCursor)
        self.pick_audio_btn.clicked.connect(self._pick_source_audio)

        self.play_src_btn = QPushButton("▶ Nghe gốc")
        self.play_src_btn.setProperty("compact", True)
        self.play_src_btn.setEnabled(False)
        self.play_src_btn.setCursor(Qt.PointingHandCursor)
        self.play_src_btn.clicked.connect(self._play_source_audio)

        file_row.addWidget(self.audio_path_edit, 1)
        file_row.addWidget(self.pick_audio_btn)
        file_row.addWidget(self.play_src_btn)
        src_layout.addLayout(file_row)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        url_row.addWidget(QLabel("Audio URL (tùy chọn cho Suno/fal):"))
        self.audio_url_edit = QLineEdit()
        self.audio_url_edit.setPlaceholderText("https://... (để trống nếu upload file từ máy lên fal.ai)")
        url_row.addWidget(self.audio_url_edit, 1)
        src_layout.addLayout(url_row)

        tools_wrap = QWidget()
        tools_flow = FlowLayout(tools_wrap, margin=0, h_spacing=8, v_spacing=6)
        self.analyze_btn = QPushButton("✨ Gemini phân tích bài hát (Lời / BPM / Tone)")
        self.analyze_btn.setProperty("compact", True)
        self.analyze_btn.setProperty("variant", "soft")
        self.analyze_btn.setCursor(Qt.PointingHandCursor)
        self.analyze_btn.clicked.connect(self._analyze_song)

        self.demucs_btn = QPushButton("✂️ Tách riêng Vocal & Beat (Demucs)")
        self.demucs_btn.setProperty("compact", True)
        self.demucs_btn.setCursor(Qt.PointingHandCursor)
        self.demucs_btn.clicked.connect(self._separate_stems)

        self.analysis_pill = QLabel("Chưa phân tích bài hát")
        self.analysis_pill.setObjectName("StatsPill")
        tools_flow.addWidget(self.analyze_btn)
        tools_flow.addWidget(self.demucs_btn)
        tools_flow.addWidget(self.analysis_pill)
        src_layout.addWidget(tools_wrap)
        body.addWidget(src_box)

        # 2. Target Genre & Lyrics Card
        genre_box = QGroupBox("2. Thể loại đích & Lời bài hát")
        gl = QVBoxLayout(genre_box)
        gl.setSpacing(8)

        g_row = QHBoxLayout()
        g_row.setSpacing(8)
        g_row.addWidget(QLabel("Thể loại muốn đổi:"))
        self.genre_combo = QComboBox()
        for gid, preset in MUSIC_GENRE_PRESETS.items():
            self.genre_combo.addItem(preset.name_vi, gid)
        g_row.addWidget(self.genre_combo, 1)

        g_row.addWidget(QLabel("Tag thể loại gốc:"))
        self.orig_tags_edit = QLineEdit()
        self.orig_tags_edit.setPlaceholderText("vd: v-pop, acoustic ballad")
        g_row.addWidget(self.orig_tags_edit, 1)
        gl.addLayout(g_row)

        style_row = QHBoxLayout()
        style_row.setSpacing(8)
        style_row.addWidget(QLabel("Mô tả phối khí thêm:"))
        self.custom_style_edit = QLineEdit()
        self.custom_style_edit.setPlaceholderText(
            "Ví dụ: thêm tiếng sáo trúc, bass dày, không khí buồn nhẹ hoặc drop sôi động..."
        )
        style_row.addWidget(self.custom_style_edit, 1)
        gl.addLayout(style_row)

        gl.addWidget(QLabel("Lời bài hát (tự điền khi bấm Phân tích AI — dùng cho Lyria / Suno):"))
        self.lyrics_edit = QPlainTextEdit()
        self.lyrics_edit.setFixedHeight(78)
        self.lyrics_edit.setPlaceholderText("[Verse 1]\nNhập hoặc phân tích lời bài hát từ file gốc...")
        gl.addWidget(self.lyrics_edit)
        body.addWidget(genre_box)

        # 3. Mode Tabs: Cloud API vs Local GPU/Offline
        self.mode_tabs = QTabWidget()
        self.mode_tabs.addTab(self._build_cloud_tab(), "☁️ 1. Cloud API Remix (Lyria / fal.ai / Suno)")
        self.mode_tabs.addTab(self._build_local_tab(), "🖥️ 2. Local GPU / Offline (Demucs / FFmpeg)")
        body.addWidget(self.mode_tabs)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        # 4. Bottom Progress, Log & Export Bar
        bottom = QFrame()
        bottom.setObjectName("ActionBar")
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.setSpacing(6)

        prog_row = QHBoxLayout()
        prog_row.setSpacing(8)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(18)
        self.status_lbl = QLabel("Sẵn sàng phối lại nhạc theo thể loại mới.")
        self.status_lbl.setObjectName("MutedLabel")
        self.stop_btn = QPushButton("⏹ Dừng")
        self.stop_btn.setProperty("compact", True)
        self.stop_btn.setProperty("variant", "danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_workers)
        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.status_lbl, 2)
        prog_row.addWidget(self.stop_btn)
        bl.addLayout(prog_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(76)
        bl.addWidget(self.log_view)

        out_wrap = QWidget()
        out_flow = FlowLayout(out_wrap, margin=0, h_spacing=8, v_spacing=6)
        self.play_out_btn = QPushButton("▶ Nghe bản Remix")
        self.play_out_btn.setProperty("compact", True)
        self.play_out_btn.setEnabled(False)
        self.play_out_btn.setCursor(Qt.PointingHandCursor)
        self.play_out_btn.clicked.connect(self._play_output_audio)

        self.open_dir_btn = QPushButton("📁 Mở thư mục nhạc")
        self.open_dir_btn.setProperty("compact", True)
        self.open_dir_btn.setCursor(Qt.PointingHandCursor)
        self.open_dir_btn.clicked.connect(self._open_music_output_dir)

        self.send_bgm_btn = QPushButton("🎬 Dùng làm nhạc nền Auto-Edit")
        self.send_bgm_btn.setProperty("variant", "primary")
        self.send_bgm_btn.setEnabled(False)
        self.send_bgm_btn.setCursor(Qt.PointingHandCursor)
        self.send_bgm_btn.clicked.connect(self._send_to_auto_edit)

        out_flow.addWidget(self.play_out_btn)
        out_flow.addWidget(self.open_dir_btn)
        out_flow.addWidget(self.send_bgm_btn)
        bl.addWidget(out_wrap)
        root.addWidget(bottom)

        self._refresh_local_env_banner()

    def _build_cloud_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)

        eng_row = QHBoxLayout()
        eng_row.setSpacing(8)
        eng_row.addWidget(QLabel("Engine Cloud:"))
        self.cloud_engine_combo = QComboBox()
        self.cloud_engine_combo.addItem(
            "Google Lyria (Dùng chung Gemini API Key / gói Ultra)", "lyria"
        )
        self.cloud_engine_combo.addItem(
            "fal.ai — ACE-Step Audio-to-Audio (Giữ nguyên giai điệu gốc)", "fal_acestep"
        )
        self.cloud_engine_combo.addItem(
            "Suno API (Tài khoản & API Key Suno riêng)", "suno"
        )
        self.cloud_engine_combo.currentIndexChanged.connect(self._on_cloud_engine_changed)
        eng_row.addWidget(self.cloud_engine_combo, 1)
        layout.addLayout(eng_row)

        # Lyria options
        self.lyria_opts_widget = QWidget()
        lo = QHBoxLayout(self.lyria_opts_widget)
        lo.setContentsMargins(0, 0, 0, 0)
        lo.setSpacing(8)
        lo.addWidget(QLabel("Model Lyria:"))
        self.lyria_model_combo = QComboBox()
        self.lyria_model_combo.setEditable(True)
        for m in DEFAULT_LYRIA_MODELS:
            self.lyria_model_combo.addItem(m)
        self.lyria_model_combo.setCurrentText(self.config.music_model or "lyria-3-clip-preview")
        self.keep_vocal_cb = QCheckBox("Giữ giọng ca sĩ gốc (Hybrid: Demucs tách Vocal + Lyria phối Beat)")
        lo.addWidget(self.lyria_model_combo)
        lo.addWidget(self.keep_vocal_cb, 1)
        layout.addWidget(self.lyria_opts_widget)

        # fal.ai ACE-Step options
        self.fal_opts_widget = QWidget()
        fo = QHBoxLayout(self.fal_opts_widget)
        fo.setContentsMargins(0, 0, 0, 0)
        fo.setSpacing(8)
        fo.addWidget(QLabel("Guidance Scale:"))
        self.fal_guidance_spin = QDoubleSpinBox()
        self.fal_guidance_spin.setRange(1.0, 30.0)
        self.fal_guidance_spin.setValue(15.0)
        fo.addWidget(self.fal_guidance_spin)
        fo.addWidget(QLabel("Sampling Steps:"))
        self.fal_steps_spin = QSpinBox()
        self.fal_steps_spin.setRange(15, 120)
        self.fal_steps_spin.setValue(60)
        fo.addWidget(self.fal_steps_spin)
        fo.addStretch()
        self.fal_opts_widget.setVisible(False)
        layout.addWidget(self.fal_opts_widget)

        self.cloud_note_lbl = QLabel(
            "Lưu ý: Gói Google AI Ultra cung cấp quyền/credit Gemini API (dùng cho Google Lyria). "
            "Suno là nền tảng độc lập, không nằm chung gói Google Ultra."
        )
        self.cloud_note_lbl.setObjectName("MutedLabel")
        self.cloud_note_lbl.setWordWrap(True)
        layout.addWidget(self.cloud_note_lbl)

        self.run_cloud_btn = QPushButton("🚀 Tạo bản Remix (Cloud API)")
        self.run_cloud_btn.setProperty("variant", "success")
        self.run_cloud_btn.setMinimumHeight(36)
        self.run_cloud_btn.setCursor(Qt.PointingHandCursor)
        self.run_cloud_btn.clicked.connect(self._run_cloud_remix)
        layout.addWidget(self.run_cloud_btn)
        return widget

    def _build_local_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setSpacing(8)

        self.env_status_lbl = QLabel("")
        self.env_status_lbl.setObjectName("MutedLabel")
        self.env_status_lbl.setWordWrap(True)
        layout.addWidget(self.env_status_lbl)

        eng_row = QHBoxLayout()
        eng_row.setSpacing(8)
        eng_row.addWidget(QLabel("Chế độ Local:"))
        self.local_engine_combo = QComboBox()
        self.local_engine_combo.addItem(
            "FFmpeg DSP Remix (Chạy ngay — 0GB VRAM: Nightcore, Slowed+Reverb, Lo-Fi, Bass...)",
            "ffmpeg_dsp",
        )
        self.local_engine_combo.addItem(
            "Local AI: Demucs tách Vocal + MusicGen / ACE-Step tạo Beat mới + FFmpeg trộn",
            "local_ai",
        )
        eng_row.addWidget(self.local_engine_combo, 1)
        self.refresh_env_btn = QPushButton("🔄 Kiểm tra phần cứng")
        self.refresh_env_btn.setProperty("compact", True)
        self.refresh_env_btn.clicked.connect(self._refresh_local_env_banner)
        eng_row.addWidget(self.refresh_env_btn)
        layout.addLayout(eng_row)

        mix_row = QHBoxLayout()
        mix_row.setSpacing(10)
        mix_row.addWidget(QLabel("Âm lượng Vocal:"))
        self.vocal_vol_slider = QSlider(Qt.Horizontal)
        self.vocal_vol_slider.setRange(0, 150)
        self.vocal_vol_slider.setValue(100)
        self.vocal_vol_lbl = QLabel("100%")
        self.vocal_vol_lbl.setFixedWidth(40)
        self.vocal_vol_slider.valueChanged.connect(
            lambda v: self.vocal_vol_lbl.setText(f"{v}%")
        )
        mix_row.addWidget(self.vocal_vol_slider, 1)
        mix_row.addWidget(self.vocal_vol_lbl)

        mix_row.addWidget(QLabel("Âm lượng Beat mới:"))
        self.beat_vol_slider = QSlider(Qt.Horizontal)
        self.beat_vol_slider.setRange(0, 150)
        self.beat_vol_slider.setValue(75)
        self.beat_vol_lbl = QLabel("75%")
        self.beat_vol_lbl.setFixedWidth(40)
        self.beat_vol_slider.valueChanged.connect(
            lambda v: self.beat_vol_lbl.setText(f"{v}%")
        )
        mix_row.addWidget(self.beat_vol_slider, 1)
        mix_row.addWidget(self.beat_vol_lbl)
        layout.addLayout(mix_row)

        self.run_local_btn = QPushButton("🖥️ Tạo bản Remix (Local GPU / FFmpeg)")
        self.run_local_btn.setProperty("variant", "primary")
        self.run_local_btn.setMinimumHeight(36)
        self.run_local_btn.setCursor(Qt.PointingHandCursor)
        self.run_local_btn.clicked.connect(self._run_local_remix)
        layout.addWidget(self.run_local_btn)
        return widget

    def _on_cloud_engine_changed(self) -> None:
        eng = str(self.cloud_engine_combo.currentData() or "lyria")
        self.lyria_opts_widget.setVisible(eng == "lyria")
        self.fal_opts_widget.setVisible(eng == "fal_acestep")

    def _refresh_local_env_banner(self) -> None:
        if self._env_worker is not None:
            try:
                if self._env_worker.isRunning():
                    return
            except RuntimeError:
                pass
        cfg = self.config
        self._env_worker = AsyncCallThread(detect_local_music_env, cfg, parent=self)
        self._env_worker.finished_ok.connect(self._apply_local_env_banner)
        self._env_worker.finished_err.connect(lambda _err: None)
        self._env_worker.start()

    def _apply_local_env_banner(self, env: dict[str, Any]) -> None:
        gpu_txt = f"{env['gpu_name']} ({env['vram_mb']} MB VRAM)" if env.get("gpu_name") else "Không thấy GPU NVIDIA (chạy CPU)"
        ff_txt = "✅ FFmpeg" if env.get("ffmpeg_available") else "⚠️ Thiếu FFmpeg"
        dm_txt = "✅ Demucs" if env.get("has_demucs") else "⚪ Chưa cài Demucs"
        ai_txt = "✅ PyTorch+Transformers" if (env.get("has_torch") and env.get("has_transformers")) else "⚪ Chưa cài MusicGen"
        self.env_status_lbl.setText(
            f"Phần cứng: {gpu_txt} · {ff_txt} · {dm_txt} · {ai_txt}. "
            "(Với GPU 4GB VRAM, Local AI chạy MusicGen-Small fp16 hoặc FFmpeg DSP mượt mà)."
        )

    def _append_log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {msg}")

    def update_config(self, config: AppConfig) -> None:
        self.config = config
        if config.music_model:
            self.lyria_model_combo.setCurrentText(config.music_model)
        self._refresh_local_env_banner()

    def stop_workers(self) -> None:
        if self._remix_worker is not None and self._remix_worker.isRunning():
            self._remix_worker.cancel_event.set()
            self._remix_worker.wait(2000)
        for attr in ("_analyze_worker", "_stems_worker", "_env_worker"):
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

    def _set_busy(self, busy: bool) -> None:
        for btn in (
            self.analyze_btn,
            self.demucs_btn,
            self.run_cloud_btn,
            self.run_local_btn,
        ):
            btn.setEnabled(not busy)
        self.stop_btn.setEnabled(busy)

    def _pick_source_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Chọn bài hát gốc", "", AUDIO_FILTER)
        if not path:
            return
        self.audio_path_edit.setText(path)
        self.play_src_btn.setEnabled(True)

    def _play_source_audio(self) -> None:
        p = self.audio_path_edit.text().strip()
        if p:
            open_path_safely(self, p, title="Không thể phát nhạc gốc")

    def _music_output_dir(self) -> Path:
        out = Path(self.config.output_dir) / "music_remixes"
        out.mkdir(parents=True, exist_ok=True)
        return out

    def _analyze_song(self) -> None:
        if self._analyze_worker is not None and self._analyze_worker.isRunning():
            return
        src = self.audio_path_edit.text().strip()
        if not src or not Path(src).is_file():
            QMessageBox.information(self, "Chưa chọn file", "Vui lòng chọn file bài hát gốc trước.")
            return

        self._set_busy(True)
        self.status_lbl.setText("Gemini đang nghe và phân tích bài hát...")
        self._append_log(f"Đang phân tích bài hát: {Path(src).name}")

        svc = MusicRemixService(self.config)
        self._analyze_worker = AsyncCallThread(svc.analyze_source_audio, src, parent=self)
        self._analyze_worker.finished_ok.connect(self._on_analyze_ok)
        self._analyze_worker.finished_err.connect(self._on_analyze_err)
        self._analyze_worker.start()

    def _on_analyze_ok(self, data: dict) -> None:
        self._set_busy(False)
        self._analysis = data
        genre = str(data.get("original_genre") or "")
        bpm = data.get("bpm") or "?"
        key = str(data.get("musical_key") or "?")
        mood = str(data.get("mood") or "")
        lyrics = str(data.get("lyrics") or "").strip()

        if genre and not self.orig_tags_edit.text().strip():
            self.orig_tags_edit.setText(genre)
        if lyrics:
            self.lyrics_edit.setPlainText(lyrics)

        self.analysis_pill.setText(f"{genre or 'N/A'} · {bpm} BPM · {key}")
        self.status_lbl.setText("Phân tích bài hát hoàn tất.")
        self._append_log(f"Phân tích: {genre} | {bpm} BPM | {key} | {mood}")

    def _on_analyze_err(self, err: str) -> None:
        self._set_busy(False)
        self.status_lbl.setText("Lỗi phân tích bài hát.")
        self._append_log(f"Lỗi phân tích: {err}")
        QMessageBox.warning(self, "Lỗi phân tích bài hát", err)

    def _separate_stems(self) -> None:
        if self._stems_worker is not None and self._stems_worker.isRunning():
            return
        src = self.audio_path_edit.text().strip()
        if not src or not Path(src).is_file():
            QMessageBox.information(self, "Chưa chọn file", "Vui lòng chọn file bài hát gốc trước.")
            return

        self._set_busy(True)
        self.status_lbl.setText("Demucs đang tách Vocal & Beat...")
        self._append_log("Bắt đầu tách Vocal & Beat bằng Demucs...")
        stems_dir = self._music_output_dir() / "stems"
        svc = MusicRemixService(self.config)
        self._stems_worker = AsyncCallThread(svc.separate_stems_demucs, src, stems_dir, parent=self)
        self._stems_worker.finished_ok.connect(self._on_stems_ok)
        self._stems_worker.finished_err.connect(self._on_stems_err)
        self._stems_worker.start()

    def _on_stems_ok(self, res: tuple) -> None:
        self._set_busy(False)
        vocals_p, inst_p = res
        self.status_lbl.setText("Đã tách xong Vocal & Beat!")
        self._append_log(f"Vocal: {vocals_p} | Beat: {inst_p}")
        QMessageBox.information(
            self,
            "Tách Vocal & Beat hoàn tất",
            f"Đã tách xong 2 file:\n- Giọng hát: {vocals_p}\n- Nhạc nền: {inst_p}",
        )

    def _on_stems_err(self, err: str) -> None:
        self._set_busy(False)
        self.status_lbl.setText("Lỗi tách Vocal.")
        self._append_log(f"Lỗi Demucs: {err}")
        QMessageBox.warning(self, "Lỗi tách Vocal (Demucs)", err)

    def _run_cloud_remix(self) -> None:
        if self._remix_worker is not None and self._remix_worker.isRunning():
            return

        eng = str(self.cloud_engine_combo.currentData() or "lyria")
        genre_id = str(self.genre_combo.currentData() or "lofi")
        src_path = self.audio_path_edit.text().strip()
        src_url = self.audio_url_edit.text().strip()
        custom_style = self.custom_style_edit.text().strip()
        orig_tags = self.orig_tags_edit.text().strip()
        lyrics = self.lyrics_edit.toPlainText().strip()

        if eng == "lyria":
            if not get_effective_api_key(self.config):
                QMessageBox.warning(self, "Thiếu API Key", "Vui lòng nhập Gemini API Key trong tab Cài đặt.")
                return
            if self.keep_vocal_cb.isChecked() and (not src_path or not Path(src_path).is_file()):
                QMessageBox.warning(self, "Thiếu file nhạc gốc", "Chế độ Giữ giọng gốc cần chọn file nhạc gốc hợp lệ.")
                return
        elif eng == "fal_acestep":
            if not (self.config.fal_api_key or "").strip():
                QMessageBox.warning(self, "Thiếu fal.ai API Key", "Vui lòng nhập fal.ai API Key trong tab Cài đặt.")
                return
            has_local = bool(src_path and Path(src_path).is_file())
            has_url = src_url.startswith(("http://", "https://"))
            if not has_local and not has_url:
                QMessageBox.warning(self, "Thiếu nguồn nhạc", "Vui lòng chọn file nhạc gốc hoặc nhập Audio URL (http/https).")
                return
        elif eng == "suno":
            if not (self.config.suno_api_base or "").strip().startswith(("http://", "https://")):
                QMessageBox.warning(self, "Thiếu Suno Base URL", "Vui lòng cấu hình Suno API Base URL hợp lệ trong tab Cài đặt.")
                return
            if not (self.config.suno_api_key or "").strip():
                QMessageBox.warning(self, "Thiếu Suno API Key", "Vui lòng nhập Suno API Key trong tab Cài đặt.")
                return
            if not src_url.startswith(("http://", "https://")):
                QMessageBox.warning(self, "Thiếu Audio URL", "Suno API yêu cầu nhập Audio URL (http/https).")
                return

        stem = Path(src_path).stem if src_path else "song"
        out_path = self._music_output_dir() / f"{stem}_{genre_id}_{eng}_{int(time.time())}.mp3"

        svc = MusicRemixService(self.config)
        if eng == "lyria":
            model_name = self.lyria_model_combo.currentText().strip()
            keep_vocal = self.keep_vocal_cb.isChecked()
            v_vol = self.vocal_vol_slider.value() / 100.0
            b_vol = self.beat_vol_slider.value() / 100.0

            def task(cb, cancel):
                return svc.remix_via_google_lyria(
                    audio_path=src_path,
                    genre_id=genre_id,
                    output_path=out_path,
                    model_name=model_name,
                    custom_style=custom_style,
                    lyrics=lyrics,
                    analysis=self._analysis,
                    keep_original_vocal=keep_vocal,
                    vocal_vol=v_vol,
                    beat_vol=b_vol,
                    on_progress=cb,
                    cancel_event=cancel,
                )
        elif eng == "fal_acestep":
            g_scale = self.fal_guidance_spin.value()
            steps = self.fal_steps_spin.value()

            def task(cb, cancel):
                return svc.remix_via_fal_acestep(
                    audio_path=src_path,
                    audio_url=src_url,
                    genre_id=genre_id,
                    output_path=out_path,
                    original_tags=orig_tags,
                    custom_tags=custom_style,
                    guidance_scale=g_scale,
                    number_of_steps=steps,
                    on_progress=cb,
                    cancel_event=cancel,
                )
        else:
            def task(cb, cancel):
                return svc.remix_via_suno_custom(
                    audio_url=src_url,
                    genre_id=genre_id,
                    output_path=out_path,
                    custom_style=custom_style,
                    lyrics=lyrics,
                    on_progress=cb,
                    cancel_event=cancel,
                )

        self._launch_remix_worker(task, f"Bắt đầu Cloud Remix ({eng} -> {genre_id})...")

    def _run_local_remix(self) -> None:
        if self._remix_worker is not None and self._remix_worker.isRunning():
            return

        src_path = self.audio_path_edit.text().strip()
        if not src_path or not Path(src_path).is_file():
            QMessageBox.information(self, "Chưa chọn file", "Vui lòng chọn file bài hát gốc trước.")
            return

        eng = str(self.local_engine_combo.currentData() or "ffmpeg_dsp")
        genre_id = str(self.genre_combo.currentData() or "lofi")
        custom_style = self.custom_style_edit.text().strip()
        v_vol = self.vocal_vol_slider.value() / 100.0
        b_vol = self.beat_vol_slider.value() / 100.0
        out_path = self._music_output_dir() / f"{Path(src_path).stem}_{genre_id}_{eng}_{int(time.time())}.mp3"

        svc = MusicRemixService(self.config)
        if eng == "ffmpeg_dsp":
            def task(cb, _cancel):
                return svc.remix_via_local_ffmpeg_dsp(
                    audio_path=src_path,
                    genre_id=genre_id,
                    output_path=out_path,
                    on_progress=cb,
                )
        else:
            def task(cb, cancel):
                return svc.remix_via_local_ai(
                    audio_path=src_path,
                    genre_id=genre_id,
                    output_path=out_path,
                    custom_style=custom_style,
                    vocal_vol=v_vol,
                    beat_vol=b_vol,
                    on_progress=cb,
                    cancel_event=cancel,
                )

        self._launch_remix_worker(task, f"Bắt đầu Local Remix ({eng} -> {genre_id})...")

    def _launch_remix_worker(self, fn, log_msg: str) -> None:
        self._set_busy(True)
        self.progress_bar.setValue(5)
        self.status_lbl.setText(log_msg)
        self._append_log(log_msg)

        self._remix_worker = _RemixWorker(fn, parent=self)
        self._remix_worker.progress_changed.connect(
            lambda msg, pct: (self.status_lbl.setText(msg), self.progress_bar.setValue(pct))
        )
        self._remix_worker.finished_result.connect(self._on_remix_done)
        self._remix_worker.start()

    def _on_remix_done(self, ok: bool, msg: str, out_path: str) -> None:
        self._set_busy(False)
        self._append_log(msg)
        if ok and out_path and Path(out_path).is_file():
            self._last_output_audio = out_path
            self.play_out_btn.setEnabled(True)
            self.send_bgm_btn.setEnabled(True)
            self.status_lbl.setText("Hoàn tất remix!")
            QMessageBox.information(self, "Remix hoàn tất", msg)
        else:
            self.progress_bar.setValue(0)
            self.status_lbl.setText("Remix chưa thành công.")
            QMessageBox.warning(self, "Remix thất bại", msg)

    def _play_output_audio(self) -> None:
        if self._last_output_audio:
            open_path_safely(self, self._last_output_audio, title="Không thể phát nhạc kết quả")

    def _open_music_output_dir(self) -> None:
        open_path_safely(self, self._music_output_dir(), title="Không thể mở thư mục")

    def _send_to_auto_edit(self) -> None:
        if self._last_output_audio and Path(self._last_output_audio).is_file():
            self.send_bgm_to_auto_edit.emit(self._last_output_audio)
