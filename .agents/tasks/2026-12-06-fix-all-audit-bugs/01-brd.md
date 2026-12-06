# 01-BRD — Sửa Toàn Bộ Lỗi & Nút Thắt Hiệu Năng Từ Kết Quả Kiểm Toán

## 1. Mục Tiêu
Khắc phục triệt để toàn bộ 23 nhóm lỗi và điểm nghẽn hiệu năng (`CR-01`..`CR-23`) đã xác nhận trong [03-review-report.md](file:///d:/Render%20Video/.agents/tasks/2026-12-06-full-codebase-audit/03-review-report.md), đảm bảo ổn định, không mất dữ liệu, đồng bộ hình–tiếng chuẩn xác, giao diện mượt và tương thích ngược hoàn toàn với dữ liệu hiện có trong `data/`.

## 2. Phạm Vi 4 Nhóm Lỗi
1. **Nhóm 1 — An toàn luồng `QThread` & Dữ liệu JSON (`CR-01`, `CR-02`, `CR-03`, `CR-08`, `CR-09`):**
   - Triển khai `stop_workers()` đầy đủ cho tất cả panel và gọi đủ khi `closeEvent`, tránh crash `QThread: Destroyed while thread is still running`.
   - Ghi JSON kiểu atomic (file tạm + `os.replace`) kèm backup khi parse lỗi; validate `project_id` chống path traversal.
   - Chống mất dữ liệu khi chuyển tập/hồ sơ lúc worker đang chạy, giữ nguyên chỉnh sửa timeline/JSON ở `AutoEditPanel`, không xóa `StartEndPanel._staged_pairs` trước khi enqueue hợp lệ.
2. **Nhóm 2 — Pipeline Media (FFmpeg / Demucs / CapCut / TaskQueue) (`CR-04`, `CR-05`, `CR-06`, `CR-07`, `CR-16`, `CR-17`, `CR-21`):**
   - Áp `atempo` khi `clip.speed != 1.0`, cắt `clip.trim_end` thực tế trước `tpad`, escape `'` trong `concat_list.txt` & `{}` trong ASS, tính phụ đề khớp lịch trình sau `xfade`.
   - Sửa `FFmpegService.merge_videos` nhánh fallback dùng `-filter_complex concat` chuẩn hóa stream.
   - Xả `stdout` tránh deadlock trong `separate_stems_demucs`, dùng `shlex(..., posix=False)` / argv an toàn trên Windows, chèn `aresample=44100` trước `asetrate`, dọn thư mục tạm trong `try/finally`.
   - Chuẩn hóa `TaskQueueManager` lock, `running_changed`, `shutdown()` và cập nhật `CapCutExportService` hết chồng lấn `target_timerange`.
   - Song song hóa `AutoEditService` Phase 1 (2–4 luồng), gộp probe `ffprobe -of json`, bỏ scale 2× thừa khi `kb="none"`.
3. **Nhóm 3 — AI Providers & "Vẽ lại" Keyframe (`CR-10`..`CR-15`, `CR-19`, `CR-22`):**
   - Cập nhật model mặc định `gemini-omni-flash-preview`, tăng timeout Script AI lên 120s, sửa `thinking_budget=0` (400), phục hồi trailing comma JSON, không ngắt sớm khi `429` nếu còn model fallback.
   - Sửa `_download_from_uri` không nuốt lỗi `FAILED`, sửa Pollinations cooldown lock & ComfyUI retry khi poll `/history` + cache `/object_info` và ref upload.
   - Sửa nút **Vẽ lại** tạo seed mới, chia đều ref cho nhiều nhân vật, đặt `start_at=0.20` & `pad` trên ComfyUI IP-Adapter; tách retry lồng nhau ở Edge-TTS + kiểm tra `cancel_event` trong stream.
   - Ghi đủ `requests`, `aiohttp` vào `requirements.txt`; cập nhật `run.bat` khi cần.
4. **Nhóm 4 — Hiệu năng UI, Shared Widgets & Stylesheet (`CR-18`, `CR-20`, `CR-23`):**
   - Debounce 350ms khi gõ phím & kéo slider ở `AutoEditPanel` / `StoryboardPanel`, cập nhật đúng ô thay vì rebuild bảng & scale lại ảnh gốc; cache thumbnail theo `(path, mtime)`; chạy `nvidia-smi`, `extract_last_frame`, `CapCutExport` ở background thread; tối ưu `ResultsPanel`.
   - Sửa lỗi mất selection khi lưu hồ sơ, double-click mới mở phóng to ảnh, gom popup lỗi batch keyframe, xoay vòng log `RotatingFileHandler`.
   - Hoàn thiện `resources/style.qss`, sửa `ElidedLabel`, `FlowLayout`, `ImageDropBox`, `ZoomableImageDialog`, xóa dead code `image_preview_dialog.py`.

## 3. Acceptance Criteria (Tiêu Chí Nghiệm Thu Cho Tester)
1. **Pytest / Automated Unit Suite:** Kiểm thử pass 100% cho: atomic JSON read/write + backup + `project_id` path traversal rejection; `AutoEditService` với `speed != 1.0` & `trim_end > 0` & `concat` escaping & `{}` ASS escaping; `FFmpegService.merge_videos` fallback graph; `MusicRemixService` non-deadlock pipe & Windows paths; `TaskQueueManager` thread-safety & `shutdown()`; `ComfyUIImageProvider` caching + multi-ref + new seed; `GeminiScriptProvider` trailing-comma JSON recovery; `CapCutExportService` non-overlapping `target_timerange`.
2. **Offscreen Qt Smoke Tests (`QT_QPA_PLATFORM=offscreen`):** Khởi tạo `MainWindow` và toàn bộ 10 panels không lỗi QSS/signal; giả lập `closeEvent` gọi `stop_workers()` trên đủ mọi panel; test `StartEndPanel` giữ nguyên staged pairs khi thiếu API key; test `CharacterSyncPanel`/`LocationSyncPanel` giữ selection sau khi Save; test `ZoomableImageDialog` với `image_path=""` & `ElidedLabel`/`FlowLayout`.
3. **Tương thích ngược dữ liệu thật:** Load cleanly toàn bộ `data/config.json`, `data/characters.json`, `data/locations.json`, `data/history.json`, và `data/projects/dca6923b/`.
