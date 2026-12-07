# 01b — Nhật Ký Phản Biện Nội Bộ (`BA ⇄ Architect`)

## Lượt 1
- **Architect** `Phản biện`: Sau khi khảo sát `app/config.py`, `app/models.py`, `app/core/timeline.py`, `app/providers/*`, `app/services/*`, `app/ui/main_window.py`, `app/ui/widgets/video_options_bar.py`, chỉ ra 6 điểm trọng yếu:
  1. `app/ui/main_window.py` (`_on_enqueue_requested` & `_refresh_header_badges`) đang chặn cứng `auto_start=True` nếu thiếu Gemini API Key và chỉ nhận badge `"interactions"` / `"veo"`. Cần ngoại lệ tối thiểu tại Gate 2 cho đúng 2 hàm này (+ helper `validate_engine_credentials` ở `app/config.py`) để hỗ trợ Phase 2 (`comfyui_wan`, `fal`).
  2. `VideoOptionsBar` thuộc Vùng Cấm `app/ui/widgets/*` — không sửa widget dùng chung, tách hiển thị/chọn nhanh engine ra toolbar riêng của từng panel hoặc `SettingsPanel`.
  3. `ComfyUIImageProvider._enhance_positive_prompt` và `pick_checkpoint()` đang chèn tag/checkpoint Anime; cần phân nhánh cho `xianxia_liveaction` / `cinematic_real`, gộp `/object_info` + `/system_stats` vào 1 module `comfyui_capability.py` (cache TTL 60s) và cảnh báo/chặn combo nặng khi local VRAM `< 6GB`.
  4. `TTSProvider` làm rơi mất word timestamps khi nhóm `SubtitleCue`; cần mở rộng `SubtitleCue.words` cho Edge-TTS + `weighted word split` cho Gemini / ElevenLabs / F5-TTS để Karaoke ASS `\kf` chạy được trên mọi backend; đề xuất chọn căn lề Safe-zone 9:16.
  5. `_stitch_segments()` hiện ghép 1 lệnh `filter_complex` sẽ quá tải CLI 32KB/RAM ở 120 cảnh; đường dẫn LUT/VFX/SFX tiếng Việt lỗi parser trên Windows; `minterpolate` 60fps 4 luồng dễ ngốn RAM. Cần `CHUNK_SIZE = 16` + `-filter_complex_script`, stage file về tên ASCII trong `work_dir`, và giảm `max_workers=2` cho `ffmpeg_hq`.
  6. `CompilationService` chỉ ghép các tập đã xuất MP4 (`last_export_path`) qua normalize + `concat`; giữ `VIDEO_EDIT` và `CHARACTER_SYNC` thuộc đặc thù Gemini.

## Lượt 2
- **BA** `Chốt`: Đồng thuận toàn bộ 6 điểm và cập nhật đồng bộ `01-brd.md`:
  - Giữ bất khả xâm phạm 100% `app/ui/widgets/*`; chấp nhận ngoại lệ tối thiểu đúng 2 hàm ở `app/ui/main_window.py` để trình Giám đốc duyệt tại `WAIT_GATE_2`.
  - Chốt căn lề Safe-zone 9:16 là `MarginV = int(h * 0.24)`, `MarginL = int(w * 0.08)`, `MarginR = int(w * 0.16)` (lệch nhẹ né cột icon bên phải TikTok/Reels/Shorts, giữ 76% bề rộng cho câu thoại tiếng Việt).
  - Chốt `comfyui_capability.py` (TTL 60s), `CHUNK_SIZE = 16` + `-filter_complex_script`, ASCII staging trong `work_dir`, `max_workers=2` khi `ffmpeg_hq`, `SubtitleCue.words` + `weighted word split`, và phạm vi `CompilationService`.
- **Architect** `Xác nhận`: `[ĐÃ CHỐT]` Hoàn tất `02-tech-spec.md` phân kỳ 5 Phases tuần tự, 0 pip package mới, 100% tương thích ngược `data/`.
