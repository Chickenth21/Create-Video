# Test & QA Report — Vòng 1/3

- **Kết luận:** `PASS`
- **Vòng kiểm định:** `1/3` (0 Blocker, 0 Major)
- **Môi trường kiểm thử:** Python `.venv` (`QT_QPA_PLATFORM=offscreen`), `d:\Render Video\tests\test_audit_fixes.py`.

## Lệnh Đã Chạy & Kết Quả Thực Tế
- Lệnh: `$env:QT_QPA_PLATFORM="offscreen"; & "d:\Render Video\.venv\Scripts\python.exe" -m unittest discover -s tests -v`
- Kết quả: **`Ran 16 tests in 2.922s` — `OK` (exit code `0`)**, không còn `ResourceWarning`.

## Danh Sách Test Cases Đã Xác Minh
1. **Core & Storage (`TestCoreAndStorage` — 5 tests):**
   - `test_atomic_write_and_backup_corrupt`: Kiểm chứng `atomic_write_text` & `backup_corrupt_file` sinh file `.corrupt.<ts>.bak`.
   - `test_validate_project_id_blocks_traversal`: Chặn path traversal (`../secret`, `..\secret`, `a/b`, `.hidden`, chuỗi rỗng/quá dài).
   - `test_safe_casts_and_duplicate_shot_reindex`: Ép kiểu an toàn `safe_int`/`safe_float` & sửa trùng index trong `DramaProject.from_dict`.
   - `test_timeline_fps_duration_and_subtitle_clamping`: Giữ `fps=60`, `duration=300.0`, clamp `subtitle_cues` trong `[0, 300]`.
   - `test_real_data_compatibility_read_only`: Đọc tương thích dữ liệu thật (`config.json`, `characters.json`, `locations.json`, `projects/dca6923b`) không làm hỏng dữ liệu.
2. **Providers (`TestProviders` — 4 tests):**
   - `test_parse_storyboard_json_fenced_and_trailing_comma`: Phục hồi markdown fence + trailing comma.
   - `test_comfyui_workflow_pad_start_at_and_upload_cache`: Cache upload không gửi POST lặp, `"crop_position": "pad"`, `start_at=0.20`, seed truyền đúng vào `KSampler`.
   - `test_pollinations_does_not_retry_on_404`: Dừng ngay không retry vô ích khi gặp HTTP 404 (mock `_session.get`).
   - `test_tts_boundary_dedup_and_none_guard`: Xử lý `offset=None`, lọc ưu tiên `WordBoundary`, dọn file `.wav` lệch đuôi cũ (mock `edge_tts.Communicate`).
3. **Services & FFmpeg (`TestServicesAndFFmpeg` — 4 tests):**
   - `test_escape_concat_path`: Hỗ trợ cả `str` và `Path`, escape dấu `'` đúng chuẩn FFmpeg concat.
   - `test_capcut_non_overlapping_timerange_bgm_loop_and_meta`: Video track nối tiếp không đè `target_timerange`, lặp BGM đủ tổng thời lượng, ghi `draft_meta_info.json` đầy đủ.
   - `test_ffmpeg_heterogeneous_merge_and_autoedit_render`: Tạo 2 clip FFmpeg thật khác độ phân giải/fps/sample-rate, kiểm chứng `FFmpegService.merge_videos` + `AutoEditService._build_atempo_chain` + escape `{`/`}` ASS + dựng hoàn chỉnh MP4 & `.srt` (fade + HUD + `speed=1.5` + `trim_end=0.3`).
   - `test_task_queue_snapshot_retry_filter_and_shutdown`: Snapshot thread-safe `list_tasks_snapshot()`, `retry_tasks` chỉ chạy lại `FAILED`/`CANCELLED`, `shutdown()` đánh dấu `CANCELLED`.
4. **Offscreen PySide6 GUI (`TestOffscreenGUI` — 3 tests):**
   - `test_widgets_behavior`: `ElidedLabel.setToolTip("")`, `FlowLayout` kẹp chiều rộng item, `ImageDropBox.clear()` không emit thừa.
   - `test_zoomable_dialog_gallery_and_start_end_staged_preserve`: `ZoomableImageDialog("", image_paths=[...])` giữ nguyên gallery; `StartEndPanel` giữ nguyên `_staged_pairs` khi thiếu API key.
   - `test_main_window_init_and_close_event`: Khởi tạo và đóng `MainWindow` qua `closeEvent` sạch sẽ không treo luồng.

## Điều Chỉnh Nhỏ Phát Sinh Khi Chạy Test
- [app/services/ffmpeg_service.py](file:///d:/Render%20Video/app/services/ffmpeg_service.py): Sửa `escape_concat_path` nhận cả `str | Path` (`Path(path).resolve()`).
- [app/core/timeline.py](file:///d:/Render%20Video/app/core/timeline.py): Clamp `subtitle_cues` trong `TimelineClip.from_dict`.
- [app/services/auto_edit_service.py](file:///d:/Render%20Video/app/services/auto_edit_service.py): Đóng `proc.stderr` trong `finally` của `_run_ffmpeg` khử `ResourceWarning`.
