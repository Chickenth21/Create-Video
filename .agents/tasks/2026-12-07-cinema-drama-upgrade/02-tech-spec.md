# Tech Spec: Nâng Cấp Toàn Diện Pipeline Sản Xuất Phim Ngắn AI Cổ Trang Tiên Hiệp / Live-Action 9:16 (5 Phases)

## 1. Tóm Tắt Giải Pháp Kỹ Thuật
- **Mục tiêu:** Nâng cấp ứng dụng *Gemini Video Studio — AI Short Drama Studio* theo **5 Phases tuần tự, kiểm định độc lập** để sản xuất phim ngắn AI Cổ trang Tiên hiệp / Live-Action `9:16` (`1080×1920 @ 30–60fps`) trên kiến trúc **Hybrid Compute** (Local RTX 3050 4GB VRAM + Remote ComfyUI GPU Cloud URL + Serverless fal.ai API + Local/Cloud TTS HTTP), **0 cài thêm pip package** ngoài `.venv` hiện có, **không chạm `.env*`**, **tương thích ngược 100% dữ liệu `data/`**.
- **Tổng quan 5 Phases:**
  - **Phase 1 (Keyframe Realism & Face-Lock):** Thêm preset `xianxia_liveaction`; xây dựng `ComfyUICapabilityService` (probe 1 lần `/system_stats` + `/object_info` cache 60s); nâng cấp `ComfyUIImageProvider` hỗ trợ LoRA, FaceID Plus v2 / InstantID / FaceDetailer / Multi-Ref + phân nhánh prompt/checkpoint Realistic vs Anime; tách `CharacterProfile` thành **Face Anchor** + **Outfit/Stage Variants** và cho phép mỗi `StoryboardShot` chọn variant.
  - **Phase 2 (Multi-Engine Video):** Tạo `ComfyUIVideoService` (Wan 2.1/2.2 I2V & First-Last Frame) và `FalVideoService` (REST Queue `queue.fal.run` cho Kling/Wan thuần `requests`); nâng cấp `TaskQueueManager` định tuyến đa engine và sửa `_prepare_task_for_retry()`; cập nhật `SettingsPanel`, `StoryboardPanel`, `StartEndPanel` và xin ngoại lệ tối thiểu 2 hàm ở `MainWindow`.
  - **Phase 3 (Lip-Sync & Talking-Head):** Tạo `LipSyncService` hỗ trợ ComfyUI (`LatentSync`, `Sonic`, `LivePortrait`) và `fal.ai Lip-Sync`; tiền xử lý audio WAV 16kHz + khớp độ dài video (`ping-pong`/`tpad`); lưu non-destructive (`lipsync_video_path`) và phát hiện audio mới (`lipsync_audio_sig`); tích hợp vào `AutoEditPanel` & `build_timeline_from_project()`.
  - **Phase 4 (Hậu kỳ Điện ảnh 9:16):** Nâng cấp `AutoEditService` & `generate_ass_subtitles()` với Color Grading LUT `.cube` (cường độ 0–100%), Upscale/FPS 60fps (`ffmpeg_hq` `minterpolate` / `comfyui_rife`), Karaoke `\kf` (`SubtitleCue.words` + weighted word split), Safe-Zone 9:16 (`MarginV = 24%`, `MarginL = 8%`, `MarginR = 16%`), Character Intro Card thư pháp, kênh SFX theo clip, VFX Overlay (`screen`/`add`/`overlay`), và Outro `"Còn tiếp..."`; stage mọi tài nguyên về tên ASCII trong `work_dir` để miễn nhiễm lỗi path Windows có dấu.
  - **Phase 5 (120 Cảnh, Compilation & TTS Đa Cảm Xúc):** Nới `shots_spin` lên `4–120` với batch chunking 20 cảnh/hồi trong `GeminiScriptProvider`; tối ưu render bảng 120 dòng + debounce JSON editor; nâng cấp `_stitch_segments()` sang **Hierarchical Chunked Stitching (`CHUNK_SIZE = 16`) + `-filter_complex_script`**; tạo `CompilationService` ghép nhiều tập kèm Chapter Card + `.srt` tổng hợp; nâng cấp `TTSProvider` hỗ trợ ElevenLabs API & Local F5-TTS/VietTTS HTTP API.

---

## 2. Biên Bản Đồng Thuận (`BA ↔ Architect`), Hiệu Năng & So Sánh Phương Án

