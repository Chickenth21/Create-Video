# Gemini Video Studio — AI Short Drama Studio

Ứng dụng desktop chạy cục bộ trên Windows để tạo phim ngắn AI, đồng bộ nhân vật & bối cảnh, và tự động hậu kỳ bằng **Google Gemini API** (`google-genai`), **Edge-TTS**, **FFmpeg** và **CapCut Draft Exporter**.

---

## Tính năng chính

1. **Kịch bản & Phân cảnh (`Storyboard`):**
   - AI Đạo diễn tự tách ý tưởng thành danh sách cảnh, trích xuất nhân vật & bối cảnh, viết prompt Keyframe/Motion tiếng Anh và lời thoại tiếng Việt.
   - Vẽ Keyframe hàng loạt theo nhân vật & bối cảnh tham chiếu bằng **Pollinations AI / AI Horde (miễn phí, không cần Billing)** hoặc **Google Gemini Image** (có chế độ tự động chuyển sang miễn phí khi gặp 429).
2. **Văn bản → Video (`Text-to-Video`):**
   - Nhập 1 hoặc hàng loạt prompt (mỗi dòng 1 video), hoặc nhập từ file `.txt` / `.csv`.
   - Nút **✨ Tối ưu Prompt (Gemini)** biến ý tưởng ngắn thành prompt điện ảnh chi tiết.
3. **Ảnh → Video (`Image-to-Video`):**
   - Hỗ trợ ảnh đơn (kéo & thả) hoặc chạy hàng loạt nhiều ảnh / cả thư mục.
4. **Khung hình đầu/cuối (`Start / End Frame`):**
   - Tạo video chuyển cảnh mượt từ ảnh đầu đến ảnh cuối.
5. **Đồng bộ Nhân vật & Bối cảnh (`Character Sync` & `Location Sync`):**
   - Lưu hồ sơ nhân vật (4 góc tham chiếu) vào `data/characters.json` và hồ sơ bối cảnh (2 góc kiến trúc/ánh sáng) vào `data/locations.json` để giữ đồng nhất xuyên suốt nhiều cảnh.
6. **Auto-Edit & Dựng phim tự động (`Auto-Edit Studio`):**
   - **Dựng nháp Animatic:** Kết hợp ảnh Keyframe + hiệu ứng Ken Burns (`zoom_in`, `zoom_out`, `pan_left`, `pan_right`) + giọng đọc + phụ đề trước khi tốn quota render Video AI.
   - **TTS dẫn nhịp & Auto-Ducking:** Tạo giọng đọc tiếng Việt bằng **Edge-TTS** (miễn phí) hoặc **Gemini TTS**, tự khớp thời lượng cảnh theo lời thoại, trộn nhạc nền có Auto-Ducking, gắn phụ đề `.ass`/`.srt`, vẽ khung **HUD Hệ thống** và chuyển cảnh `cut / fade / dissolve` bằng FFmpeg.
   - **Edit Plan JSON & AI Biên tập:** Tách kế hoạch dựng ra `timeline.json`, hỗ trợ Gemini AI tối ưu nhịp cắt & chuyển cảnh trước khi xuất file.
   - **Xuất sang CapCut Draft:** Tạo thư mục project CapCut/Jianying (`draft_content.json` + `draft_meta_info.json` + `Resources/`) với đủ track Video, TTS, BGM, Phụ đề và HUD.
7. **Đổi thể loại Nhạc / Remix (`Music Remix` — Cloud API & Local GPU):**
   - **Cloud API:** Hỗ trợ **Google Lyria** (dùng chung Gemini API Key / gói Ultra, kèm chế độ Hybrid giữ giọng gốc), **fal.ai ACE-Step Audio-to-Audio**, và **Suno API** (tách biệt tài khoản ngoài).
   - **Local GPU / Offline:** Hỗ trợ **FFmpeg DSP Remix** tức thì (0GB VRAM) và **Local AI** (Demucs tách Vocal + MusicGen-Small / ACE-Step CLI tạo beat mới + FFmpeg trộn), gửi thẳng sang làm nhạc nền Auto-Edit.
