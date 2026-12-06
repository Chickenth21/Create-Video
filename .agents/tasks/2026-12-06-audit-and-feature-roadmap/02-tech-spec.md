# 02-Tech-Spec — Lộ Trình Kỹ Thuật 4 Giai Đoạn (Đã Chốt)

## Giai Đoạn 0 — Ổn Định Lõi & An Toàn Dữ Liệu (P0 — Bắt Buộc Làm Trước)
1. **An toàn vòng đời `QThread`:** Triển khai `stop_workers()` đầy đủ cho mọi panel (`SettingsPanel`, `ResultsPanel`, `TextToVideoPanel`, `StoryboardPanel._script_worker`, `AutoEditPanel._ai_worker`, `MusicRemixPanel._analyze_worker`/`_stems_worker`), gọi đủ trong `MainWindow.closeEvent`, gắn `deleteLater` cho `AsyncCallThread`.
2. **An toàn dữ liệu JSON & Đường dẫn:** Chuẩn hóa lưu qua temp file + `os.replace` + `.bak` trong `config.py`, `models.py`, `project_store.py`; validate `project_id` chống path traversal; khóa chuyển project/profile khi worker chạy; snapshot `EditTimeline` trước khi render; không xóa `StartEndPanel._staged_pairs` trước khi queue chấp nhận.
3. **Sửa lỗi Media & Concurrency:** Bổ sung `atempo` & `trim_end` trong `AutoEditService._render_segment`; sửa `FFmpegService.merge_videos` nhánh khác độ phân giải dùng `-filter_complex concat`; đọc xả `stdout` trong `MusicRemixService.separate_stems_demucs` chống deadlock & dùng `shlex(..., posix=False)` / argv an toàn; chuẩn hóa `TaskQueueManager` lock & `shutdown()`.

## Giai Đoạn 1 — Tăng Tốc Giao Diện & Pipeline Render (P1)
1. **Chống đơ UI:** Debounce 350ms cho ô nhập liệu & slider BGM ở `AutoEditPanel`/`StoryboardPanel`, cập nhật đúng ô thay vì dựng lại cả bảng & scale `QPixmap` gốc; cache icon thumbnail theo `(path, mtime)`; chuyển `nvidia-smi`, `extract_last_frame`, `CapCutExportService.export_timeline` sang `AsyncCallThread`.
2. **Tăng tốc FFmpeg & AI Providers:** Song song hóa `AutoEditService` Phase 1 (`ThreadPoolExecutor` 2–4 luồng), gộp probe bằng 1 lệnh `ffprobe -of json`, bỏ scale 2× khi `kb="none"`, giảm số pass re-encode; cache ComfyUI `/object_info` & ảnh upload, cập nhật `gemini-omni-flash-preview`, tăng timeout Script AI lên 120s + parse trailing comma, cấp seed mới khi bấm **Vẽ lại** & cân bằng nhiều nhân vật.

## Giai Đoạn 2 — Tính Năng Must-Have Lõi (High-ROI, 0đ, 0 pip nặng)
1. **Schema `TimelineClip` v1.1 (`app/core/timeline.py`):** Bổ sung `focus_x: float = 0.5`, `focus_y: float = 0.35`, `pause_before: float = 0.0`, `pause_after: float = 0.0`, `vfx_preset: str = "none"`, `sfx_cues: list[dict] = []`, `is_hero_shot: bool = False`.
2. **Auto-Reframe 16:9 ↔ 9:16 + Safe-Zone Preview:** Chế độ `Smart Crop (focus_x/y)` và `Cinema Letterbox 9:16` trong `AutoEditService`; `QPainter` vẽ khung an toàn TikTok/Shorts trên preview.
3. **Voice Pitch + Pause + Nghe thử tại chỗ:** Tận dụng native `pitch` của `edge-tts 7.4.2`; bù `adelay`/`apad` cho `pause_before`/`pause_after` ngay trong `_render_segment` kèm dịch offset subtitle; 1 player dùng chung nhả file trước khi render.
4. **Kinetic ASS Subtitles (`\k` 2 tầng + màu theo vai) + SDXL Native-Bucket Fast Draft (`832×480` / `1024×576` @ 10–12 steps) + Hero Shot Selective Queue + Anchor-Safe Regenerate.**

## Giai Đoạn 3 — Motion-Comic VFX, SFX & Mở Rộng Series
1. **Motion-Comic VFX (0GB VRAM):** Smoothstep easing Ken Burns, `camera_shake`, `impact_flash`, Animated HUD trên 1 PNG Pillow.
2. **SFX / Foley Track:** Thư mục `assets/sfx/` + fallback tự sinh bằng Python `wave`/`math`; mix tối đa 2–3 cue/clip ngay trong `_render_segment`; xuất thêm track audio 2 cho CapCut Draft (sửa `target_timerange` không chồng lấn).
3. **Visual Mini-Timeline (`QPainter`) + Preview 480p 1-Shot + Auto Thumbnail/SEO.**
4. **Series Bible (≤ 800 tokens), Lazy Character Variants, Chunked Novel Importer (2-pass).**