### 2.1. Những điểm BA & Architect đã tự phản biện và chốt (`[ĐÃ CHỐT]`)
1. **Bảo vệ Vùng Cấm `app/ui/widgets/*` & Ngoại lệ tối thiểu `app/ui/main_window.py`:** Giữ bất khả xâm phạm 100% `app/ui/widgets/*` (bao gồm `VideoOptionsBar`, `FlowLayout`, `ImageDropBox`, `AsyncCallThread`, `ElidedLabel`). Chỉ xin Giám đốc ngoại lệ Gate 2 sửa đúng 2 hàm trong `app/ui/main_window.py` (`_on_enqueue_requested` kiểm tra credential theo `task.engine` qua helper `validate_engine_credentials()` ở `app/config.py`, và `_refresh_header_badges` hiển thị nhãn `ComfyUI Wan` / `fal.ai`).
2. **ComfyUI Capability Probing & Bảo vệ Local RTX 3050 4GB VRAM:** Dùng `app/services/comfyui_capability.py` probe tổng hợp 1 lần (cache TTL 60s), tự nhận diện VRAM `< 6GB` tại local để cảnh báo/không tự bật combo nặng (`InstantID + FaceDetailer`, `Wan 14B`, `LatentSync`, `RIFE`). Phân nhánh `ComfyUIImageProvider` bỏ tag anime (`absurdres`) và ưu tiên checkpoint realistic khi preset là `xianxia_liveaction` / `cinematic_real`.
3. **Karaoke ASS & Safe-Zone 9:16:** Mở rộng `SubtitleCue` thêm `words: list[dict[str, Any]]` (Edge-TTS lấy từ `WordBoundary`; Gemini/ElevenLabs/F5-TTS tự tính qua `weighted word split`). Safe-zone 9:16 chốt: `MarginV = int(h * 0.24)`, `MarginL = int(w * 0.08)`, `MarginR = int(w * 0.16)` để né hoàn toàn caption đáy (20–25%) và cột icon phải (15%) của TikTok/Reels.
4. **Chống tràn FFmpeg Windows (120 cảnh & đường dẫn tiếng Việt):** `_stitch_segments()` dùng **Hierarchical Chunked Stitching (`CHUNK_SIZE = 16`)** kết hợp **`-filter_complex_script`** thay cho inline `-filter_complex`. Toàn bộ file đầu vào của filter (`lut.cube`, `vfx`, `sfx`, `font`, `intro_png`) được copy/stage với tên ASCII ngắn vào `work_dir` và chạy FFmpeg với `cwd=str(work_dir)`. Khi bật `ffmpeg_hq` (`minterpolate`), hạ `max_workers` xuống `min(2, ...)` để tránh tràn RAM.
5. **Phạm vi `CompilationService` & `VIDEO_EDIT`:** `CompilationService` chỉ ghép các tập đã xuất MP4 (kiểm tra & báo rõ nếu tập chưa xuất), chuẩn hóa stream đồng bộ + Chapter Card + cộng dồn mốc `.srt`. Giữ `VIDEO_EDIT` và `CHARACTER_SYNC` theo đặc thù Gemini và báo lỗi tiếng Việt rõ ràng nếu người dùng chọn engine khác.

### 2.2. So sánh phương án kỹ thuật
- **Bài toán 1 — Ghép 120 cảnh có chuyển cảnh (`xfade`/`acrossfade`) trên Windows:**
  - *Phương án A (Hiện tại):* Truyền toàn bộ 120 `-i` và inline `-filter_complex` vào 1 tiến trình FFmpeg. → *Nhược:* Chạm giới hạn 32KB command line Windows `CreateProcess`, 120 decoder mở đồng thời gây OOM/crash.
  - *Phương án B (Chọn):* **Hierarchical Chunked Stitching (`CHUNK_SIZE = 16`) + `-filter_complex_script`**. Nhánh `cut` thuần giữ `-f concat -c copy` 1 pass. Nhánh có `fade`/`dissolve` chia nhóm tối đa 16 clip ở tầng 1, sau đó ghép các `chunk_*.mp4` ở tầng 2 (giữ nguyên transition tại biên chunk) và tính lại `actual_schedule` toàn cục. → *Ưu:* Tối đa 16 decoder cùng lúc, file script không giới hạn độ dài, giữ nguyên 100% hiệu ứng chuyển cảnh.