8. **Hàng đợi, Chỉnh sửa nối tiếp & FFmpeg:**
   - Chạy đa luồng song song, tự động lưu lịch sử, chạy lại tác vụ lỗi, sửa/nối cảnh qua `previous_interaction_id`, trích frame cuối và ghép video.

---

## Cấu trúc dự án

```text
Create-Video/
├── main.py                        # Entry point ứng dụng PySide6
├── run.bat                        # Tự tạo .venv, cài thư viện & chạy app trên Windows
├── requirements.txt               # PySide6, google-genai, Pillow, edge-tts
├── resources/                     # Giao diện Obsidian dark QSS & SVG icons
└── app/
    ├── config.py                  # Cấu hình cục bộ (data/config.json) & tìm FFmpeg/FFprobe
    ├── models.py                  # VideoTask, CharacterProfile, LocationProfile, StoryboardShot, DramaProject
    ├── core/
    │   ├── project_store.py       # Lưu trữ tập phim, keyframes, audio, timeline.json
    │   └── timeline.py            # EditTimeline / TimelineClip / SubtitleCue JSON schema
    ├── providers/
    │   ├── base.py                # Style presets, voice presets, abstract providers
    │   ├── gemini_script_provider.py  # AI Đạo diễn tách kịch bản & bối cảnh
    │   ├── gemini_image_provider.py   # Vẽ 4 góc nhân vật, 2 góc bối cảnh, Keyframe
    │   └── tts_provider.py        # Edge-TTS & Gemini TTS + đo thời lượng & tách phụ đề
    ├── services/
    │   ├── gemini_video_service.py    # Render video qua Gemini Interactions / Veo API
    │   ├── task_queue.py          # Hàng đợi đa luồng + lưu lịch sử
    │   ├── ffmpeg_service.py      # Ghép video & trích frame cuối
    │   ├── ai_edit_planner.py     # Gemini AI tối ưu nhịp & chuyển cảnh trên timeline.json
    │   ├── auto_edit_service.py   # Render Animatic/Final MP4, Ken Burns, HUD, ASS/SRT, Ducking
    │   ├── capcut_export_service.py   # Xuất project sang CapCut / Jianying Draft
    │   └── music_remix_service.py     # Đổi thể loại nhạc (Lyria, fal.ai, Suno, Demucs/FFmpeg)
    └── ui/
        ├── main_window.py         # Cửa sổ chính & điều phối 10 tab
        ├── panels/                # Các màn hình chức năng
        └── widgets/               # Các widget dùng chung (ImageDropBox, FlowLayout, ...)
```

---

## Cách cài đặt & chạy nhanh

1. Clone repo và mở thư mục dự án:
   ```powershell
   git clone https://github.com/Chickenth21/Create-Video.git
   cd Create-Video
   ```
2. Nhấp đúp **`run.bat`** (script tự tạo `.venv`, cài `requirements.txt` và khởi chạy app), hoặc chạy thủ công:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   .\.venv\Scripts\python.exe main.py
   ```
3. Vào tab **⚙ Cài đặt**:
   - Lấy Gemini API Key tại: https://aistudio.google.com/apikey
   - Dán API Key vào ô **Gemini API Key** (hoặc đặt biến môi trường `GEMINI_API_KEY`) → bấm **🔌 Kiểm tra kết nối** → **💾 Lưu cài đặt**.

---

## Cài đặt FFmpeg (để dựng Animatic/Final MP4, ghép video & trích frame cuối)

- **Cách 1:** Tải `ffmpeg.exe` (và `ffprobe.exe`) rồi copy vào thư mục `bin\` bên trong thư mục dự án (`bin\ffmpeg.exe`).
- **Cách 2:** Cài qua Windows Terminal:
  ```powershell
  winget install Gyan.FFmpeg
  ```
  Sau đó khởi động lại app hoặc chọn đường dẫn `ffmpeg.exe` trong tab **⚙ Cài đặt**.
