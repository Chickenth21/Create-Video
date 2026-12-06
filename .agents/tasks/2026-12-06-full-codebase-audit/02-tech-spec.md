# 02-Tech-Spec — Ma Trận Kiểm Toán Kỹ Thuật

## 1. Hạng Mục Kiểm Tra Theo Lớp Kiến Trúc
1. **Lớp Dữ Liệu & Cấu Hình (`app/config.py`, `app/models.py`, `app/core/`)**
   - Tính toàn vẹn lưu/tải JSON (atomic write, thread-safety, khôi phục khi parse lỗi).
   - Xác thực `project_id`, chuẩn hóa kiểu dữ liệu khi `from_dict`, tính nhất quán lịch trình `timeline.py`.
2. **Lớp AI Providers (`app/providers/`)**
   - Đối chiếu với log lỗi thực tế `data/app.log` (404 model video cũ, 429 quota, 504 timeout, 400 `thinking_budget`, trailing comma JSON, Edge-TTS 1006).
   - Connection pooling HTTP, caching danh sách model, xử lý seed & multi-reference trên ComfyUI.
3. **Lớp Dịch Vụ Media & Hàng Đợi (`app/services/`)**
   - Chuỗi lệnh FFmpeg (`trim_end`, `speed` / `atempo`, `concat` escaping, `merge_videos` fallback, ASS `{}` escaping, `cancel_event`).
   - Tiến trình Demucs/MusicGen (`stdout` pipe, temp dir cleanup, `shlex.split` trên Windows).
   - Đồng bộ luồng trong `TaskQueueManager` (`_lock`, `running_changed`, `shutdown`), tương thích schema `CapCutExportService`.
4. **Lớp Giao Diện PySide6 (`app/ui/`, `resources/style.qss`)**
   - Vòng đời `QThread` (`closeEvent`, `stop_workers`, `wait(2000)`, `deleteLater`).
   - Chặn đơ UI (I/O, `QPixmap` decode/scale, `nvidia-smi`, `extract_last_frame`, `export_timeline` trên main thread).
   - Lỗi trạng thái UI (xóa staged pairs trước khi duyệt, ghi đè khi đổi project/profile lúc worker đang chạy, mất lựa chọn khi lưu).

## 2. Giới Hạn Thực Thi
- Chỉ đọc file và phân tích tĩnh / đọc log (`data/app.log`). Không chỉnh sửa code sản phẩm.