- **Bài toán 2 — Tích hợp `fal.ai` & `F5-TTS/VietTTS` khi cấm cài thêm pip package:**
  - *Phương án A:* Thêm `fal-client` / `gradio_client` / `torch`. → *Nhược:* Vi phạm ràng buộc cứng `0 package mới`.
  - *Phương án B (Chọn):* Gọi thẳng REST Queue API `https://queue.fal.run/...` và HTTP REST `/Gradio API` bằng `requests.Session` sẵn có + encode ảnh base64 Data URI (nén JPEG khi > 1.5MB). → *Ưu:* 0 dependency mới, kiểm soát timeout/cancel từng giây.

### 2.3. Đánh giá hiệu năng (CPU / RAM / GPU / Disk / Network & Cleanup)
- **GPU/VRAM:** Local 4GB VRAM chỉ chạy SD1.5/SDXL `--lowvram` + IP-Adapter nhẹ hoặc FFmpeg; các tác vụ Wan I2V / InstantID+FaceDetailer / LatentSync / RIFE đều có guard VRAM `< 6GB` hướng sang Remote ComfyUI URL hoặc `fal.ai`.
- **RAM & CPU:** `_render_segment` giữ `max_workers=4` ở mode chuẩn và tự giảm còn `2` khi bật `ffmpeg_hq` (`minterpolate`). `shot_table`/`clip_table` 120 dòng dùng `setUpdatesEnabled(False/True)` + icon cache (`256` entries) + debounce sync JSON editor (`800ms`) tránh đơ UI thread.
- **Network:** `ComfyUICapabilityService` cache `/object_info` + `/system_stats` TTL `60s` tránh gọi lặp qua tunnel Cloudflare. `FalVideoService` & `ComfyUIVideoService` dùng `cancel_event.wait(...)` để ngắt sạch polling và gọi `/interrupt` / `cancel_url`.
- **Disk & Cleanup:** Toàn bộ staging ASCII (`work_dir/_work_autoedit_*`, `_work_lipsync_*`, `_work_compile_*`) nằm trong khối `try...finally: shutil.rmtree(work_dir, ignore_errors=True)`. Lip-Sync và Export lưu non-destructive trong `data/projects/<id>/lipsync/` và `exports/`.

---

## 3. Danh Sách File Tạo Mới / Chỉnh Sửa

### 3.1. File Tạo Mới (`[CREATE]`)
- `[CREATE]` `app/services/comfyui_capability.py` — Probe `/system_stats` (VRAM) & `/object_info` (LoRA, FaceID, InstantID, FaceDetailer, Wan, LatentSync, Sonic, LivePortrait, RIFE, VHS_VideoCombine) có cache TTL 60s.
- `[CREATE]` `app/services/comfyui_video_service.py` — Dịch vụ I2V & Start-End Frame qua ComfyUI Wan 2.1/2.2 + helper `upscale_rife()` cho Phase 4.
- `[CREATE]` `app/services/fal_video_service.py` — Dịch vụ I2V & Start-End Frame qua `fal.ai` REST Queue (`queue.fal.run`) thuần `requests`.
- `[CREATE]` `app/services/lipsync_service.py` — Dịch vụ Lip-Sync đa backend (ComfyUI LatentSync/Sonic/LivePortrait + fal.ai Lip-Sync) kèm chuẩn hóa audio WAV 16kHz và đồng bộ thời lượng video.
- `[CREATE]` `app/services/compilation_service.py` — Dịch vụ ghép nhiều tập MP4 kèm màn ngăn chuyển tập (Chapter Card) và gộp `.srt`.
- `[CREATE]` `resources/luts/.gitkeep`, `resources/sfx/.gitkeep`, `resources/vfx/.gitkeep`, `resources/fonts/.gitkeep` — Khung thư mục tài nguyên tĩnh tùy chọn cho Phase 4.
- `[CREATE]` `tests/test_cinema_upgrade.py` — Bộ unit & integration tests (mock network/FFmpeg + offscreen Qt) kiểm chứng toàn bộ 5 Phases.

