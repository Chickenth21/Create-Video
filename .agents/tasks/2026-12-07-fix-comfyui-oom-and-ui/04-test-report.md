# Test Report (QA/QC): `2026-12-07-fix-comfyui-oom-and-ui`

- **Kết luận chung:** `PASS`
- **Vòng kiểm định:** `3/3` (Code Review `PASS` Vòng 3/3 + QA/QC `PASS` sau lần sửa cuối)
- **Ngày kiểm thử:** `2026-12-07 14:40`

## 1. Môi Trường & Lệnh Đã Chạy Sau Lần Sửa Cuối (Iron Law)
1. **Kiểm tra cú pháp Python (`py_compile`):**
   - Lệnh: `.venv\Scripts\python.exe -m py_compile app/services/comfyui_capability.py app/providers/comfyui_image_provider.py app/services/comfyui_video_service.py app/ui/panels/character_sync_panel.py tests/test_comfyui_oom_and_ui.py`
   - Kết quả: `PY_COMPILE_OK` (exit code `0`)
2. **Toàn bộ Unit Tests (`unittest discover -s tests -v` với `QT_QPA_PLATFORM=offscreen`):**
   - Kết quả: **`Ran 38 tests in 8.339s — OK`** (`0` failures, `0` errors, `0` skipped, exit code `0`).
3. **Kiểm tra UI Geometry & Splitter toàn bộ 10 tab (`1280x720` & `1366x768`):**
   - `UI_CHAR_SYNC 1280x720: splitter=[500, 500] ratio0=0.50 minHints=(278, 326)`
   - `UI_CHAR_SYNC 1366x768: splitter=[543, 543] ratio0=0.50 minHints=(278, 326)`
   - `ALL_10_PANELS_UI_OK=True` (`overlaps=0, crushed=0`, `SettingsPanel content_w <= viewport_w`).
4. **Kiểm tra Windows CRLF & Vùng Cấm (`git diff`):**
   - `BAT_CRLF_OK=True` (`start_comfyui.bat` chuẩn `\r\n`).
   - `FORBIDDEN_ZONE_DIFF_LEN=0` (`app/ui/widgets/*`, `requirements.txt`, `.env*` hoàn toàn không đổi).
5. **Smoke test ComfyUI RTX 3050 thật (tại pha DEV với bộ cờ mới `--fp8_e4m3fn-unet --disable-pinned-memory --cache-none --lowvram`):**
   - Khởi động thành công sau ~3s, render thử 512×512 SDXL 4 steps hoàn tất (`HTTP 200`, `POST /free` trả `HTTP 200`, log ComfyUI xác nhận `[INFO] Disabling intermediate node cache.`).

## 2. Đối Chiếu Acceptance Criteria (`01-brd.md`)
| Mã AC | Mô tả kiểm chứng | Kết quả thực tế | Trạng thái |
| :--- | :--- | :--- | :--- |
| **AC-01** | `start_comfyui.bat` dùng `--windows-standalone-build --lowvram --fp8_e4m3fn-unet --disable-pinned-memory --cache-none --listen 127.0.0.1 --port %COMFY_PORT%`, chuẩn CRLF, tương thích RTX 3050. | `test_start_comfyui_bat_has_memory_saving_flags_and_crlf` PASS; `BAT_CRLF_OK=True`; smoke test ComfyUI 0.47.0 RTX 3050 chạy ổn. | `PASS` |
| **AC-02** | `generate_character_views()` gọi best-effort `POST /free` (`unload_models=False, free_memory=True`) giữa các góc, chịu lỗi 404, tôn trọng `cancel_event`; `generate_image()` retry OOM tối đa 1 lần + fallback `txt2img`. | `test_generate_character_views_calls_free_between_views_and_tolerates_404` & `test_generate_image_oom_retries_once_then_falls_back_txt2img` PASS. | `PASS` |
| **AC-03** | `format_comfyui_error()` (dùng chung cho Ảnh & Video) lọc traceback, phân loại rõ CUDA VRAM OOM vs CPU RAM OOM vs thiếu model/node (`<= 8` dòng tiếng Việt) và log chi tiết qua `logger.error`. | `test_format_comfyui_error_cpu_oom_cuda_oom_missing_and_malformed` & `test_comfyui_video_service_formats_execution_error` PASS (kể cả round-trip `MemoryError` rỗng). | `PASS` |
| **AC-04** | `_on_sheet_err()` dùng `_truncate_dialog_error()` cắt thông báo hiển thị `QMessageBox.warning` luôn `<= 10` dòng và `<= 600` ký tự. | `test_on_sheet_err_truncates_long_error_dialog` PASS (bao gồm các biên 50 dòng, 15 dòng ngắn, 10 dòng sát 600 ký tự). | `PASS` |
| **AC-05** | `CharacterSyncPanel` cân đối 50/50 ở `1280x720` và `1366x768`, `minHint <= 360`, `overlaps=0, crushed=0`, `gen_sheet_btn` giữ text ngắn khi có progress. | `UI_CHAR_SYNC 1280x720: splitter=[500, 500] ratio0=0.50`, `1366x768: splitter=[543, 543] ratio0=0.50`, `minHints=(278, 326)`, `test_splitter_balance_and_progress_button_at_laptop_resolutions` PASS. | `PASS` |
| **AC-06** | Toàn bộ test suite `tests/` PASS sau lần sửa cuối, không hồi quy. | `Ran 38 tests in 8.339s — OK`, exit code `0`. | `PASS` |
