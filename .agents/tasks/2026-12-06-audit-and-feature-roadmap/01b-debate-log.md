# 01b — Nhật Ký Phản Biện Độc Lập (`BA ⇄ Architect`)

## Lượt 1
- **BA** `Đề xuất`: Đưa ra 13 tính năng (6 Must-Have, 4 Should-Have, 3 Nice-to-Have) giúp người dùng máy RTX 3050 4GB làm phim Anime/Drama 0đ chuyên nghiệp hơn: nổi bật gồm `SFX Track`, `Motion-Comic VFX`, `Voice Pitch/FX`, `Auto-Reframe 16:9 ↔ 9:16` (kèm CPU face detection), `Kinetic ASS \k`, `Visual Mini-Timeline (QtMultimedia)`, `512px Fast Draft`, và `Selective Lip-Sync`.
- **Architect** `Phản biện`: Không thông qua nguyên trạng vì vướng **7 bẫy kỹ thuật thực tế** trên codebase & RTX 3050 4GB:
  1. **512px SDXL Draft (#10):** `Animagine XL 3.1` là SDXL (1024px bucket); hạ xuống 512px làm biến dạng mặt/tay, bản nháp vô dụng.
  2. **`asetrate` thô (#3):** Pipeline audio ở `auto_edit_service.py:638-646` chuẩn `48000Hz`; đổi `asetrate` không bù `atempo` + `aresample=48000` sẽ làm sai độ dài file và lệch `subtitle_cues`.
  3. **`\k` phụ thuộc `WordBoundary` (#5):** `edge-tts 7.4.2` tiếng Việt thường chỉ phát `SentenceBoundary` (xem `tts_provider.py:295-300`); nếu đòi hỏi `WordBoundary` cứng sẽ hỏng với giọng Việt & Gemini TTS.
  4. **Nhồi VFX lên nền 3-pass tuần tự (#2):** `auto_edit_service.py` đang render tuần tự 1 luồng, `zoompan` 2× và re-encode tới 3 lần; chưa song song hóa Phase 1 mà thêm frame overlay sẽ chậm 3–5×.
  5. **CPU Face Detection OpenCV/MediaPipe (#4):** Nặng 150–300MB, xung đột DLL Windows và tỷ lệ nhận sai mặt Anime rất cao.
  6. **`QtMultimedia` video scrubbing (#9) & Local Lip-Sync (#13):** `QVideoWidget` hay lỗi codec/khóa file `.mp4` trên Windows 11; Local Lip-Sync trên 4GB VRAM chắc chắn OOM khi chạy chung ComfyUI.
  7. **30-input `amix` SFX (#1) & Ma trận Variants (#8):** Dồn 30+ SFX vào `_master_final` dễ tràn command và tụt âm lượng voice; auto-gen ma trận ảnh mất 20–30 phút trước khi làm phim.

## Lượt 2
- **BA** `Thống nhất sửa thiết kế`: Chấp nhận các chỉnh sửa kỹ thuật của Architect để vừa giữ trải nghiệm cho Creator 0đ vừa chạy mượt trên RTX 3050 4GB:
  - Đổi 512px Draft thành **SDXL Native-Bucket Fast Draft** (`832×480` hoặc `1024×576`, `10–12 steps`, tắt upscale).
  - Dùng **native `pitch` của Edge-TTS** làm chính; FFmpeg FX chuẩn hóa `48000Hz` + `re-probe` duration; thêm `pause_before`/`pause_after` & Preview Audio an toàn (giải phóng `QUrl()` trước khi render).
  - Hỗ trợ **2 tầng `\k`** (dùng `WordBoundary` nếu có, tự chia theo ký tự/âm tiết tiếng Việt nếu chỉ có `SentenceBoundary`).
  - Bỏ CPU Face Detection → dùng **`focus_x/y` + Cinema Letterbox 9:16**; bỏ `QVideoWidget` scrubbing → dùng **Mini-Timeline `QPainter` + nút Preview nhanh 1 cảnh 480p**; loại bỏ Local Lip-Sync 4GB VRAM.
  - Mix SFX theo từng clip ngay trong Phase 1 (`_render_segment`) + thêm script stdlib `wave/math` tự sinh bộ SFX cơ bản fallback; `use_prev_shot_as_ref` luôn giữ ảnh `CharacterProfile` gốc làm anchor chính.
- **Architect** `Xác nhận`: `[ĐÃ CHỐT]` Phê duyệt lộ trình 4 giai đoạn (GĐ0 Vá lỗi P0 → GĐ1 Tối ưu hiệu năng P1 → GĐ2 Tính năng Must-Have lõi → GĐ3 Motion-Comic VFX, SFX & Mở rộng Series).