### 3.2. File Chỉnh Sửa Ngoài Vùng Cấm (`[MODIFY]`)
- `[MODIFY]` `app/config.py` — Mở rộng `AppConfig` + `load_config()` clamp/validate, thêm `get_effective_comfyui_video_url()`, `validate_engine_credentials()`, `get_resources_subdir()`.
- `[MODIFY]` `app/models.py` — Thêm `CharacterVariant`, mở rộng `CharacterProfile` (`face_anchor_paths`, `face_features`, `variants`, `ref_audio_path`, `ref_audio_text`), `StoryboardShot` (`character_variants`, `lipsync_video_path`, `lipsync_enabled`, `lipsync_audio_sig`, `intro_card_name`, `intro_card_title`), `DramaProject` (`last_compilation_path`).
- `[MODIFY]` `app/core/timeline.py` — Mở rộng `SubtitleCue` (`words`), `TimelineClip` (lipsync, sfx, vfx, intro card), `EditTimeline` (lut, upscale_mode, subtitle_style, subtitle_safe_zone, outro_*), cập nhật `build_timeline_from_project()`.
- `[MODIFY]` `app/core/project_store.py` — Thêm `get_project_lipsync_dir(project_id)` và `get_compilations_dir()`.
- `[MODIFY]` `app/providers/base.py` — Thêm `STYLE_PRESETS["xianxia_liveaction"]`, cập nhật `DEFAULT_VIETNAMESE_VOICES`, thêm optional kwargs tương thích ngược cho `ScriptProvider.generate_storyboard`.
- `[MODIFY]` `app/providers/comfyui_image_provider.py` — Hỗ trợ LoRA, FaceID Plus v2, InstantID, FaceDetailer, Multi-Ref blending, phân nhánh Realistic vs Anime, cảnh báo VRAM `< 6GB`, tích hợp `ComfyUICapabilityService`.
- `[MODIFY]` `app/providers/gemini_script_provider.py` — Hỗ trợ batch chunking (~20 cảnh/lô) khi `num_shots > 25` lên tới 120 cảnh + `on_progress`/`cancel_event` + nhận biết preset `xianxia_liveaction` và `character_variants`.
- `[MODIFY]` `app/providers/tts_provider.py` — Lưu `words` trong Edge-TTS, bổ sung nhánh `elevenlabs:<voice_id>` (`fetch_elevenlabs_voices`) và `local_tts:<preset>` (F5-TTS/VietTTS HTTP API).
- `[MODIFY]` `app/services/task_queue.py` — Định tuyến `_run_task()` theo `task.engine` (`GeminiVideoService`, `ComfyUIVideoService`, `FalVideoService`) và sửa `_prepare_task_for_retry()` không ghi đè nhầm `engine`/`model`.
- `[MODIFY]` `app/services/ffmpeg_service.py` — Thêm helper `convert_audio_to_wav()`, `normalize_video_duration_for_lipsync()`, `stage_ascii_file()`.
- `[MODIFY]` `app/services/auto_edit_service.py` — Bổ sung staging ASCII trong `work_dir`, `lut3d` + `blend`, `minterpolate` / ComfyUI RIFE, VFX overlay blend, Character Intro Card PNG, SFX mix, Outro `"Còn tiếp..."`, Karaoke ASS `\kf` + Safe-Zone 9:16, Chunked Stitching (`CHUNK_SIZE=16`) + `-filter_complex_script`.
- `[MODIFY]` `app/ui/panels/settings_panel.py` — Cấu hình `engine_combo` mới, ComfyUI LoRA/Face mode/FaceDetailer/Video URL/Wan model, fal.ai video/lipsync endpoints, ElevenLabs & Local TTS URL.
- `[MODIFY]` `app/ui/panels/character_sync_panel.py` — Quản lý Face Anchor + Outfit/Stage Variants + mẫu giọng `ref_audio_path`/`ref_audio_text`, giữ tương thích `image_paths` cũ.
- `[MODIFY]` `app/ui/panels/storyboard_panel.py` — Nới `shots_spin` lên `4–120`, hiển thị tiến độ tách lô, chọn `character_variants` trên Inspector, cập nhật `_BatchKeyframeWorker` lấy Face Anchor + Outfit Variant, sửa check credential theo engine, tối ưu bảng 120 dòng.
- `[MODIFY]` `app/ui/panels/auto_edit_panel.py` — Nhóm điều khiển & `_BatchLipSyncWorker`, cột Lip-Sync + checkbox bật/tắt & cảnh báo stale, cấu hình LUT/Upscale/60fps/Subtitle Style/Safe-Zone/Intro Card/SFX/VFX/Outro, hộp thoại/tab ghép nhiều tập `CompilationService`, tối ưu UI 120 cảnh.
- `[MODIFY]` `app/ui/panels/image_to_video_panel.py` & `app/ui/panels/start_end_panel.py` — Hiển thị nhãn engine hiện hành & kiểm tra credential theo `validate_engine_credentials()` (không đụng `VideoOptionsBar`).

