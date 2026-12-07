# Dev Handoff: `2026-12-07-fix-comfyui-oom-and-ui`

## 1. Các File Đã Sửa / Tạo Mới
1. `[MODIFY]` [start_comfyui.bat](file:///d:/Render%20Video/start_comfyui.bat)
   - Bổ sung bộ cờ tối ưu RAM/VRAM cho ComfyUI 0.47.0 trên máy 16GB RAM / RTX 3050 4GB VRAM: `--lowvram --fp8_e4m3fn-unet --disable-pinned-memory --cache-none` (giữ nguyên `--windows-standalone-build --listen 127.0.0.1 --port %COMFY_PORT%`, chuẩn Windows CRLF `\r\n`).
2. `[MODIFY]` [app/services/comfyui_capability.py](file:///d:/Render%20Video/app/services/comfyui_capability.py)
   - Bổ sung `is_cpu_oom_error()`, `is_cuda_oom_error()`, `is_comfyui_oom_error()`, và `format_comfyui_error(messages, context)` bóc tách `node_type`/`node_id`/`exception_message` từ `status['messages']`, phân loại rõ GPU VRAM OOM vs CPU RAM OOM vs thiếu model/node vs lỗi khác thành hướng dẫn tiếng Việt ≤ 8 dòng và ghi full detail ra `logger.error`.
3. `[MODIFY]` [app/providers/comfyui_image_provider.py](file:///d:/Render%20Video/app/providers/comfyui_image_provider.py)
   - `_execute_workflow()`: dùng `format_comfyui_error()` thay cho dump nguyên `status.get('messages')`.
   - `_free_memory_best_effort(unload_models)`: `POST /free` an toàn (5s timeout, bỏ qua lỗi HTTP/mạng).
   - `generate_character_views()` & `generate_location_views()`: gọi `_free_memory_best_effort(unload_models=False)` giữa các góc (`idx > 0`, kiểm tra `cancel_event`).
   - `generate_image()`: khi gặp OOM, dọn mạnh `_free_memory_best_effort(unload_models=True)`, chờ `cancel_event.wait(0.5)`, retry tối đa 1 lần; nếu vẫn OOM hoặc lỗi IP-Adapter/LoRA/FaceDetailer khi có `ref_image_name or lora_name or enable_fd` thì tự fallback sang `txt2img` sạch.
4. `[MODIFY]` [app/services/comfyui_video_service.py](file:///d:/Render%20Video/app/services/comfyui_video_service.py)
   - Dùng chung `format_comfyui_error()` tại bước kiểm tra `status_str == "error"`.
5. `[MODIFY]` [app/ui/panels/character_sync_panel.py](file:///d:/Render%20Video/app/ui/panels/character_sync_panel.py)
   - Đổi `ScrollBarAlwaysOff` -> `ScrollBarAsNeeded`, hạ `minimumSizeHint` hai cột (dùng `ElidedLabel`, `FlowLayout`, `QSizePolicy.Ignored` + `minimumContentsLength(6)` cho combo, cố định text nút ngắn trên `gen_sheet_btn` + tách `sheet_status_label`), `splitter.setStretchFactor` `(1, 1)` & `setSizes([500, 500])`.
   - Thêm `_truncate_dialog_error(err, max_lines=10, max_chars=600)` trong `_on_sheet_err()` và log full lỗi ra `logger.error`.
6. `[CREATE]` [tests/test_comfyui_oom_and_ui.py](file:///d:/Render%20Video/tests/test_comfyui_oom_and_ui.py)
   - Kiểm thử `AC-01..AC-05`.

## 2. Kết Quả Tự Kiểm Chứng Trước Bàn Giao
- `py_compile` & Unit Tests (`unittest discover -s tests -v`): **37/37 PASS** (`OK` trong `8.359s`).
- UI Geometry & Splitter Audit (`1280x720` và `1366x768`, 10/10 panels): `overlaps=0, crushed=0`, `CharacterSyncPanel` splitter `[500, 500]` (`ratio0=0.50`) và `[543, 543]` (`ratio0=0.50`), `minHints=(278, 326)`.
- Live RTX 3050 Smoke Test (`start_comfyui.bat`): Server boot 3s, chạy prompt SDXL 512×512 4 steps thành công trong `16.6s` (`status_str=success, completed=True`), `POST /free` trả `200`, stderr xác nhận `[INFO] Disabling intermediate node cache.`.

## 3. Cập Nhật Sửa Lỗi Theo Code Review Vòng 1 (`CR-01..CR-04`)
- `CR-01` (`character_sync_panel.py`): `_truncate_dialog_error()` cắt `lines[:max(1, max_lines - 1)]` trước khi nối `"..."` và kiểm tra ngưỡng `max_chars` để luôn bảo đảm `<= 10` dòng và `<= 600` ký tự; bổ sung test case 15 dòng ngắn và 10 dòng sát ngưỡng `600` ký tự.
- `CR-02` (`comfyui_capability.py`): Thêm marker tiếng Việt chuẩn hóa (`"thiếu ram hệ thống"`, `"không đủ ram/pagefile"` vào `_CPU_OOM_MARKERS`; `"tràn vram gpu"` vào `_CUDA_OOM_MARKERS`) giúp round-trip `is_comfyui_oom_error(format_comfyui_error(...))` luôn đúng kể cả khi `exception_message` rỗng.
- `CR-03` (`character_sync_panel.py`): `stop_workers()` hiển thị `"⏳ Đang dừng tạo 4 góc..."` nếu worker chưa thoát sau `wait(2000)`, hoặc chủ động reset `gen_sheet_btn` / `sheet_status_label` / `_set_profile_nav_enabled(True)` nếu worker đã dừng.
- `CR-04` (`tests/test_comfyui_oom_and_ui.py`): Bổ sung `test_comfyui_video_service_formats_execution_error` và kiểm chứng round-trip `MemoryError` rỗng.
