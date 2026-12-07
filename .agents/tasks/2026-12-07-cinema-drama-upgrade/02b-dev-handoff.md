# Dev Handoff: 2026-12-07-cinema-drama-upgrade

- **Người bàn giao:** `role-dev`
- **Vòng kiểm định:** `1/3`
- **Trạng thái kiểm thử nội bộ:** `Ran 31 tests in 10.349s - OK` (`unittest discover -s tests -v`) + `py_compile` pass toàn bộ module mới/sửa.

## Tóm tắt thay đổi theo Phase
1. **Phase 1 — Face-Lock, Variants & Capability Probe:**
   - Thêm `AppConfig` fields & `validate_engine_credentials`, `get_effective_comfyui_video_url`, `get_resources_subdir` trong `app/config.py`.
   - Thêm `CharacterVariant`, `face_anchor_paths`, `face_features`, `variants`, `ref_audio_path/text`, Lip-Sync & Intro Card fields trên `StoryboardShot` và `last_compilation_path` trên `DramaProject` trong `app/models.py` (tương thích ngược JSON cũ).
   - Thêm `get_project_lipsync_dir`, `get_compilations_dir` trong `app/core/project_store.py`; thêm preset `xianxia_liveaction` & lựa chọn Expressive TTS trong `app/providers/base.py`.
   - Tạo `app/services/comfyui_capability.py` (60s TTL cache) và nâng cấp `app/providers/comfyui_image_provider.py` (LoRA, FaceID Plus v2, InstantID, Multi-Ref, FaceDetailer, routing realistic/anime, guard VRAM `<6GB`).
   - Cập nhật UI trong `character_sync_panel.py`, `storyboard_panel.py`, `settings_panel.py`.

2. **Phase 2 — Multi-Engine Video (`ComfyUI Wan` & `fal.ai`):**
   - Tạo `app/services/comfyui_video_service.py` (Wan 2.1/2.2 I2V, FLF2V, T2V, `upscale_rife`) và `app/services/fal_video_service.py` (pure `requests` REST `queue.fal.run`).
   - Cập nhật `app/services/task_queue.py` (route theo `task.engine`, giữ nguyên `task.engine` khi retry) và áp dụng đúng ngoại lệ tối thiểu được Giám đốc duyệt trên `app/ui/main_window.py` (`_on_enqueue_requested`, `_refresh_header_badges`).
   - Thêm Engine override & credential check trong `settings_panel.py`, `storyboard_panel.py`, `start_end_panel.py`, `image_to_video_panel.py`.

3. **Phase 3 — Lip-Sync Pipeline:**
   - Thêm `stage_ascii_file`, `convert_audio_to_wav`, `normalize_video_duration_for_lipsync` trong `app/services/ffmpeg_service.py`.
   - Tạo `app/services/lipsync_service.py` (ComfyUI LatentSync miễn phí 0đ & `fal_latentsync` API).
   - Mở rộng `app/core/timeline.py` & `auto_edit_panel.py` (`_BatchLipSyncWorker`, badge `[LS]`/`[LS cũ]`, `is_lipsync_stale()`).

4. **Phase 4 — Cinema Post-Production 9:16:**
   - Tạo `resources/{luts,sfx,vfx,fonts}/.gitkeep`.
   - Nâng cấp `app/services/auto_edit_service.py`: ASCII staging, `render_character_intro_png`, Outro card, `lut3d` + blend intensity, `ffmpeg_hq` (`minterpolate`, `max_workers=2`) / `comfyui_rife`, VFX blend, SFX audio mix, ASS `karaoke_word` (`\kf`) & `vertical_social_9x16` safe-zone (`MarginV=0.24h`, `MarginL=0.08w`, `MarginR=0.16w`).
   - Cập nhật `auto_edit_panel.py` & `storyboard_panel.py`.

5. **Phase 5 — 120-Shot Scaling, Compilation & Expressive TTS:**
   - Tạo `app/services/compilation_service.py` (ghép nhiều tập + Title Card + `.chapters.txt`).
   - Nâng cấp `app/providers/gemini_script_provider.py` (tối đa 120 cảnh bằng batch chunking 20 cảnh/lượt kèm continuity context) và `app/providers/tts_provider.py` (Edge-TTS `words` cho Karaoke, `elevenlabs:`, `local_tts:`).
   - Nâng cấp `_stitch_segments` trong `app/services/auto_edit_service.py` dùng `CHUNK_SIZE = 16` + `-filter_complex` inline an toàn cho FFmpeg 8 trên Windows.
   - Thêm `shots_spin (4..120)`, `_ScriptSplitWorker`, `setUpdatesEnabled`, debounce JSON 250ms, Voice Clone UI & Compilation dialog.

## Lưu ý cho Code Reviewer
- Kiểm tra kỹ Vùng Cấm (`app/ui/widgets/*`, `.env*`, `requirements.txt`, `data/*`), ngoại lệ duy nhất 2 hàm trong `app/ui/main_window.py`, và không chạy lệnh build/commit.