### 3.3. Ngoại Lệ Trong Vùng Cấm (`[MODIFY - XIN DUYỆT GATE 2]`)
- `[MODIFY - NGOẠI LỆ]` `app/ui/main_window.py`:
  - Sửa `_on_enqueue_requested()` (dòng 338–346): kiểm tra credential theo từng `task.engine` thông qua `validate_engine_credentials(self.config, engine)` thay vì luôn đòi Gemini API Key khi chạy `comfyui_wan` hoặc `fal_*`.
  - Sửa `_refresh_header_badges()` (dòng 386): hiển thị đúng nhãn engine (`Interactions`, `Veo`, `ComfyUI Wan`, `fal.ai Kling/Wan`).

---

## 4. Kiểm Tra Vùng Cấm & Yêu Cầu Ngoại Lệ
- **Đụng Vùng Cấm:** **Có — Ngoại lệ tối thiểu xin duyệt tại Gate 2:**
  - `app/ui/main_window.py` (chỉ 2 hàm `_on_enqueue_requested` và `_refresh_header_badges` để hỗ trợ chạy Video không cần Gemini API Key khi chọn ComfyUI Wan / fal.ai).
  - **Không chạm:** `app/ui/widgets/*` (`video_options_bar.py`, `async_worker.py`, `elided_label.py`, `flow_layout.py`, `image_drop_box.py`), `.env*`, `data/*.json` hiện hữu.
- **Cài thêm package mới:** **Không** (`requirements.txt` giữ nguyên 6 gói hiện có).

---

## 5. API Contract / Luồng Dữ Liệu / State

### 5.1. Schema mở rộng & Tương thích ngược (`from_dict()` mặc định an toàn)
- **`AppConfig` (`app/config.py`):**
  - Phase 1: `comfyui_lora_name: str = ""`, `comfyui_lora_weight: float = 0.75` `[0.0..1.5]`, `comfyui_face_mode: str = "auto"`, `comfyui_face_weight: float = 0.70` `[0.0..1.0]`, `comfyui_enable_facedetailer: bool = False`.
  - Phase 2: `comfyui_video_url: str = ""`, `comfyui_wan_model: str = "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors"`, `comfyui_wan_preset: str = "wan21_i2v"`, `comfyui_wan_steps: int = 20`, `comfyui_wan_cfg: float = 6.0`, `comfyui_wan_shift: float = 8.0`, `fal_video_model: str = "fal-ai/kling-video/v2.1/standard/image-to-video"`, `fal_start_end_model: str = "fal-ai/kling-video/v1.6/pro/image-to-video"`.
  - Phase 3: `lipsync_backend: str = "comfyui_latentsync"`, `fal_lipsync_model: str = "fal-ai/latentsync"`.
  - Phase 5: `elevenlabs_api_key: str = ""`, `elevenlabs_model_id: str = "eleven_multilingual_v2"`, `local_tts_url: str = ""`, `local_tts_mode: str = "f5_fastapi"`.
  - `validate_engine_credentials(cfg: AppConfig, engine: str) -> tuple[bool, str]`:
    - `interactions`/`veo` → kiểm tra `get_effective_api_key(cfg)`
    - `comfyui_wan` → kiểm tra `get_effective_comfyui_video_url(cfg)` bắt đầu bằng `http://`/`https://`
    - `fal`/`fal_kling`/`fal_wan` → kiểm tra `cfg.fal_api_key.strip()`
- **`CharacterProfile` (`app/models.py`):**
  - Giữ nguyên `image_paths`; thêm `face_anchor_paths: list[str]`, `face_features: str`, `variants: list[CharacterVariant]`, `ref_audio_path: str`, `ref_audio_text: str`.
  - `effective_face_anchors() -> list[str]`: ưu tiên file tồn tại trong `face_anchor_paths`, nếu rỗng trả về file tồn tại trong `image_paths`.
  - `get_variant(name: str) -> Optional[CharacterVariant]`: tra cứu theo tên case-insensitive.
- **`StoryboardShot` (`app/models.py`):**
  - Thêm `character_variants: dict[str, str]`, `lipsync_video_path: str`, `lipsync_enabled: bool = True`, `lipsync_audio_sig: str`, `intro_card_name: str`, `intro_card_title: str`.
  - `compute_audio_sig(audio_path: str) -> str`: trả về `f"{st.st_mtime_ns}:{st.st_size}"` nếu file tồn tại; `is_lipsync_stale() -> bool`: True khi có `lipsync_video_path` và `audio_path` tồn tại nhưng `compute_audio_sig(audio_path) != lipsync_audio_sig`.
