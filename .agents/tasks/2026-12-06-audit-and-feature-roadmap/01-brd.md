# 01-BRD — Kiểm Toán Toàn Bộ Codebase & Lộ Trình Tính Năng Cốt Lõi

## 1. Bối Cảnh & Mục Tiêu
- **Sản phẩm:** `Gemini Video Studio — AI Short Drama Studio` (`d:\Render Video`).
- **Môi trường vận hành:** Windows 11, **NVIDIA RTX 3050 Laptop 4GB VRAM / 16GB RAM**, `bin/ffmpeg.exe` + `bin/ffprobe.exe`, PySide6, Edge-TTS `7.4.2`, ComfyUI Portable (`Animagine XL 3.1` + `IP-Adapter Plus`).
- **Đối tượng dùng:** Indie Creator sản xuất tập phim ngắn 1–3 phút (YouTube 16:9 & TikTok/Shorts 9:16), ưu tiên luồng **100% miễn phí** (ComfyUI + Edge-TTS + FFmpeg Animatic + CapCut Draft).
- **Mục tiêu:** (1) Tìm hết lỗi bug/crash/hiệu năng/điểm cần cải thiện trên mọi thư mục, (2) Xác định các tính năng thiết yếu còn thiếu so với chuẩn studio phim ngắn AI hiện đại.

## 2. Benchmark Hiện Trạng vs Chuẩn Studio Phim Ngắn AI
| Giai đoạn | Chuẩn thị trường (CapCut AI / Kling / Motion-Comic) | Hiện trạng App | Khoảng trống (Gap) |
| :--- | :--- | :--- | :--- |
| Script & Retention | Hook 3–5s đầu, Cliffhanger cuối tập, Series Bible liên tập | Đã có AI Đạo diễn tách `StoryboardShot` | Thiếu trí nhớ liên tập (`Series Bible`) & cấu trúc Hook/Cliffhanger |
| Visual Consistency | Character Sheet + Biểu cảm/Trang phục theo cảnh + Sửa cục bộ 1 shot | Đã có Character 4 góc & Location 2 góc | Thiếu Variants, khóa seed tái tạo khi "Vẽ lại", cân bằng nhiều nhân vật |
| Motion & Video | Hybrid: 20% Video AI + 80% Motion-Comic VFX | Video AI trả phí + Ken Burns tuyến tính 4 kiểu | Thiếu Motion-Comic VFX (0GB VRAM) & đánh dấu `is_hero_shot` |
| Audio & Voice | Đa giọng phân vai + Nhịp nghỉ + **SFX/Foley** + BGM Ducking | Edge-TTS (2 giọng VN), Gemini TTS, 1 track BGM | Trống hoàn toàn lớp **SFX**, Edge-TTS bị trùng giọng nhiều nhân vật, thiếu nghe thử |
| Editing & Export | Phụ đề động Word-by-Word, **Auto-Reframe 16:9 ↔ 9:16**, Mini-Preview, Thumbnail | `EditTimeline` JSON, ASS/SRT tĩnh, 1 HUD tĩnh, CapCut Draft | Thiếu chuyển khung 16:9 ↔ 9:16, Kinetic Subtitles, Safe-Zone & Preview nhanh |

## 3. Danh Sách 13 Tính Năng Đề Xuất (Trước Phản Biện Kiến Trúc)
- **Must-Have (6):**
  1. Lớp SFX/Foley + AI Auto-Trigger + thư viện `assets/sfx/` + track audio 2 cho CapCut.
  2. Motion-Comic VFX Engine (Easing Ken Burns, `camera_shake`, `impact_flash`, `speed_lines`/hạt, Animated HUD).
  3. Đa dạng hóa giọng miễn phí (Pitch/FX qua FFmpeg, `pause_before`/`pause_after`, nút nghe thử từng cảnh).
  4. Auto-Reframe 16:9 ↔ 9:16 (Smart Subject Pan/Crop + Cinema Letterbox 9:16).
  5. Phụ đề động Kinetic ASS (`\k` tags, màu theo vai) + Safe-Zone Overlay Preview.
  6. Hybrid Video Budget (`is_hero_shot`) + Regenerate Shot (`new seed` / `use_prev_shot_as_ref`).
- **Should-Have (4):**
  7. Series Bible & Trí nhớ liên tập.
  8. Character Expression & Outfit Variants.
  9. Visual Mini-Timeline & Scrub Preview trong Auto-Edit.
  10. Chế độ Vẽ Nháp Nhanh → HD (`512px` draft trước) cho RTX 3050 4GB.
- **Nice-to-Have (3):**
  11. Auto Thumbnail + SEO Packaging (Title, Description, Hashtags).
  12. Novel-to-Storyboard Importer (nhập chương truyện 1.500–3.000 chữ).
  13. Selective Lip-Sync / Micro-Face Animation cho cảnh `Close-Up`.
