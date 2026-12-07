"""Settings panel for Gemini API key, engine/model selection, concurrency, and FFmpeg."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.config import PROJECT_ROOT, AppConfig, resolve_ffmpeg_path, save_config
from app.providers.base import DEFAULT_VIETNAMESE_VOICES
from app.providers.comfyui_image_provider import ComfyUIImageProvider
from app.providers.gemini_image_provider import DEFAULT_IMAGE_MODELS, GeminiImageProvider
from app.services.comfyui_capability import ComfyUICapabilityService
from app.services.comfyui_video_service import ComfyUIVideoService
from app.services.gemini_video_service import DEFAULT_VIDEO_MODELS, GeminiVideoService
from app.ui.panels._desktop_utils import open_path_safely
from app.ui.widgets.async_worker import AsyncCallThread


class SettingsPanel(QWidget):
    """Tab for configuring Gemini API Key, Engine, Models, Output folder, and FFmpeg."""

    settings_saved = Signal(object)  # emits updated AppConfig

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._test_worker: Optional[AsyncCallThread] = None
        self._models_worker: Optional[AsyncCallThread] = None
        self._comfy_test_worker: Optional[AsyncCallThread] = None
        self._comfy_ckpt_worker: Optional[AsyncCallThread] = None
        self._comfy_vid_test_worker: Optional[AsyncCallThread] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        content = QWidget()
        body_layout = QVBoxLayout(content)
        body_layout.setContentsMargins(0, 0, 4, 4)
        body_layout.setSpacing(12)

        # 1. Gemini API Card
        api_group = QGroupBox("Kết nối Google Gemini API (Cá nhân)")
        api_form = QFormLayout(api_group)
        api_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        api_form.setSpacing(12)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText("Dán Gemini API Key (AIza...) hoặc dùng biến môi trường GEMINI_API_KEY")
        self.toggle_key_btn = QPushButton("👁 Hiện")
        self.toggle_key_btn.setCheckable(True)
        self.toggle_key_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_key_btn.toggled.connect(self._toggle_key_visibility)
        self.test_btn = QPushButton("🔌 Kiểm tra kết nối")
        self.test_btn.setProperty("variant", "soft")
        self.test_btn.setCursor(Qt.PointingHandCursor)
        self.test_btn.clicked.connect(self._test_connection)
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(self.toggle_key_btn)
        key_row.addWidget(self.test_btn)
        api_form.addRow("Gemini API Key:", key_row)

        hint_lbl = QLabel(
            'Lấy API Key miễn phí / trả phí tại: '
            '<a href="https://aistudio.google.com/apikey" style="color: #818CF8; text-decoration: none;">'
            'https://aistudio.google.com/apikey</a>'
        )
        hint_lbl.setOpenExternalLinks(True)
        hint_lbl.setWordWrap(True)
        hint_lbl.setObjectName("MutedLabel")
        api_form.addRow("", hint_lbl)

        self.engine_combo = QComboBox()
        self.engine_combo.addItem(
            "Gemini Interactions API (Khuyên dùng — gemini-omni-1.2-flash)", "interactions"
        )
        self.engine_combo.addItem(
            "Veo generate_videos API (Veo GA / Vertex)", "veo"
        )
        self.engine_combo.addItem(
            "🎬 ComfyUI Wan 2.1 / Wan 2.2 Video (Local / Cloud 0đ)", "comfyui_wan"
        )
        self.engine_combo.addItem(
            "⚡ fal.ai Kling v2.1 I2V (Cloud API nhanh)", "fal_kling"
        )
        self.engine_combo.addItem(
            "⚡ fal.ai Wan 2.1 I2V (Cloud API)", "fal_wan"
        )
        self.engine_combo.currentIndexChanged.connect(self._on_engine_changed)
        api_form.addRow("Engine tạo Video:", self.engine_combo)

        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        for m in DEFAULT_VIDEO_MODELS:
            self.model_combo.addItem(m)
        self.refresh_models_btn = QPushButton("🔄 Tải danh sách Model")
        self.refresh_models_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_models_btn.clicked.connect(self._load_models)
        model_row.addWidget(self.model_combo, 1)
        model_row.addWidget(self.refresh_models_btn)
        api_form.addRow("Model Video:", model_row)

        self.image_provider_combo = QComboBox()
        self.image_provider_combo.addItem(
            "🎨 Miễn phí Chất lượng cao — ComfyUI (Local / Colab Anime 2D + IP-Adapter)",
            "comfyui_free",
        )
        self.image_provider_combo.addItem(
            "🆓 Miễn phí — Pollinations AI (Nhanh, không cần Billing)", "pollinations_free"
        )
        self.image_provider_combo.addItem(
            "🆓 Miễn phí — AI Horde (Không watermark, chậm hơn)", "aihorde_free"
        )
        self.image_provider_combo.addItem(
            "🔄 Tự động (Gemini → Tự sang Pollinations nếu 429)", "auto"
        )
        self.image_provider_combo.addItem(
            "✨ Google Gemini Image (Đồng bộ tốt nhất — cần Billing)", "gemini"
        )
        api_form.addRow("Nguồn tạo Ảnh:", self.image_provider_combo)

        self.pollinations_model_combo = QComboBox()
        self.pollinations_model_combo.setEditable(True)
        for m in ("flux", "sana", "turbo"):
            self.pollinations_model_combo.addItem(m)
        api_form.addRow("Model Pollinations (Miễn phí):", self.pollinations_model_combo)

        self.image_model_combo = QComboBox()
        self.image_model_combo.setEditable(True)
        for m in DEFAULT_IMAGE_MODELS:
            self.image_model_combo.addItem(m)
        api_form.addRow("Model tạo Ảnh (Gemini):", self.image_model_combo)

        self.helper_model_edit = QLineEdit()
        self.helper_model_edit.setPlaceholderText("gemini-3.5-flash")
        api_form.addRow("Model kịch bản / Prompt:", self.helper_model_edit)

        self.tts_model_edit = QLineEdit()
        self.tts_model_edit.setPlaceholderText("gemini-2.5-flash-preview-tts")
        api_form.addRow("Model TTS (Gemini):", self.tts_model_edit)

        self.default_voice_combo = QComboBox()
        for label, vid in DEFAULT_VIETNAMESE_VOICES:
            self.default_voice_combo.addItem(label, vid)
        api_form.addRow("Giọng đọc mặc định:", self.default_voice_combo)

        el_row = QHBoxLayout()
        el_row.setSpacing(8)
        self.elevenlabs_key_edit = QLineEdit()
        self.elevenlabs_key_edit.setEchoMode(QLineEdit.Password)
        self.elevenlabs_key_edit.setPlaceholderText("Tùy chọn — ElevenLabs API Key (hoặc ELEVENLABS_API_KEY)")
        self.toggle_el_btn = QPushButton("👁 Hiện")
        self.toggle_el_btn.setCheckable(True)
        self.toggle_el_btn.toggled.connect(
            lambda c: self._toggle_echo_visibility(self.elevenlabs_key_edit, self.toggle_el_btn, c)
        )
        self.elevenlabs_model_edit = QLineEdit()
        self.elevenlabs_model_edit.setPlaceholderText("eleven_multilingual_v2")
        el_row.addWidget(self.elevenlabs_key_edit, 2)
        el_row.addWidget(self.toggle_el_btn)
        el_row.addWidget(self.elevenlabs_model_edit, 1)
        api_form.addRow("ElevenLabs TTS (Tùy chọn):", el_row)

        local_tts_row = QHBoxLayout()
        local_tts_row.setSpacing(8)
        self.local_tts_url_edit = QLineEdit()
        self.local_tts_url_edit.setPlaceholderText("URL Local F5-TTS / VietTTS HTTP (vd: http://127.0.0.1:8000)")
        self.local_tts_mode_combo = QComboBox()
        self.local_tts_mode_combo.addItem("F5-TTS FastAPI (multipart)", "f5_fastapi")
        self.local_tts_mode_combo.addItem("Generic JSON POST /tts", "generic_json")
        local_tts_row.addWidget(self.local_tts_url_edit, 2)
        local_tts_row.addWidget(self.local_tts_mode_combo, 1)
        api_form.addRow("Local Voice Clone (0đ):", local_tts_row)

        body_layout.addWidget(api_group)

        # 1b. ComfyUI Free High-Quality Anime Card
        comfy_group = QGroupBox("Cấu hình ComfyUI Miễn phí (Local RTX / Google Colab T4)")
        comfy_form = QFormLayout(comfy_group)
        comfy_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        comfy_form.setSpacing(10)

        comfy_url_row = QHBoxLayout()
        comfy_url_row.setSpacing(8)
        self.comfyui_url_edit = QLineEdit()
        self.comfyui_url_edit.setPlaceholderText(
            "http://127.0.0.1:8188 (Local) hoặc https://xxx.trycloudflare.com (Google Colab)"
        )
        self.comfy_test_btn = QPushButton("🔌 Kiểm tra ComfyUI")
        self.comfy_test_btn.setProperty("variant", "soft")
        self.comfy_test_btn.setCursor(Qt.PointingHandCursor)
        self.comfy_test_btn.clicked.connect(self._test_comfyui)
        self.comfy_tools_btn = QPushButton("📂 Mở Colab && Hướng dẫn")
        self.comfy_tools_btn.setCursor(Qt.PointingHandCursor)
        self.comfy_tools_btn.clicked.connect(self._open_comfyui_tools)
        comfy_url_row.addWidget(self.comfyui_url_edit, 1)
        comfy_url_row.addWidget(self.comfy_test_btn)
        comfy_url_row.addWidget(self.comfy_tools_btn)
        comfy_form.addRow("ComfyUI URL:", comfy_url_row)

        ckpt_row = QHBoxLayout()
        ckpt_row.setSpacing(8)
        self.comfyui_ckpt_combo = QComboBox()
        self.comfyui_ckpt_combo.setEditable(True)
        if self.comfyui_ckpt_combo.lineEdit() is not None:
            self.comfyui_ckpt_combo.lineEdit().setPlaceholderText(
                "Để trống = tự chọn model Anime tốt nhất (Animagine / Illustrious)"
            )
        self.comfy_ckpt_btn = QPushButton("🔄 Tải Checkpoint")
        self.comfy_ckpt_btn.setCursor(Qt.PointingHandCursor)
        self.comfy_ckpt_btn.clicked.connect(self._load_comfyui_checkpoints)
        ckpt_row.addWidget(self.comfyui_ckpt_combo, 1)
        ckpt_row.addWidget(self.comfy_ckpt_btn)
        comfy_form.addRow("Checkpoint (Model):", ckpt_row)

        sdxl_row = QHBoxLayout()
        sdxl_row.setSpacing(6)
        self.comfyui_steps_spin = QSpinBox()
        self.comfyui_steps_spin.setRange(10, 60)
        self.comfyui_steps_spin.setMinimumWidth(68)
        self.comfyui_cfg_spin = QDoubleSpinBox()
        self.comfyui_cfg_spin.setRange(1.0, 15.0)
        self.comfyui_cfg_spin.setSingleStep(0.5)
        self.comfyui_cfg_spin.setDecimals(1)
        self.comfyui_cfg_spin.setMinimumWidth(68)
        self.comfyui_ipa_spin = QDoubleSpinBox()
        self.comfyui_ipa_spin.setRange(0.0, 1.0)
        self.comfyui_ipa_spin.setSingleStep(0.05)
        self.comfyui_ipa_spin.setDecimals(2)
        self.comfyui_ipa_spin.setMinimumWidth(72)
        sdxl_row.addWidget(QLabel("Steps:"))
        sdxl_row.addWidget(self.comfyui_steps_spin)
        sdxl_row.addSpacing(8)
        sdxl_row.addWidget(QLabel("CFG:"))
        sdxl_row.addWidget(self.comfyui_cfg_spin)
        sdxl_row.addSpacing(8)
        sdxl_row.addWidget(QLabel("Khóa mặt IP-Adapter:"))
        sdxl_row.addWidget(self.comfyui_ipa_spin)
        sdxl_row.addStretch()
        comfy_form.addRow("Tham số vẽ (SDXL):", sdxl_row)

        lora_row = QHBoxLayout()
        lora_row.setSpacing(8)
        self.comfyui_lora_combo = QComboBox()
        self.comfyui_lora_combo.setEditable(True)
        if self.comfyui_lora_combo.lineEdit() is not None:
            self.comfyui_lora_combo.lineEdit().setPlaceholderText(
                "Tùy chọn: tên file LoRA (vd: hanfu_xianxia_v2.safetensors)"
            )
        self.comfyui_lora_weight_spin = QDoubleSpinBox()
        self.comfyui_lora_weight_spin.setRange(0.0, 1.5)
        self.comfyui_lora_weight_spin.setSingleStep(0.05)
        self.comfyui_lora_weight_spin.setDecimals(2)
        self.comfyui_lora_weight_spin.setMinimumWidth(80)
        lora_row.addWidget(self.comfyui_lora_combo, 1)
        lora_row.addWidget(QLabel("LoRA Weight:"))
        lora_row.addWidget(self.comfyui_lora_weight_spin)
        comfy_form.addRow("LoRA Phong cách:", lora_row)

        face_row = QHBoxLayout()
        face_row.setSpacing(8)
        self.comfyui_face_mode_combo = QComboBox()
        self.comfyui_face_mode_combo.addItem("Tự động (FaceID → InstantID → IPAdapter)", "auto")
        self.comfyui_face_mode_combo.addItem("FaceID Plus v2", "faceid_plus_v2")
        self.comfyui_face_mode_combo.addItem("InstantID (Siêu khóa mặt)", "instantid")
        self.comfyui_face_mode_combo.addItem("IP-Adapter Plus", "ipadapter_plus")
        self.comfyui_face_weight_spin = QDoubleSpinBox()
        self.comfyui_face_weight_spin.setRange(0.0, 1.5)
        self.comfyui_face_weight_spin.setSingleStep(0.05)
        self.comfyui_face_weight_spin.setDecimals(2)
        self.comfyui_face_weight_spin.setMinimumWidth(72)
        self.comfyui_facedetailer_chk = QCheckBox("Bật FaceDetailer (GPU ≥ 8GB)")
        face_row.addWidget(self.comfyui_face_mode_combo, 1)
        face_row.addWidget(QLabel("Face Weight:"))
        face_row.addWidget(self.comfyui_face_weight_spin)
        comfy_form.addRow("Chế độ Khóa mặt:", face_row)
        comfy_form.addRow("", self.comfyui_facedetailer_chk)

        comfy_hint = QLabel(
            "Miễn phí 100% — Không cần Billing: Chạy file tools/comfyui/ComfyUI_Anime_Colab_Free.ipynb "
            "trên Google Colab (T4 GPU 16GB) rồi dán link trycloudflare.com vào đây, "
            "hoặc chạy ComfyUI local với cờ --lowvram trên RTX 3050 4GB."
        )
        comfy_hint.setWordWrap(True)
        comfy_hint.setObjectName("MutedLabel")
        comfy_form.addRow("", comfy_hint)

        body_layout.addWidget(comfy_group)

        # 1c. ComfyUI Wan & fal.ai Video Engine Card
        comfy_vid_group = QGroupBox("Video AI Chuyên sâu (ComfyUI Wan 2.1/2.2 Cloud 0đ && fal.ai Kling)")
        comfy_vid_form = QFormLayout(comfy_vid_group)
        comfy_vid_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        comfy_vid_form.setSpacing(10)

        vid_url_row = QHBoxLayout()
        vid_url_row.setSpacing(8)
        self.comfyui_video_url_edit = QLineEdit()
        self.comfyui_video_url_edit.setPlaceholderText(
            "Để trống = dùng chung ComfyUI URL ở trên (hoặc dán link RunPod/Colab Wan riêng)"
        )
        self.comfy_vid_test_btn = QPushButton("🔌 Kiểm tra Wan/Lip-Sync")
        self.comfy_vid_test_btn.setProperty("variant", "soft")
        self.comfy_vid_test_btn.setCursor(Qt.PointingHandCursor)
        self.comfy_vid_test_btn.clicked.connect(self._test_comfyui_video)
        vid_url_row.addWidget(self.comfyui_video_url_edit, 1)
        vid_url_row.addWidget(self.comfy_vid_test_btn)
        comfy_vid_form.addRow("ComfyUI Video URL:", vid_url_row)

        wan_model_row = QHBoxLayout()
        wan_model_row.setSpacing(8)
        self.comfyui_wan_model_combo = QComboBox()
        self.comfyui_wan_model_combo.setEditable(True)
        for m in (
            "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors",
            "wan2.1_i2v_720p_14B_fp8_e4m3fn.safetensors",
            "wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors",
        ):
            self.comfyui_wan_model_combo.addItem(m)
        self.comfyui_wan_preset_combo = QComboBox()
        self.comfyui_wan_preset_combo.addItem("Wan 2.1 I2V (CLIP Vision)", "wan21_i2v")
        self.comfyui_wan_preset_combo.addItem("Wan 2.2 I2V", "wan22_i2v")
        wan_model_row.addWidget(self.comfyui_wan_model_combo, 2)
        wan_model_row.addWidget(self.comfyui_wan_preset_combo, 1)
        comfy_vid_form.addRow("Model & Kiểu Wan:", wan_model_row)

        wan_param_row = QHBoxLayout()
        wan_param_row.setSpacing(8)
        self.comfyui_wan_steps_spin = QSpinBox()
        self.comfyui_wan_steps_spin.setRange(4, 60)
        self.comfyui_wan_cfg_spin = QDoubleSpinBox()
        self.comfyui_wan_cfg_spin.setRange(1.0, 15.0)
        self.comfyui_wan_cfg_spin.setSingleStep(0.5)
        self.comfyui_wan_shift_spin = QDoubleSpinBox()
        self.comfyui_wan_shift_spin.setRange(1.0, 20.0)
        self.comfyui_wan_shift_spin.setSingleStep(0.5)
        wan_param_row.addWidget(QLabel("Steps:"))
        wan_param_row.addWidget(self.comfyui_wan_steps_spin)
        wan_param_row.addWidget(QLabel("CFG:"))
        wan_param_row.addWidget(self.comfyui_wan_cfg_spin)
        wan_param_row.addWidget(QLabel("Flow Shift:"))
        wan_param_row.addWidget(self.comfyui_wan_shift_spin)
        wan_param_row.addStretch()
        comfy_vid_form.addRow("Tham số Wan:", wan_param_row)

        fal_vid_row = QHBoxLayout()
        fal_vid_row.setSpacing(8)
        self.fal_video_model_combo = QComboBox()
        self.fal_video_model_combo.setEditable(True)
        for m in (
            "fal-ai/kling-video/v2.1/standard/image-to-video",
            "fal-ai/wan-i2v",
            "fal-ai/kling-video/v1.6/pro/image-to-video",
        ):
            self.fal_video_model_combo.addItem(m)
        self.fal_start_end_model_combo = QComboBox()
        self.fal_start_end_model_combo.setEditable(True)
        for m in (
            "fal-ai/kling-video/v1.6/pro/image-to-video",
            "fal-ai/wan-flf2v",
        ):
            self.fal_start_end_model_combo.addItem(m)
        fal_vid_row.addWidget(QLabel("I2V:"))
        fal_vid_row.addWidget(self.fal_video_model_combo, 1)
        fal_vid_row.addWidget(QLabel("Start-End:"))
        fal_vid_row.addWidget(self.fal_start_end_model_combo, 1)
        comfy_vid_form.addRow("Model fal.ai Video:", fal_vid_row)

        ls_row = QHBoxLayout()
        ls_row.setSpacing(8)
        self.lipsync_backend_combo = QComboBox()
        self.lipsync_backend_combo.addItem("ComfyUI LatentSync (Miễn phí 0đ)", "comfyui_latentsync")
        self.lipsync_backend_combo.addItem("fal.ai LatentSync (API nhanh)", "fal_latentsync")
        self.fal_lipsync_model_combo = QComboBox()
        self.fal_lipsync_model_combo.setEditable(True)
        for m in ("fal-ai/latentsync", "fal-ai/sync-lipsync"):
            self.fal_lipsync_model_combo.addItem(m)
        ls_row.addWidget(self.lipsync_backend_combo, 1)
        ls_row.addWidget(QLabel("fal Model:"))
        ls_row.addWidget(self.fal_lipsync_model_combo, 1)
        comfy_vid_form.addRow("Lip-Sync Backend:", ls_row)

        body_layout.addWidget(comfy_vid_group)

        # 2. Local System & Performance Card
        sys_group = QGroupBox("Lưu trữ, Hàng đợi && FFmpeg cục bộ")
        sys_form = QFormLayout(sys_group)
        sys_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sys_form.setSpacing(12)

        out_row = QHBoxLayout()
        out_row.setSpacing(8)
        self.output_dir_edit = QLineEdit()
        self.browse_out_btn = QPushButton("📂 Chọn thư mục")
        self.browse_out_btn.setCursor(Qt.PointingHandCursor)
        self.browse_out_btn.clicked.connect(self._browse_output_dir)
        self.open_out_btn = QPushButton("Mở")
        self.open_out_btn.setCursor(Qt.PointingHandCursor)
        self.open_out_btn.clicked.connect(self._open_output_dir)
        out_row.addWidget(self.output_dir_edit, 1)
        out_row.addWidget(self.browse_out_btn)
        out_row.addWidget(self.open_out_btn)
        sys_form.addRow("Thư mục lưu Video:", out_row)

        perf_row = QHBoxLayout()
        perf_row.setSpacing(8)
        self.concurrent_spin = QSpinBox()
        self.concurrent_spin.setRange(1, 5)
        self.concurrent_spin.setMinimumWidth(72)
        self.poll_spin = QSpinBox()
        self.poll_spin.setRange(3, 60)
        self.poll_spin.setSuffix(" giây")
        self.poll_spin.setMinimumWidth(92)
        perf_row.addWidget(QLabel("Luồng song song:"))
        perf_row.addWidget(self.concurrent_spin)
        perf_row.addSpacing(8)
        perf_row.addWidget(QLabel("Chu kỳ kiểm tra:"))
        perf_row.addWidget(self.poll_spin)
        perf_row.addStretch()
        sys_form.addRow("Hiệu năng hàng đợi:", perf_row)

        ff_row = QHBoxLayout()
        ff_row.setSpacing(8)
        self.ffmpeg_edit = QLineEdit()
        self.ffmpeg_edit.setPlaceholderText("Để trống để tự tìm trong bin/ffmpeg.exe hoặc PATH")
        self.ffmpeg_edit.textChanged.connect(
            lambda _txt: self._refresh_ffmpeg_status(self._build_temp_config())
        )
        self.browse_ff_btn = QPushButton("📂 Chọn ffmpeg.exe")
        self.browse_ff_btn.setCursor(Qt.PointingHandCursor)
        self.browse_ff_btn.clicked.connect(self._browse_ffmpeg)
        ff_row.addWidget(self.ffmpeg_edit, 1)
        ff_row.addWidget(self.browse_ff_btn)
        sys_form.addRow("Đường dẫn FFmpeg:", ff_row)

        self.ffmpeg_status_label = QLabel("")
        self.ffmpeg_status_label.setWordWrap(True)
        sys_form.addRow("Trạng thái FFmpeg:", self.ffmpeg_status_label)

        body_layout.addWidget(sys_group)

        # 3. Music Remix / Style Transfer Card (Optional)
        music_group = QGroupBox("Cấu hình Remix / Đổi thể loại Nhạc (Tùy chọn)")
        music_form = QFormLayout(music_group)
        music_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        music_form.setSpacing(10)

        self.music_model_combo = QComboBox()
        self.music_model_combo.setEditable(True)
        for m in ("lyria-3-clip-preview", "lyria-3.5", "lyria-3-pro-preview"):
            self.music_model_combo.addItem(m)
        music_form.addRow("Model nhạc Google Lyria:", self.music_model_combo)

        fal_row = QHBoxLayout()
        fal_row.setSpacing(8)
        self.fal_key_edit = QLineEdit()
        self.fal_key_edit.setEchoMode(QLineEdit.Password)
        self.fal_key_edit.setPlaceholderText("Tùy chọn — API Key fal.ai để chạy ACE-Step Audio-to-Audio")
        self.toggle_fal_btn = QPushButton("👁 Hiện")
        self.toggle_fal_btn.setCheckable(True)
        self.toggle_fal_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_fal_btn.toggled.connect(
            lambda checked: self._toggle_echo_visibility(self.fal_key_edit, self.toggle_fal_btn, checked)
        )
        fal_row.addWidget(self.fal_key_edit, 1)
        fal_row.addWidget(self.toggle_fal_btn)
        music_form.addRow("fal.ai API Key:", fal_row)

        suno_row = QHBoxLayout()
        suno_row.setSpacing(8)
        self.suno_base_edit = QLineEdit()
        self.suno_base_edit.setPlaceholderText("URL Suno API riêng (tách biệt Google Ultra)")
        self.suno_key_edit = QLineEdit()
        self.suno_key_edit.setEchoMode(QLineEdit.Password)
        self.suno_key_edit.setPlaceholderText("Suno API Key")
        self.toggle_suno_btn = QPushButton("👁 Hiện")
        self.toggle_suno_btn.setCheckable(True)
        self.toggle_suno_btn.setCursor(Qt.PointingHandCursor)
        self.toggle_suno_btn.toggled.connect(
            lambda checked: self._toggle_echo_visibility(self.suno_key_edit, self.toggle_suno_btn, checked)
        )
        suno_row.addWidget(self.suno_base_edit, 1)
        suno_row.addWidget(self.suno_key_edit, 1)
        suno_row.addWidget(self.toggle_suno_btn)
        music_form.addRow("Suno API (Tùy chọn):", suno_row)

        self.local_acestep_edit = QLineEdit()
        self.local_acestep_edit.setPlaceholderText(
            "Tùy chọn — lệnh CLI local, vd: python acestep.py --in {input} --out {output} --tags \"{tags}\""
        )
        music_form.addRow("Lệnh Local ACE-Step CLI:", self.local_acestep_edit)

        body_layout.addWidget(music_group)
        body_layout.addStretch()

        for cb in (
            self.engine_combo,
            self.model_combo,
            self.image_provider_combo,
            self.pollinations_model_combo,
            self.image_model_combo,
            self.default_voice_combo,
            self.local_tts_mode_combo,
            self.comfyui_ckpt_combo,
            self.comfyui_lora_combo,
            self.comfyui_face_mode_combo,
            self.comfyui_wan_model_combo,
            self.comfyui_wan_preset_combo,
            self.fal_video_model_combo,
            self.fal_start_end_model_combo,
            self.lipsync_backend_combo,
            self.fal_lipsync_model_combo,
            self.music_model_combo,
        ):
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(10)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        # Save bar pinned at bottom
        action_bar = QFrame()
        action_bar.setObjectName("ActionBar")
        save_row = QHBoxLayout(action_bar)
        save_row.setContentsMargins(14, 10, 14, 10)
        save_hint = QLabel("Cài đặt được lưu cục bộ tại data/config.json")
        save_hint.setObjectName("MutedLabel")
        save_row.addWidget(save_hint)
        save_row.addStretch()
        self.save_btn = QPushButton("💾 Lưu cài đặt")
        self.save_btn.setProperty("variant", "success")
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.clicked.connect(self._save)
        save_row.addWidget(self.save_btn)
        root.addWidget(action_bar)

        self.load_from_config(self.config)

    def load_from_config(self, cfg: AppConfig) -> None:
        """Populate controls from AppConfig."""
        self.config = cfg
        self.api_key_edit.setText(cfg.api_key)

        idx = self.engine_combo.findData(cfg.engine)
        if idx >= 0:
            self.engine_combo.setCurrentIndex(idx)

        self.model_combo.setCurrentText(cfg.model)
        ip_idx = self.image_provider_combo.findData(cfg.image_provider)
        self.image_provider_combo.setCurrentIndex(ip_idx if ip_idx >= 0 else 0)
        self.pollinations_model_combo.setCurrentText(cfg.pollinations_model or "flux")
        self.comfyui_url_edit.setText(cfg.comfyui_url or "http://127.0.0.1:8188")
        self.comfyui_ckpt_combo.setCurrentText(cfg.comfyui_checkpoint or "")
        self.comfyui_steps_spin.setValue(cfg.comfyui_steps)
        self.comfyui_cfg_spin.setValue(cfg.comfyui_cfg)
        self.comfyui_ipa_spin.setValue(cfg.comfyui_ipadapter_weight)
        self.comfyui_lora_combo.setCurrentText(getattr(cfg, "comfyui_lora_name", "") or "")
        self.comfyui_lora_weight_spin.setValue(float(getattr(cfg, "comfyui_lora_weight", 0.75)))
        f_idx = self.comfyui_face_mode_combo.findData(getattr(cfg, "comfyui_face_mode", "auto"))
        self.comfyui_face_mode_combo.setCurrentIndex(f_idx if f_idx >= 0 else 0)
        self.comfyui_face_weight_spin.setValue(float(getattr(cfg, "comfyui_face_weight", 0.70)))
        self.comfyui_facedetailer_chk.setChecked(bool(getattr(cfg, "comfyui_enable_facedetailer", False)))
        self.comfyui_video_url_edit.setText(getattr(cfg, "comfyui_video_url", "") or "")
        self.comfyui_wan_model_combo.setCurrentText(
            getattr(cfg, "comfyui_wan_model", "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors")
        )
        wp_idx = self.comfyui_wan_preset_combo.findData(getattr(cfg, "comfyui_wan_preset", "wan21_i2v"))
        self.comfyui_wan_preset_combo.setCurrentIndex(wp_idx if wp_idx >= 0 else 0)
        self.comfyui_wan_steps_spin.setValue(int(getattr(cfg, "comfyui_wan_steps", 20)))
        self.comfyui_wan_cfg_spin.setValue(float(getattr(cfg, "comfyui_wan_cfg", 6.0)))
        self.comfyui_wan_shift_spin.setValue(float(getattr(cfg, "comfyui_wan_shift", 8.0)))
        self.fal_video_model_combo.setCurrentText(
            getattr(cfg, "fal_video_model", "fal-ai/kling-video/v2.1/standard/image-to-video")
        )
        self.fal_start_end_model_combo.setCurrentText(
            getattr(cfg, "fal_start_end_model", "fal-ai/kling-video/v1.6/pro/image-to-video")
        )
        ls_idx = self.lipsync_backend_combo.findData(getattr(cfg, "lipsync_backend", "comfyui_latentsync"))
        self.lipsync_backend_combo.setCurrentIndex(ls_idx if ls_idx >= 0 else 0)
        self.fal_lipsync_model_combo.setCurrentText(
            getattr(cfg, "fal_lipsync_model", "fal-ai/latentsync")
        )
        self.image_model_combo.setCurrentText(cfg.image_model)
        self.helper_model_edit.setText(cfg.prompt_helper_model)
        self.tts_model_edit.setText(cfg.tts_model)
        v_idx = self.default_voice_combo.findData(cfg.default_voice_id)
        if v_idx >= 0:
            self.default_voice_combo.setCurrentIndex(v_idx)
        self.elevenlabs_key_edit.setText(getattr(cfg, "elevenlabs_api_key", "") or "")
        self.elevenlabs_model_edit.setText(getattr(cfg, "elevenlabs_model_id", "eleven_multilingual_v2") or "eleven_multilingual_v2")
        self.local_tts_url_edit.setText(getattr(cfg, "local_tts_url", "") or "")
        lt_idx = self.local_tts_mode_combo.findData(getattr(cfg, "local_tts_mode", "f5_fastapi"))
        self.local_tts_mode_combo.setCurrentIndex(lt_idx if lt_idx >= 0 else 0)
        self.output_dir_edit.setText(cfg.output_dir)
        self.concurrent_spin.setValue(cfg.max_concurrent)
        self.poll_spin.setValue(cfg.poll_interval)
        self.ffmpeg_edit.setText(cfg.ffmpeg_path)
        self.music_model_combo.setCurrentText(cfg.music_model)
        self.fal_key_edit.setText(cfg.fal_api_key)
        self.suno_base_edit.setText(cfg.suno_api_base)
        self.suno_key_edit.setText(cfg.suno_api_key)
        self.local_acestep_edit.setText(cfg.local_acestep_cmd)
        self._refresh_ffmpeg_status(cfg)

    def _refresh_ffmpeg_status(self, cfg: AppConfig) -> None:
        resolved = resolve_ffmpeg_path(cfg)
        if resolved:
            self.ffmpeg_status_label.setText(f"✅ Đã sẵn sàng: {resolved}")
            self.ffmpeg_status_label.setStyleSheet("color: #34D399; font-weight: 600;")
        else:
            self.ffmpeg_status_label.setText(
                "⚠️ Chưa tìm thấy FFmpeg (chỉ ảnh hưởng tính năng ghép video & trích frame cuối). "
                "Bạn có thể copy ffmpeg.exe vào thư mục bin\\ffmpeg.exe hoặc chạy: winget install Gyan.FFmpeg"
            )
            self.ffmpeg_status_label.setStyleSheet("color: #FBBF24;")

    @staticmethod
    def _toggle_echo_visibility(edit: QLineEdit, btn: QPushButton, checked: bool) -> None:
        edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        btn.setText("🙈 Ẩn" if checked else "👁 Hiện")

    def _toggle_key_visibility(self, checked: bool) -> None:
        self._toggle_echo_visibility(self.api_key_edit, self.toggle_key_btn, checked)

    def stop_workers(self) -> None:
        """Cancel and wait briefly for background settings checks before exit."""
        for attr in (
            "_test_worker",
            "_models_worker",
            "_comfy_test_worker",
            "_comfy_ckpt_worker",
            "_comfy_vid_test_worker",
        ):
            worker = getattr(self, attr, None)
            if worker is not None:
                try:
                    if worker.isRunning():
                        worker.request_cancel()
                        worker.wait(1500)
                except RuntimeError:
                    pass
                setattr(self, attr, None)

    def _on_engine_changed(self) -> None:
        eng = str(self.engine_combo.currentData() or "interactions")
        current_model = self.model_combo.currentText().strip()
        if eng == "interactions" and current_model.startswith("veo-"):
            self.model_combo.setCurrentText("gemini-omni-1.2-flash")
        elif eng == "veo" and current_model.startswith("gemini-omni"):
            self.model_combo.setCurrentText("veo-3.1-generate-001")

    def _build_temp_config(self) -> AppConfig:
        return AppConfig(
            api_key=self.api_key_edit.text().strip(),
            engine=str(self.engine_combo.currentData() or "interactions"),
            model=self.model_combo.currentText().strip() or "gemini-omni-1.2-flash",
            image_provider=str(self.image_provider_combo.currentData() or "pollinations_free"),
            image_model=self.image_model_combo.currentText().strip() or DEFAULT_IMAGE_MODELS[0],
            pollinations_model=self.pollinations_model_combo.currentText().strip() or "flux",
            comfyui_url=self.comfyui_url_edit.text().strip() or "http://127.0.0.1:8188",
            comfyui_checkpoint=self.comfyui_ckpt_combo.currentText().strip(),
            comfyui_steps=self.comfyui_steps_spin.value(),
            comfyui_cfg=self.comfyui_cfg_spin.value(),
            comfyui_ipadapter_weight=self.comfyui_ipa_spin.value(),
            comfyui_lora_name=self.comfyui_lora_combo.currentText().strip(),
            comfyui_lora_weight=self.comfyui_lora_weight_spin.value(),
            comfyui_face_mode=str(self.comfyui_face_mode_combo.currentData() or "auto"),
            comfyui_face_weight=self.comfyui_face_weight_spin.value(),
            comfyui_enable_facedetailer=self.comfyui_facedetailer_chk.isChecked(),
            comfyui_video_url=self.comfyui_video_url_edit.text().strip(),
            comfyui_wan_model=self.comfyui_wan_model_combo.currentText().strip()
            or "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors",
            comfyui_wan_preset=str(self.comfyui_wan_preset_combo.currentData() or "wan21_i2v"),
            comfyui_wan_steps=self.comfyui_wan_steps_spin.value(),
            comfyui_wan_cfg=self.comfyui_wan_cfg_spin.value(),
            comfyui_wan_shift=self.comfyui_wan_shift_spin.value(),
            prompt_helper_model=self.helper_model_edit.text().strip() or "gemini-3.5-flash",
            tts_model=self.tts_model_edit.text().strip() or "gemini-2.5-flash-preview-tts",
            default_voice_id=str(self.default_voice_combo.currentData() or "vi-VN-NamMinhNeural"),
            elevenlabs_api_key=self.elevenlabs_key_edit.text().strip(),
            elevenlabs_model_id=self.elevenlabs_model_edit.text().strip() or "eleven_multilingual_v2",
            local_tts_url=self.local_tts_url_edit.text().strip(),
            local_tts_mode=str(self.local_tts_mode_combo.currentData() or "f5_fastapi"),
            music_model=self.music_model_combo.currentText().strip() or "lyria-3-clip-preview",
            fal_api_key=self.fal_key_edit.text().strip(),
            fal_video_model=self.fal_video_model_combo.currentText().strip()
            or "fal-ai/kling-video/v2.1/standard/image-to-video",
            fal_start_end_model=self.fal_start_end_model_combo.currentText().strip()
            or "fal-ai/kling-video/v1.6/pro/image-to-video",
            lipsync_backend=str(self.lipsync_backend_combo.currentData() or "comfyui_latentsync"),
            fal_lipsync_model=self.fal_lipsync_model_combo.currentText().strip() or "fal-ai/latentsync",
            suno_api_base=self.suno_base_edit.text().strip(),
            suno_api_key=self.suno_key_edit.text().strip(),
            local_acestep_cmd=self.local_acestep_edit.text().strip(),
            default_style_preset=self.config.default_style_preset,
            output_dir=self.output_dir_edit.text().strip() or self.config.output_dir,
            ffmpeg_path=self.ffmpeg_edit.text().strip(),
            max_concurrent=self.concurrent_spin.value(),
            poll_interval=self.poll_spin.value(),
            default_aspect_ratio=self.config.default_aspect_ratio,
            default_duration=self.config.default_duration,
            default_resolution=self.config.default_resolution,
        )

    def _test_connection(self) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            return
        temp_cfg = self._build_temp_config()
        self.test_btn.setEnabled(False)
        self.test_btn.setText("⏳ Đang kiểm tra...")

        service = GeminiVideoService(temp_cfg)
        self._test_worker = AsyncCallThread(service.test_connection, parent=self)
        self._test_worker.finished_ok.connect(self._on_test_done)
        self._test_worker.finished_err.connect(lambda err: self._on_test_done((False, err)))
        self._test_worker.start()

    def _on_test_done(self, result: tuple[bool, str]) -> None:
        self.test_btn.setEnabled(True)
        self.test_btn.setText("🔌 Kiểm tra kết nối")
        ok, msg = result
        if ok:
            QMessageBox.information(self, "Kết nối thành công", msg)
        else:
            QMessageBox.warning(self, "Kết nối thất bại", msg)

    def _load_models(self) -> None:
        if self._models_worker is not None and self._models_worker.isRunning():
            return
        temp_cfg = self._build_temp_config()
        self.refresh_models_btn.setEnabled(False)
        self.refresh_models_btn.setText("⏳ Đang tải...")

        def fetch_all() -> tuple[list[str], list[str]]:
            video_models = GeminiVideoService(temp_cfg).list_video_models()
            image_models = GeminiImageProvider(temp_cfg).list_image_models()
            return video_models, image_models

        self._models_worker = AsyncCallThread(fetch_all, parent=self)
        self._models_worker.finished_ok.connect(self._on_models_loaded)
        self._models_worker.finished_err.connect(self._on_models_err)
        self._models_worker.start()

    def _on_models_loaded(self, payload: tuple[list[str], list[str]]) -> None:
        self.refresh_models_btn.setEnabled(True)
        self.refresh_models_btn.setText("🔄 Tải danh sách Model")
        video_models, image_models = payload

        current_v = self.model_combo.currentText().strip()
        self.model_combo.clear()
        for m in video_models:
            self.model_combo.addItem(m)
        if current_v:
            self.model_combo.setCurrentText(current_v)

        current_i = self.image_model_combo.currentText().strip()
        self.image_model_combo.clear()
        for m in image_models:
            self.image_model_combo.addItem(m)
        if current_i:
            self.image_model_combo.setCurrentText(current_i)

    def _on_models_err(self, err: str) -> None:
        self.refresh_models_btn.setEnabled(True)
        self.refresh_models_btn.setText("🔄 Tải danh sách Model")
        QMessageBox.warning(self, "Lỗi tải model", err)

    def _test_comfyui(self) -> None:
        if self._comfy_test_worker is not None and self._comfy_test_worker.isRunning():
            return
        temp_cfg = self._build_temp_config()
        self.comfy_test_btn.setEnabled(False)
        self.comfy_test_btn.setText("⏳ Đang kiểm tra...")

        provider = ComfyUIImageProvider(temp_cfg)
        self._comfy_test_worker = AsyncCallThread(provider.test_connection, parent=self)
        self._comfy_test_worker.finished_ok.connect(self._on_comfy_test_done)
        self._comfy_test_worker.finished_err.connect(
            lambda err: self._on_comfy_test_done((False, err))
        )
        self._comfy_test_worker.start()

    def _on_comfy_test_done(self, result: tuple[bool, str]) -> None:
        self.comfy_test_btn.setEnabled(True)
        self.comfy_test_btn.setText("🔌 Kiểm tra ComfyUI")
        ok, msg = result
        if ok:
            QMessageBox.information(self, "ComfyUI đã sẵn sàng", msg)
        else:
            QMessageBox.warning(self, "Không kết nối được ComfyUI", msg)

    def _load_comfyui_checkpoints(self) -> None:
        if self._comfy_ckpt_worker is not None and self._comfy_ckpt_worker.isRunning():
            return
        temp_cfg = self._build_temp_config()
        self.comfy_ckpt_btn.setEnabled(False)
        self.comfy_ckpt_btn.setText("⏳ Đang tải...")

        provider = ComfyUIImageProvider(temp_cfg)

        def fetch_models() -> tuple[list[str], list[str]]:
            caps = ComfyUICapabilityService.probe(temp_cfg.comfyui_url, timeout=10, force_refresh=True)
            ckpts = caps.checkpoints or provider.list_checkpoints(force_refresh=True)
            return ckpts, caps.loras

        self._comfy_ckpt_worker = AsyncCallThread(fetch_models, parent=self)
        self._comfy_ckpt_worker.finished_ok.connect(self._on_comfy_ckpts_loaded)
        self._comfy_ckpt_worker.finished_err.connect(self._on_comfy_ckpts_err)
        self._comfy_ckpt_worker.start()

    def _on_comfy_ckpts_loaded(self, payload: object) -> None:
        self.comfy_ckpt_btn.setEnabled(True)
        self.comfy_ckpt_btn.setText("🔄 Tải Checkpoint")
        if isinstance(payload, tuple) and len(payload) == 2:
            checkpoints, loras = payload
        else:
            checkpoints, loras = list(payload or []), []
        current = self.comfyui_ckpt_combo.currentText().strip()
        self.comfyui_ckpt_combo.clear()
        self.comfyui_ckpt_combo.addItem("")
        for ckpt in checkpoints:
            self.comfyui_ckpt_combo.addItem(ckpt)
        if current:
            self.comfyui_ckpt_combo.setCurrentText(current)

        cur_lora = self.comfyui_lora_combo.currentText().strip()
        self.comfyui_lora_combo.clear()
        self.comfyui_lora_combo.addItem("")
        for lora in loras:
            self.comfyui_lora_combo.addItem(lora)
        if cur_lora:
            self.comfyui_lora_combo.setCurrentText(cur_lora)

        if not checkpoints:
            QMessageBox.warning(
                self,
                "Chưa có Checkpoint",
                "ComfyUI đã kết nối nhưng thư mục models/checkpoints/ đang trống.",
            )

    def _on_comfy_ckpts_err(self, err: str) -> None:
        self.comfy_ckpt_btn.setEnabled(True)
        self.comfy_ckpt_btn.setText("🔄 Tải Checkpoint")
        QMessageBox.warning(self, "Lỗi tải Checkpoint ComfyUI", err)

    def _test_comfyui_video(self) -> None:
        if self._comfy_vid_test_worker is not None and self._comfy_vid_test_worker.isRunning():
            return
        temp_cfg = self._build_temp_config()
        self.comfy_vid_test_btn.setEnabled(False)
        self.comfy_vid_test_btn.setText("⏳ Đang kiểm tra...")
        svc = ComfyUIVideoService(temp_cfg)
        self._comfy_vid_test_worker = AsyncCallThread(svc.test_connection, parent=self)
        self._comfy_vid_test_worker.finished_ok.connect(self._on_comfy_vid_test_done)
        self._comfy_vid_test_worker.finished_err.connect(
            lambda err: self._on_comfy_vid_test_done((False, err))
        )
        self._comfy_vid_test_worker.start()

    def _on_comfy_vid_test_done(self, result: tuple[bool, str]) -> None:
        self.comfy_vid_test_btn.setEnabled(True)
        self.comfy_vid_test_btn.setText("🔌 Kiểm tra Wan/Lip-Sync")
        ok, msg = result
        if ok:
            QMessageBox.information(self, "ComfyUI Video sẵn sàng", msg)
        else:
            QMessageBox.warning(self, "Kiểm tra ComfyUI Video", msg)

    def _open_comfyui_tools(self) -> None:
        tools_dir = PROJECT_ROOT / "tools" / "comfyui"
        tools_dir.mkdir(parents=True, exist_ok=True)
        open_path_safely(self, tools_dir)

    def _browse_output_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu Video", self.output_dir_edit.text())
        if folder:
            self.output_dir_edit.setText(folder)

    def _open_output_dir(self) -> None:
        out = Path(self.output_dir_edit.text().strip() or self.config.output_dir)
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Không tạo được thư mục", f"{out}\n\n{exc}")
            return
        open_path_safely(self, out)

    def _browse_ffmpeg(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn ffmpeg.exe", "", "Executable (*.exe);;Tất cả (*.*)"
        )
        if path:
            self.ffmpeg_edit.setText(path)
            self._refresh_ffmpeg_status(self._build_temp_config())

    def _save(self) -> None:
        updated = self._build_temp_config()
        if updated.comfyui_url and not updated.comfyui_url.startswith(("http://", "https://")):
            QMessageBox.warning(self, "URL không hợp lệ", "URL ComfyUI phải bắt đầu bằng http:// hoặc https://")
            return
        if updated.comfyui_video_url and not updated.comfyui_video_url.startswith(("http://", "https://")):
            QMessageBox.warning(self, "URL không hợp lệ", "ComfyUI Video URL phải bắt đầu bằng http:// hoặc https://")
            return
        if updated.suno_api_base and not updated.suno_api_base.startswith(("http://", "https://")):
            QMessageBox.warning(self, "URL không hợp lệ", "Suno API Base URL phải bắt đầu bằng http:// hoặc https://")
            return
        if updated.local_tts_url and not updated.local_tts_url.startswith(("http://", "https://")):
            QMessageBox.warning(self, "URL không hợp lệ", "Local TTS URL phải bắt đầu bằng http:// hoặc https://")
            return
        try:
            save_config(updated)
        except Exception as exc:
            QMessageBox.warning(self, "Lỗi lưu cài đặt", f"Không thể ghi cấu hình:\n{exc}")
            return
        self.config = updated
        self._refresh_ffmpeg_status(updated)
        self.settings_saved.emit(updated)
        QMessageBox.information(self, "Đã lưu", "Đã lưu cài đặt thành công.")