- **`SubtitleCue`, `TimelineClip`, `EditTimeline` (`app/core/timeline.py`):**
  - `SubtitleCue`: thêm `words: list[dict[str, Any]]` (mỗi phần tử `{"start": float, "end": float, "text": str}`).
  - `TimelineClip`: thêm `lipsync_video_path`, `use_lipsync: bool = False`, `raw_video_path`, `sfx_path`, `sfx_volume: float = 0.7`, `sfx_offset_sec: float = 0.0`, `vfx_overlay_path`, `vfx_blend_mode: str = "screen"`, `vfx_opacity: float = 0.65`, `intro_card_name`, `intro_card_title`.
  - `EditTimeline`: thêm `lut_path`, `lut_intensity: float = 0.85`, `upscale_mode: str = "off"`, `subtitle_style: str = "standard"`, `subtitle_safe_zone: bool = True`, `outro_enabled: bool = False`, `outro_text: str = "Còn tiếp..."`, `outro_duration: float = 2.5`, `outro_sfx_path: str = ""`.

### 5.2. Hợp đồng Service & Endpoint Routing
- **`TaskQueueManager._run_task(task_id, cancel_event)`:**
  - `eng = (task.engine or cfg_snapshot.engine or "interactions").lower()`
  - `eng in ("interactions", "veo")` → `GeminiVideoService(cfg_snapshot)`
  - `eng == "comfyui_wan"` → `ComfyUIVideoService(cfg_snapshot)` (hỗ trợ `IMAGE_TO_VIDEO`, `START_END_FRAME`, `TEXT_TO_VIDEO` qua Wan T2V nếu có node; từ chối `VIDEO_EDIT` & `CHARACTER_SYNC` với thông báo rõ ràng)
  - `eng in ("fal", "fal_kling", "fal_wan")` → `FalVideoService(cfg_snapshot)` (hỗ trợ `IMAGE_TO_VIDEO`, `START_END_FRAME`, `TEXT_TO_VIDEO`; từ chối `VIDEO_EDIT` & `CHARACTER_SYNC`)
- **`FalVideoService` REST Contract (`requests`):**
  - `POST https://queue.fal.run/{endpoint}` (header `Authorization: Key {fal_api_key}`, `Content-Type: application/json`) → lấy `request_id`, `status_url`, `response_url`, `cancel_url`.
  - Poll `GET {status_url}` (chu kỳ `poll_interval`, `cancel_event.wait`) tới `status == "COMPLETED"` → `GET {response_url}` → trích `video.url` / `output.url` → stream tải về MP4.
- **`TTSProvider.synthesize()` Prefix Routing:**
  - `elevenlabs:<voice_id>` → `POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}`, (`xi-api-key`, `model_id`, `voice_settings` map theo `emotion`).
  - `local_tts:<preset>` → `POST {config.local_tts_url}` (`f5_fastapi` / `viettts_rest` / `gradio_api`, kèm `ref_audio_path` + `ref_text` nếu nhân vật có cấu hình).
  - `gemini-tts:<name>` → giữ nguyên `_synthesize_gemini()`.
  - Mặc định / `vi-VN-*` → giữ nguyên `_synthesize_edge()` + lưu thêm `words` vào mỗi segment.

---

## 6. Kế Hoạch Triển Khai Theo Bước (5 Phases + Parallel Slices)

> **Quy tắc thực thi:** Triển khai lần lượt **Phase 1 → Phase 2 → Phase 3 → Phase 4 → Phase 5**. Trong từng Phase có `>= 2` file độc lập có thể chạy song song theo Slice không chồng chéo file, sau mỗi Phase chạy test hồi quy + test Phase đó trước khi sang Phase tiếp theo.

### Phase 1 — Keyframe Realism & Face-Lock
- **Slice 1A (Core Schema & Presets):** `app/config.py`, `app/models.py`, `app/providers/base.py`.
- **Slice 1B (ComfyUI Probe & Provider):** `app/services/comfyui_capability.py` (tạo mới), `app/providers/comfyui_image_provider.py`.
- **Slice 1C (UI & Worker):** `app/ui/panels/settings_panel.py`, `app/ui/panels/character_sync_panel.py`, `app/ui/panels/storyboard_panel.py`.

### Phase 2 — Multi-Engine Video (`ComfyUIVideoService` + `FalVideoService`)
- **Slice 2A (Video Services):** `app/services/comfyui_video_service.py` (tạo mới), `app/services/fal_video_service.py` (tạo mới).
- **Slice 2B (Queue & MainWindow Exception):** `app/services/task_queue.py`, `app/ui/main_window.py` (ngoại lệ 2 hàm), `app/ui/panels/settings_panel.py`, `app/ui/panels/image_to_video_panel.py`, `app/ui/panels/start_end_panel.py`, `app/ui/panels/storyboard_panel.py`.

