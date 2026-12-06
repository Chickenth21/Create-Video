# Code Review Report — Toàn Bộ Codebase (`d:\Render Video`)

- **Kết luận:** `AUDIT COMPLETE (Read-Only)`
- **Hồ sơ bảng kiểm đầy đủ 23 mã lỗi (`CR-01`..`CR-23`):** xem chi tiết từng dòng code tại [03-review-report.md](file:///d:/Render%20Video/.agents/tasks/2026-12-06-full-codebase-audit/03-review-report.md).

## Tóm Tắt Nhanh Theo Mức Độ
- **P0 — Blocker (`CR-01`..`CR-09`):** Crash `QThread` khi đóng app (`closeEvent` thiếu `SettingsPanel`/`ResultsPanel`/`TextToVideoPanel` và bỏ sót `_script_worker`/`_ai_worker`/`_analyze_worker`/`_stems_worker`); ghi JSON không atomic; path traversal `project_id`; `AutoEditService` thiếu `atempo` & bỏ qua `trim_end`; `FFmpegService.merge_videos` fallback vẫn dùng `-f concat`; pipe deadlock `Demucs` + hỏng backslash ở `shlex.split`; race ở `TaskQueueManager`; mất chỉnh sửa Auto-Edit & `StartEndPanel` khi bị từ chối.
- **P1 — Major (`CR-10`..`CR-22`):** Lộ plaintext API key; model mặc định `gemini-omni-1.2-flash` bị 404 trong `data/app.log`; timeout 60s / `thinking_budget=0` / trailing comma JSON; khóa cứng seed vẽ lại & mất nhân vật thứ 2 ở ComfyUI; Edge-TTS `4×3` retry lồng nhau; `CapCutExportService` chồng lấn `target_timerange`; `asetrate=44100` sai pitch; đơ GUI khi gõ/kéo slider/khởi động (`nvidia-smi`, `extract_last_frame`, CapCut copy); render FFmpeg tuần tự 3-pass encode; gọi lặp `/v1beta/models` và `/object_info` không cache.
- **P2 — Minor (`CR-23`):** Dead code `image_preview_dialog.py`, `ElidedLabel`/`FlowLayout` sizing & tooltip bugs, `style.qss` thiếu `QDoubleSpinBox`/`QSlider`/`QProgressBar`/`:disabled` và chữ mờ độ tương phản thấp, `app.log` không xoay vòng.
