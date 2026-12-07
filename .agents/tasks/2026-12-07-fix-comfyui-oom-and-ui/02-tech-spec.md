# Tech Spec: Khắc phục OOM CPU RAM khi tạo 4 góc ComfyUI, Làm gọn thông báo lỗi & Cân bằng bố cục CharacterSyncPanel

## 1. Tóm Tắt Giải Pháp Kỹ Thuật
- **Tầng runtime ComfyUI (`start_comfyui.bat`):** Bổ sung cờ tối ưu bộ nhớ tương thích ComfyUI 0.47.0 (`--fp8_e4m3fn-unet --disable-pinned-memory --cache-none`, giữ `--lowvram --windows-standalone-build --listen 127.0.0.1 --port %COMFY_PORT%`) để cắt đôi UNet SDXL từ ~5.1 GB xuống ~2.6 GB RAM, bỏ khóa 6.4 GB pinned RAM và tắt cache RAM tích lũy giữa các job.
- **Tầng chuẩn hóa lỗi dùng chung (`app/services/comfyui_capability.py`):** Thêm `is_comfyui_oom_error()`, `is_cpu_oom_error()`, `is_cuda_oom_error()`, và `format_comfyui_error()` bóc tách `node_type`, `node_id`, `exception_type`, `exception_message` từ `status['messages']`, phân loại CPU RAM OOM / CUDA VRAM OOM / thiếu model-node / lỗi chung thành thông báo tiếng Việt ≤ 8 dòng kèm hướng dẫn hành động, đồng thời log raw traceback qua `logger.error`.
- **Tầng điều phối ảnh & video (`app/providers/comfyui_image_provider.py`, `app/services/comfyui_video_service.py`):**
  - Thêm `_free_memory_best_effort(unload_models: bool)` gọi `POST /free` (timeout 5s, an toàn khi endpoint vắng mặt).
  - Trong `generate_character_views()` và `generate_location_views()`: gọi `_free_memory_best_effort(unload_models=False)` trước góc `idx > 0` sau khi kiểm tra `cancel_event`.
  - Trong `generate_image()`: khi gặp OOM, gọi `_free_memory_best_effort(unload_models=True)`, chờ ngắn qua `cancel_event.wait(0.5)` (hoặc `time.sleep(0.5)`), retry tối đa 1 lần; nếu retry vẫn OOM khi có `ref_image_name or lora_name or enable_fd`, tự fallback sang `txt2img` sạch kèm `on_progress`.
  - Thay thế raw `status.get('messages')` bằng `format_comfyui_error()` ở cả `ComfyUIImageProvider._execute_workflow()` và `ComfyUIVideoService`.
- **Tầng giao diện (`app/ui/panels/character_sync_panel.py`):**
  - Đổi `ScrollBarAlwaysOff` -> `ScrollBarAsNeeded`, hạ `minimumSizeHint` cả 2 cột `<= 360px` (`ElidedLabel`, `FlowLayout` trong panel, `QSizePolicy.Ignored` + `setMinimumContentsLength(6)` cho `QComboBox`, cố định text ngắn cho `gen_sheet_btn` và chuyển tiến độ vào tooltip/status label) + `splitter.setStretchFactor(0, 1)`, `setStretchFactor(1, 1)`, `setSizes([500, 500])` -> đảm bảo cân đối ~50/50 ở `1280x720` và `1366x768`, không chạm `app/ui/widgets/*`.
  - Bọc `_truncate_dialog_error(err, max_lines=10, max_chars=600)` trong `_on_sheet_err()`.

## 2. Biên Bản Đồng Thuận (`BA ↔ Architect`)
- `[ĐÃ CHỐT]` giữa BA và Architect ở `01b-debate-log.md` (Lượt 1–2):
  1. Xử lý đồng bộ cả 2 tầng (`start_comfyui.bat` + `POST /free` & OOM retry/fallback ở `ComfyUIImageProvider`).
  2. Đặt parser lỗi dùng chung tại `app/services/comfyui_capability.py` cho cả Ảnh và Video; bọc thêm cắt ngưỡng ở `CharacterSyncPanel._on_sheet_err()`.
  3. Giữ nguyên fail-fast khi lỗi ở góc 3/4 (ảnh các góc trước vẫn giữ nguyên trên disk) và giữ độ phân giải `low_vram` (`896x896`, `768x1024`).
  4. Không sửa Vùng Cấm `app/ui/widgets/*`, `.env*`, schema/DB; không cài thêm package mới. **Đủ điều kiện Auto-Run.**

## 3. Danh Sách File Tạo Mới / Chỉnh Sửa
- `[MODIFY]` `start_comfyui.bat`
- `[MODIFY]` `app/services/comfyui_capability.py`
- `[MODIFY]` `app/providers/comfyui_image_provider.py`
- `[MODIFY]` `app/services/comfyui_video_service.py`
- `[MODIFY]` `app/ui/panels/character_sync_panel.py`
- `[CREATE]` `tests/test_comfyui_oom_and_ui.py`

## 4. Kiểm Soát Chất Lượng & Kiểm Thử (TDD + Iron Law)
1. **TDD RED:** Viết `tests/test_comfyui_oom_and_ui.py` kiểm chứng `AC-02..AC-05` và xác nhận FAIL trước khi sửa source code.
2. **TDD GREEN:** Sửa các file theo spec, chạy toàn bộ test suite `unittest discover -s tests -v`.
3. **Live Smoke Test ComfyUI RTX 3050:** Chạy thử `start_comfyui.bat` với `--fp8_e4m3fn-unet --disable-pinned-memory --cache-none --lowvram` và gửi 1 prompt 512×512 (4 steps) thật để xác nhận không lỗi CUDA/dtype trên RTX 3050 (nếu `--fp8_e4m3fn-unet` có vấn đề trên card/driver này, lùi ngay về `--disable-pinned-memory --cache-none --lowvram`).
4. **Kiểm tra UI Offscreen:** Đo tỷ lệ `splitter.sizes()` (45%–55%), `minimumSizeHint().width() <= 360` cho cả 2 cột, `overlaps=0, crushed=0` ở `1280x720` và `1366x768`.