### Phase 3 — Lip-Sync & Talking-Head Pipeline
- **Slice 3A (FFmpeg & LipSync Service):** `app/core/project_store.py`, `app/services/ffmpeg_service.py`, `app/services/lipsync_service.py` (tạo mới).
- **Slice 3B (Timeline & AutoEdit UI):** `app/core/timeline.py`, `app/ui/panels/auto_edit_panel.py`, `app/ui/panels/settings_panel.py`.

### Phase 4 — Hậu kỳ Điện ảnh 9:16
- **Slice 4A (Resources & Rendering Engine):** `resources/{luts,sfx,vfx,fonts}/.gitkeep`, `app/core/timeline.py`, `app/services/auto_edit_service.py`.
- **Slice 4B (Post-Production UI):** `app/ui/panels/auto_edit_panel.py`, `app/ui/panels/storyboard_panel.py` (intro card metadata nếu cần chỉnh).

### Phase 5 — 120 Cảnh, `CompilationService` & `TTSProvider`
- **Slice 5A (Script Batching & TTS):** `app/providers/gemini_script_provider.py`, `app/providers/tts_provider.py`.
- **Slice 5B (Chunked Stitching & Compilation):** `app/services/auto_edit_service.py` (`CHUNK_SIZE=16` + `-filter_complex_script`), `app/services/compilation_service.py` (tạo mới).
- **Slice 5C (Scale UI 120 Shots & Compilation UI):** `app/ui/panels/storyboard_panel.py`, `app/ui/panels/auto_edit_panel.py`, `app/ui/panels/character_sync_panel.py`, `app/ui/panels/settings_panel.py`.

---

