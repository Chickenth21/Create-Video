# Test Report — Vòng 2/3

- **Kết luận:** `PASS`
- **Lệnh Test Đã Chạy:**
  1. `py_compile` trên toàn bộ 23 file sản phẩm + 2 file test → `FINAL_PY_COMPILE_OK` (`Exit code 0`).
  2. `$env:QT_QPA_PLATFORM="offscreen"; & "d:\Render Video\.venv\Scripts\python.exe" -m unittest discover -s tests -v` → **`Ran 31 tests in 11.825s - OK`** (`Exit code 0`: 16 tests hồi quy `test_audit_fixes.py` + 15 tests nâng cấp `test_cinema_upgrade.py`, không skip, chạy sau lần chỉnh sửa cuối cùng).

## 1. Bảng Truy Vết Acceptance Criteria
| Mã AC | Test Case Tương Ứng | Kết quả | Bằng chứng xác minh |
| :--- | :--- | :---: | :--- |
| AC-P1-01 | `test_realistic_prompt_routing_and_vram_guard` | PASS | Preset `xianxia_liveaction` trả prompt Live-Action (`RAW photo`, `photorealistic`) không lẫn từ anime; `pick_checkpoint` ưu tiên model Realistic và tự giảm kích thước khi VRAM `< 6GB`. |
| AC-P1-02 | `test_character_variant_face_anchors_and_backward_compat`, `test_real_data_compatibility_read_only` | PASS | Load dữ liệu cũ + tạo `CharacterProfile` với `face_anchor_paths`, `face_features`, `variants` round-trip JSON an toàn. |
| AC-P1-03 | `test_capability_probe_ttl_cache_and_offline_fallback`, `test_comfyui_workflows_lora_faceid_instantid_multiref_facedetailer` | PASS | `ComfyUICapabilityService` probe + cache TTL 60s + fallback offline; workflow graph có `LoraLoader`, `IPAdapterUnifiedLoaderFaceID`/`IPAdapterFaceID`, `InstantIDModelLoader`/`ApplyInstantID`, secondary `IPAdapterAdvanced`, `FaceDetailer`. |
| AC-P1-04 | `test_character_variant_face_anchors_and_backward_compat` | PASS | `effective_face_anchors()` ưu tiên Face Anchor; `get_variant()` khớp case-insensitive theo cả key và label. |
| AC-P2-01..04 | `test_comfyui_wan_workflows_and_credentials`, `test_fal_queue_mock_and_task_queue_routing_retry` | PASS | `validate_engine_credentials` đúng cho `comfyui_wan`, `fal_kling`, `interactions`; workflow Wan I2V & First-Last Frame; từ chối `VIDEO_EDIT`/`CHARACTER_SYNC` trên Wan/fal; `FalVideoService` queue mock hoàn chỉnh; `_prepare_task_for_retry` giữ nguyên `engine` đã chọn. |
| AC-P3-01..04 | `test_ffmpeg_audio_wav_and_pingpong_duration_normalize`, `test_lipsync_workflow_stale_and_timeline_selection`, `test_offscreen_gui_phase1_to_5_panels_and_lipsync_filter` | PASS | FFmpeg thật chuyển audio sang WAV 16kHz + ping-pong kéo dài clip 0.8s lên `>= 2.0s`; `LatentSyncNode` workflow; `_lipsync_all_shots()` bỏ qua `"Người dẫn chuyện"` + ghi log; `build_timeline_from_project()` chọn/tắt `lipsync_video_path`; `is_lipsync_stale()` phát hiện đổi TTS. |
| AC-P4-01..04 | `test_ass_karaoke_and_vertical_916_safe_zone`, `test_real_ffmpeg_916_render_lut_vfx_sfx_intro_outro` | PASS | FFmpeg thật dựng `360x640` 9:16 có `.cube` `lut3d` + `blend` cường độ 60%, `vfx_overlay_path` screen blend, `sfx_path` audio mix, Pillow `render_character_intro_png`, Outro card, ASS `\kf` + safe-zone (`MarginL=8%`, `MarginR=16%`, `MarginV=24%`). |
| AC-P5-01 | `test_gemini_60_shot_batch_chunking_mocked`, `test_offscreen_gui_phase1_to_5_panels_and_lipsync_filter` | PASS | `shots_spin.maximum() == 120`; `GeminiScriptProvider.generate_storyboard(..., num_shots=50)` chia 3 batch (`20+20+10`) đánh số `1..50` liên tục + callback tiến độ. |
| AC-P5-02 | `test_real_ffmpeg_20_clip_chunked_stitch`, `test_compilation_service_real_merge_and_chapters` | PASS | FFmpeg thật ghép 20 clip theo chunk `16`; `CompilationService` ghép 2 tập + Title Card ra MP4 + `.chapters.txt` + `.srt` cộng dồn + cảnh báo tập chưa xuất. |
| AC-P5-03..04 | `test_expressive_tts_edge_words_elevenlabs_and_local_mocked` | PASS | Edge-TTS giữ `words`; ElevenLabs & Local F5-TTS (HTTP mock) tạo audio hợp lệ; lỗi kết nối Local TTS bọc thành `RuntimeError` tiếng Việt. |
| AC-P5-05, AC-SYS-01..03 | Toàn bộ `test_audit_fixes.py` (16 tests) + `test_cinema_upgrade.py` (15 tests) | PASS | `31/31` PASS; `app/ui/widgets/*`, `.env*`, `requirements.txt`, `data/*.json` không bị sửa trái phép. |

## 2. Danh Sách Bug Tồn Đọng
- `0 Blocker`, `0 Major`, `0 Minor`.
- **Ghi chú phạm vi xác minh:** Các kết nối HTTP bên ngoài (ComfyUI Server, `queue.fal.run`, Google Gemini, ElevenLabs, Local F5-TTS HTTP) được kiểm thử bằng mock trong unit test; toàn bộ pipeline FFmpeg, Pillow, schema JSON, và PySide6 offscreen GUI chạy thật trên `.venv` và `bin/ffmpeg.exe`.

## 3. Kết Luận Nghiệm Thu
- Đạt chuẩn bàn giao `DONE` trình Giám đốc.
