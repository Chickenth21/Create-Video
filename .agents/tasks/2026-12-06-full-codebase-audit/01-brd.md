# 01-BRD — Kiểm Toán Toàn Bộ Codebase & Hiệu Năng (`d:\Render Video`)

## 1. Mục Tiêu Nghiệp Vụ
Rà soát độc lập toàn bộ mã nguồn, cấu hình, giao diện, dịch vụ xử lý media (FFmpeg / Edge-TTS / ComfyUI / Gemini / CapCut / Music Remix) và nhật ký vận hành thực tế (`data/app.log`) để lập danh sách đầy đủ:
1. Các lỗi kỹ thuật (bugs), nguy cơ crash ứng dụng, mất/ghi đè dữ liệu, sai lệch hình-tiếng.
2. Các nút thắt làm chậm hiệu năng (đơ UI, nghẽn render video, gọi mạng dư thừa).
3. Các hạng mục cần cải thiện kiến trúc, UX và bảo trì lâu dài.

## 2. Phạm Vi Rà Soát
- **Root & Runtime:** `main.py`, `run.bat`, `start_comfyui.bat`, `requirements.txt`, `data/app.log`, `data/config.json`, `data/characters.json`, `data/locations.json`.
- **Core & Models:** `app/config.py`, `app/models.py`, `app/core/project_store.py`, `app/core/timeline.py`.
- **Providers:** `app/providers/` (`base.py`, `comfyui_image_provider.py`, `free_image_provider.py`, `gemini_image_provider.py`, `gemini_script_provider.py`, `tts_provider.py`).
- **Services:** `app/services/` (`ai_edit_planner.py`, `auto_edit_service.py`, `capcut_export_service.py`, `ffmpeg_service.py`, `gemini_video_service.py`, `music_remix_service.py`, `task_queue.py`).
- **UI Panels, Shared Widgets & Styles:** toàn bộ 11 file trong `app/ui/panels/`, `app/ui/main_window.py`, 6 widget trong `app/ui/widgets/`, và `resources/style.qss`.

## 3. Tiêu Chí Phân Cấp Ưu Tiên
- **P0 (`Blocker`):** Gây crash khi đóng app, mất/ghi đè dữ liệu dự án, deadlock tiến trình con, lộ API key, hỏng đồng bộ âm thanh-hình ảnh nghiêm trọng hoặc hỏng xuất file.
- **P1 (`Major`):** Lỗi logic nghiệp vụ (trùng seed vẽ lại, mất nhân vật 2, kẹt trạng thái hàng đợi, lỗi JSON/HTTP, mất cấu hình khi đồng bộ) hoặc điểm nghẽn làm đơ UI / chậm render nhiều lần.
- **P2 (`Minor`):** Dead code, trùng lặp code giữa các panel lớn, thiếu styling QSS hoặc độ tương phản thấp, chưa xoay vòng file log.

## 4. Giả Định Tự Chốt
- Tác vụ chỉ dừng ở mức **đọc & báo cáo kiểm định** (không sửa mã nguồn sản phẩm, không chạy `git commit`/`git push`).
- Mọi đề xuất sửa liên quan đến `app/ui/main_window.py` hoặc `app/ui/widgets/` cần ghi chú tuân thủ quy tắc bảo vệ core/shared components khi lập kế hoạch sửa sau này.