## 7. Edge Cases Kỹ Thuật & Rủi Ro Hồi Quy
1. **Local RTX 3050 4GB VRAM bị OOM:** `ComfyUICapabilityService` kiểm tra `vram_total < 6GB` tại localhost → tự động cảnh báo UI & từ chối bật ngầm `InstantID+FaceDetailer` / `Wan 14B` / `LatentSync` trừ khi người dùng chủ động xác nhận hoặc dùng Remote GPU URL.
2. **Đường dẫn Windows có dấu tiếng Việt / khoảng trắng / ổ đĩa `D:\`:** Toàn bộ file LUT `.cube`, VFX overlay, SFX, font `.ttf`, PNG Intro Card được copy vào `work_dir` với tên ASCII thuần (`lut.cube`, `vfx_001.mp4`, ...) và thực thi FFmpeg với `cwd=str(work_dir)`.
3. **Tràn command line & RAM khi `_stitch_segments` xử lý 120 cảnh có chuyển cảnh:** Dùng `CHUNK_SIZE = 16` + `-filter_complex_script`; kiểm toán lại tổng thời lượng thực tế (`_probe_video_duration`) ở cả 2 tầng để `.srt`/`.ass` khớp 100%.
4. **Độ dài video I2V khác độ dài TTS khi chạy Lip-Sync:** `LipSyncService` chuẩn hóa video bằng `ping-pong` hoặc `tpad` clone frame trước khi gửi backend; `Audio-driven pacing` trong `AutoEditService` giữ đồng bộ cuối clip.
5. **TTS tạo lại sau khi đã Lip-Sync:** So sánh `lipsync_audio_sig` (`mtime_ns:size`) để cảnh báo *Cần chạy lại Lip-Sync* ngay trên `clip_table`.
6. **Batch 120 cảnh Gemini lỗi giữa chừng:** Giữ nguyên kết quả các hồi trước hoặc báo rõ batch nào thất bại; parse JSON an toàn cho từng hồi.
7. **Tương thích ngược `data/` cũ:** Mọi field mới trong `AppConfig`, `CharacterProfile`, `StoryboardShot`, `DramaProject`, `EditTimeline`, `TimelineClip` đều dùng default an toàn trong `from_dict()`.

---

## 8. Chiến Lược Kiểm Thử Kỹ Thuật & Hiệu Năng

### 8.1. Lệnh kiểm tra bắt buộc (`.venv` hiện tại, không cài thêm package)
- Hồi quy nền: `.\.venv\Scripts\python.exe -m unittest tests\test_audit_fixes.py -v`
- Bộ test mới 5 Phases: `.\.venv\Scripts\python.exe -m unittest tests\test_cinema_upgrade.py -v`
- Toàn bộ suite: `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`

### 8.2. Kế hoạch kiểm định độc lập cho từng Phase (`tests/test_cinema_upgrade.py`)
- **Kiểm định Phase 1:**
  - Verify `STYLE_PRESETS["xianxia_liveaction"]` tồn tại và `ComfyUIImageProvider._enhance_positive_prompt` không chèn `absurdres` cho preset Live-Action.
  - Mock `/system_stats` (4GB vs 24GB VRAM) + `/object_info` cho `ComfyUICapabilityService` → kiểm tra cache TTL 60s (1 request duy nhất), build workflow có đủ LoRA + FaceID/InstantID + Multi-Ref + FaceDetailer và nhánh fallback khi thiếu node.
  - Verify `CharacterProfile.from_dict()` đọc schema cũ (`image_paths` only) và `_BatchKeyframeWorker._resolve_refs_for_shot()` trộn đúng `face_anchor_paths` + `character_variants`.
- **Kiểm định Phase 2:**
  - Mock HTTP `ComfyUIVideoService` (`/upload/image`, `/prompt`, `/history`, `/view`, `/interrupt`) cho cả `IMAGE_TO_VIDEO` & `START_END_FRAME`.
  - Mock HTTP `FalVideoService` (`queue.fal.run` submit → poll → download MP4) + test hủy tức thì qua `cancel_event`.
  - Test `TaskQueueManager` routing 3 engines (`interactions`/`veo`, `comfyui_wan`, `fal_kling`) và `_prepare_task_for_retry()` không ghi đè engine/model sang `"interactions"`.
  - Test `MainWindow._on_enqueue_requested()` (offscreen Qt) cho phép `auto_start=True` với `comfyui_wan`/`fal` ngay cả khi không có Gemini API Key.
- **Kiểm định Phase 3:**
  - Mock `LipSyncService` (ComfyUI + fal.ai) + real `ffmpeg.exe` test `convert_audio_to_wav()` và video padding khi TTS dài hơn video.
  - Verify lọc thông minh bỏ qua `speaker == "Người dẫn chuyện"`, lưu non-destructive `lipsync_video_path`, phát hiện stale qua `is_lipsync_stale()`, và `build_timeline_from_project()` chọn đúng file Lip-Sync khi bật và fallback video gốc khi tắt.
- **Kiểm định Phase 4:**
  - Test `generate_ass_subtitles()` tạo file `.ass` `1080×1920` với `MarginV = int(1920 * 0.24) = 460`, `MarginL = 86`, `MarginR = 172` và thẻ `\kf` Karaoke hợp lệ.
  - Real `ffmpeg.exe` render tích hợp: ảnh/video mẫu + tên file tiếng Việt có dấu (`bảng màu cổ trang.cube`) + `lut3d` cường độ 70% + `VFX screen` + `Character Intro Card` tiếng Việt + `SFX` + `Outro "Còn tiếp..."` tại `1080×1920 @ 60fps` → xác nhận bằng `ffprobe` đạt `1080×1920` và `60/1` fps.
- **Kiểm định Phase 5:**
  - Mock `GeminiScriptProvider` với `num_shots = 80` / `120` → xác nhận chia batch tuần tự, giữ đủ `1..N` shot liên tục và truyền context giữa các hồi.
  - Real `ffmpeg.exe` test `_stitch_segments()` với **35+ clip giả lập có chuyển cảnh `dissolve`/`fade`** (kích hoạt `CHUNK_SIZE = 16` + `-filter_complex_script`) → xác nhận ghép thành công không tràn CLI/RAM và `actual_schedule` khớp `ffprobe` duration.
  - Real `ffmpeg.exe` test `CompilationService` ghép 2 tập + màn ngăn chuyển tập + verify file `.srt` tổng hợp dịch mốc thời gian chính xác.
  - Mock HTTP `TTSProvider` cho `elevenlabs:<id>` và `local_tts:<preset>` (kèm error handling khi server tắt).

### 8.3. Điểm hiệu năng & rò rỉ tài nguyên Reviewer & Tester cần soi
- Đảm bảo không rò rỉ thư mục `_work_*` sau render/cancel/exception (`finally: shutil.rmtree`).
- Đảm bảo mọi `QThread` mới (`_BatchLipSyncWorker`, `Compilation` worker) được ngắt sạch trong `stop_workers()` khi đóng app (`MainWindow.closeEvent`).
- Đảm bảo `requests.Session` / `subprocess.Popen` đều có `timeout`, `_CREATE_NO_WINDOW`, và đóng `stderr` pipe tránh treo handle trên Windows.
