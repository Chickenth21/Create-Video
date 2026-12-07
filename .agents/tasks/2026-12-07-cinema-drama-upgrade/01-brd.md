# BRD: Nâng Cấp Toàn Diện Pipeline Sản Xuất Phim Ngắn AI Cổ Trang Tiên Hiệp / Live-Action 9:16 (5 Phases)

## 1. Bối Cảnh & Mục Tiêu Kinh Doanh
- **Bối cảnh hiện tại (`d:\Render Video`):**
  - Ứng dụng *Gemini Video Studio — AI Short Drama Studio* đã có nền tảng pipeline hoàn chỉnh: `StoryboardPanel` (`4–30` cảnh/tập), `CharacterSyncPanel` (`CharacterProfile` lưu tối đa 6 ảnh tham chiếu chung trong `image_paths`), `ComfyUIImageProvider` (mới dừng ở SDXL Anime + `IPAdapterUnifiedLoader` cơ bản), `TaskQueueManager` (đang gắn cứng `GeminiVideoService` với 2 engine `interactions` và `veo`), `TTSProvider` (Edge-TTS + Gemini TTS), và `AutoEditService` (FFmpeg ghép clip, Ken Burns, phụ đề `.ass`/`.srt`, HUD hệ thống, BGM auto-ducking).
  - Tuy nhiên, để làm **phim ngắn AI Cổ trang Tiên hiệp / Live-Action 9:16** đạt chất lượng cao hơn video mẫu (khuôn mặt nhất quán tuyệt đối qua nhiều góc máy và phục trang khác nhau, 100% cảnh chuyển động mượt bằng I2V + thoại khớp khẩu hình Lip-Sync, màu sắc/âm thanh/đồ họa chuẩn Reels/TikTok 1080×1920 @ 30–60fps, và sản xuất dài tập lên tới 120 cảnh/tập với giọng đọc truyền cảm), hệ thống hiện tại còn 5 khoảng trống lớn ở Keyframe Realism/Face-Lock, Video I2V Engine, Lip-Sync, Hậu kỳ Điện ảnh 9:16 và Sản xuất Dài tập/TTS.
- **Ràng buộc hạ tầng & môi trường:**
  - Máy local chỉ có **RTX 3050 4GB VRAM** → không thể gánh trực tiếp các mô hình video/lip-sync nặng (Wan 2.1/2.2 14B, LatentSync, InstantID+FaceDetailer nặng) ở tốc độ sản xuất thực tế. Pipeline bắt buộc hỗ trợ **kiến trúc Lai (Hybrid Compute)**: chạy nhẹ ở Local + đẩy tác vụ nặng sang **Remote ComfyUI GPU Cloud URL** (Colab/RunPod/Vast.ai) hoặc **Serverless Cloud API (`fal.ai`)**.
  - **Ràng buộc kỹ thuật cứng:** Không cài thêm Python package mới ngoài `.venv` hiện có (`PySide6`, `google-genai`, `Pillow`, `edge-tts`, `requests`, `aiohttp` + stdlib + `bin/ffmpeg.exe`); không tạo/sửa file `.env*`; **tương thích ngược 100%** với dữ liệu cũ trong `data/` (`config.json`, `history.json`, `characters.json`, `locations.json`, `projects/*/project.json`, `projects/*/timeline.json`).
- **Mục tiêu kinh doanh tổng thể:**
  - Biến ứng dụng thành studio sản xuất phim ngắn AI Cổ trang Tiên hiệp / Live-Action 9:16 hoàn chỉnh theo **5 Phases tuần tự**, cho phép xuất thành phẩm tối đa `1080×1920 @ 30–60fps` đẹp hơn video mẫu, tối ưu chi phí bằng cơ chế lai Local / Remote ComfyUI / fal.ai, không làm hỏng các dự án cũ đã lưu.

---

## 2. Đánh Giá Độ Hợp Lý, Benchmark & Đề Xuất Nâng Cấp

### 2.1. Điểm Phản Biện Đề Bài Gốc (Anti-Yes-Man)
1. **Kỳ vọng chạy Local RTX 3050 4GB VRAM cho I2V & Lip-Sync:**
   - `[Rủi ro]` Nếu mặc định chạy Wan 2.1/2.2 I2V, InstantID và LatentSync/Sonic trên GPU local 4GB VRAM → `[Hệ quả]` Gây tràn bộ nhớ (`CUDA Out of Memory`) hoặc CPU-offload mất 20–45 phút/cảnh 5s, khiến tính năng dài tập 120 cảnh bất khả thi → `[Hướng điều chỉnh]` Thiết kế **Hybrid Engine Routing** rõ ràng: RTX 3050 4GB chỉ dùng cho SD1.5/SDXL `--lowvram` nhẹ hoặc hậu kỳ FFmpeg; các engine video & lip-sync hỗ trợ chuyển đổi linh hoạt sang **Remote ComfyUI URL** (16–48GB VRAM) hoặc **fal.ai API** (`Kling` / `Wan` / `Lip-Sync`), kèm thông báo rõ giới hạn VRAM và gợi ý cấu hình trong UI.
2. **Nới `shots_spin` lên `120` cảnh/tập trong 1 lần gọi AI Đạo diễn:**
   - `[Rủi ro]` Yêu cầu `GeminiScriptProvider` xuất JSON 120 `StoryboardShot` (mỗi shot gồm `image_prompt`, `motion_prompt`, `dialogue`, `characters`...) trong 1 lượt gọi API → `[Hệ quả]` Chạm trần output token limit của model Flash, JSON bị cắt cụt giữa chừng, sai cấu trúc hoặc quên ngoại hình nhân vật ở nửa cuối tập → `[Hướng điều chỉnh]` Giữ range UI `4–120` cảnh, nhưng khi số cảnh yêu cầu `> 25`, AI Đạo diễn tự động chia thành nhiều hồi/lô tuần tự (*Act/Batch Chunking*, ~20–25 cảnh/batch), truyền tóm tắt diễn biến hồi trước + danh sách nhân vật/bối cảnh đã khóa để giữ mạch truyện liên tục.
3. **Chạy Lip-Sync cho mọi shot trong `AutoEditPanel`:**
   - `[Rủi ro]` Ép chạy Lip-Sync lên 100% các cảnh (kể cả cảnh toàn `Wide Shot`, cảnh đánh nhau quay lưng, hoặc lời thoại của `Người dẫn chuyện`) → `[Hệ quả]` Lãng phí GPU/credit fal.ai và làm biến dạng khuôn mặt ở góc máy xa/không nhìn rõ miệng → `[Hướng điều chỉnh]` Bổ sung tùy chọn Lip-Sync theo từng shot (`lipsync_enabled` / chế độ *Tự động chọn shot cận-trung có nhân vật nói, bỏ qua Người dẫn chuyện & cảnh toàn*), đồng thời giữ đường dẫn video gốc trước lip-sync để hoàn tác tức thì nếu kết quả chưa đạt.
4. **Hậu kỳ đồ họa Reels (LUT `.cube`, SFX, VFX overlay, font thư pháp):**
   - `[Rủi ro]` Nếu tính năng phụ thuộc hoàn toàn vào việc người dùng tự đi tìm file `.cube`, `.mp3` SFX kiếm khí/sấm sét, `.mov/.mp4` VFX overlay bên ngoài → `[Hệ quả]` Người dùng mở app lên thấy tính năng trống trơn, không ra được chất lượng hơn video mẫu ngay → `[Hướng điều chỉnh]` Hỗ trợ nạp file tùy chọn từ ổ đĩa **đồng thời** chuẩn hóa thư mục tài nguyên tích hợp (`resources/luts/`, `resources/sfx/`, `resources/vfx/`, `resources/fonts/`) và có fallback FFmpeg thuần (eq/colorbalance/curves, vignette, procedural glow) khi chưa chọn file LUT/VFX bên ngoài.

### 2.2. Tham Khảo Benchmark & Nâng Cấp Đề Xuất Vào Scope
- **Chuẩn sản xuất AI Short Drama Cổ trang / Tiên hiệp 9:16 (Douyin / TikTok / Reels):**
  - *Khóa danh tính đa tầng:* Dùng **Face Anchor** (ảnh cận mặt trung tính ánh sáng đều) kết hợp **Outfit/Stage Variants** (ảnh + mô tả trang phục theo từng giai đoạn tu luyện/trạng thái) giúp nhân vật đổi y phục nhưng vẫn giữ 100% cùng một khuôn mặt.
  - *Chuẩn an toàn hiển thị 9:16:* TikTok/Reels/Shorts che 20–25% đáy màn hình (caption + thanh tìm kiếm + mô tả) và 15% cạnh phải (nút like/comment/share). Vì vậy vùng an toàn phụ đề bắt buộc nằm ở **khoảng 72–78% chiều cao khung hình** (tức cách đáy ~22–28%) và thu hẹp lề phải phù hợp.
  - *Kiểm soát chi phí (Draft-First Gate):* Duy trì triết lý *Keyframes + TTS + Animatic Preview* kiểm tra nhịp phim xong rồi mới bấm *Render Video I2V + Lip-Sync* hàng loạt.
- **Nâng cấp đề xuất đưa vào các Phase:**
  1. **ComfyUI Capability Probing:** Tự kiểm tra các node có sẵn trên server ComfyUI (`/object_info`) như `IPAdapterFaceID`, `InstantID`, `FaceDetailer`, `LoraLoader`, `WanImageToVideo`, `LatentSync`, `RIFE_VFI` để hiển thị trạng thái sẵn sàng và fallback mượt mà nếu server thiếu node phụ.
  2. **Quản lý Variant Trang phục trên từng Shot:** Cho phép shot chọn nhanh *Biến thể trang phục/cảnh giới* của nhân vật (nếu không chọn thì dùng mặc định) để `BatchKeyframeWorker` tự trộn đúng Face Anchor + mô tả/ảnh Outfit tương ứng.
  3. **Lưu vết Non-Destructive (Không ghi đè gốc):** Video sau Lip-Sync hoặc Upscale được lưu thành file dẫn xuất riêng (`*_lipsync.mp4`, `*_upscaled.mp4`) hoặc thuộc tính riêng trên shot/clip để người dùng luôn quay lại bản gốc được.

### 2.3. Chủ Động Cắt Bỏ Để Tránh Phình Scope (Out of Scope)
- **Không** tích hợp API tự động đăng bài lên TikTok / YouTube / Facebook Reels.
- **Không** tích hợp API thuê/khởi tạo/tắt GPU cloud (RunPod/Vast.ai/Colab provisioning); người dùng tự khởi chạy ComfyUI ở máy/cloud và dán URL vào Settings.
- **Không** huấn luyện model/LoRA hay train voice clone (RVC/F5 fine-tuning) ngay bên trong ứng dụng desktop; chỉ sử dụng checkpoint/LoRA có sẵn trên ComfyUI và API TTS có sẵn.
- **Không** thay đổi cấu trúc/tách rời các shared widgets dùng chung hiện tại nếu không thực sự cần mở rộng thông qua wrapper/props an toàn.

---

## 3. Phạm Vi Chi Tiết Theo 5 Phases Tuần Tự

> **Nguyên tắc phân kỳ:** Các Phase được thiết kế nối tiếp nhưng **kiểm thử và nghiệm thu độc lập**. Schema dữ liệu (`AppConfig`, `CharacterProfile`, `StoryboardShot`, `DramaProject`, `VideoTask`, `EditTimeline`, `TimelineClip`) mở rộng theo hướng **additive với giá trị mặc định an toàn**, bảo đảm file JSON cũ trong `data/` đọc lên không lỗi và không mất dữ liệu.

---

### PHASE 1 — Keyframe Photorealistic Tiên hiệp & Khóa mặt chặt
#### 1.1. Mục tiêu Phase 1
- Nâng cấp chất lượng ảnh Keyframe từ mức Anime/SDXL chung chung lên mức **Photorealistic Cổ trang Tiên hiệp / Live-Action điện ảnh** với độ nhất quán khuôn mặt cao qua nhiều góc máy và thay đổi trang phục theo từng giai đoạn cốt truyện.

#### 1.2. Phạm vi tính năng chi tiết
1. **Preset phong cách mới `xianxia_liveaction`:**
   - Bổ sung vào `STYLE_PRESETS` (`app/providers/base.py`) preset **`xianxia_liveaction`** (*"Cổ trang Tiên hiệp Người thật (Live-Action 8K)"*) với `prompt_suffix` tối ưu cho photorealistic Chinese xianxia film still, hanfu silk embroidery, cinematic atmospheric mist, real human skin pores/subsurface scattering, 85mm/35mm anamorphic lens và `negative_prompt` loại bỏ plastic skin, 3D CGI doll look, anime, distorted face, extra fingers.
   - Đồng bộ hiển thị preset mới ở `StoryboardPanel`, `CharacterSyncPanel`, `LocationSyncPanel` và `GeminiScriptProvider` (AI Đạo diễn hiểu ngữ cảnh Cổ trang Tiên hiệp Live-Action khi viết prompt).
2. **Nâng cấp `ComfyUIImageProvider` cho Photorealistic + Khóa mặt chặt:**
   - Hỗ trợ **chọn & áp dụng LoRA** (tải danh sách LoRA từ ComfyUI `/object_info/LoraLoader`, chọn LoRA + trọng số `lora_weight` trong Settings hoặc theo cấu hình ComfyUI).
   - Nâng cấp pipeline workflow ComfyUI hỗ trợ **3 chế độ khóa mặt / chi tiết mặt** (tùy năng lực node trên server ComfyUI và cấu hình người dùng):
     - **IP-Adapter FaceID Plus v2** (ưu tiên khóa đặc trưng khuôn mặt photorealistic, giữ nguyên hình khối ngũ quan).
     - **InstantID** (khóa danh tính đa góc mạnh cho chân dung Live-Action, hỗ trợ kết hợp ảnh mặt chuẩn).
     - **FaceDetailer (ADetailer/Impact Pack)** pass phục hồi chi tiết mắt, mũi, miệng ở cảnh trung/toàn để không bị méo mặt.
   - Hỗ trợ **Multi-Reference Blending** (nhận nhiều ảnh tham chiếu: tối đa 4 ảnh Face/Character + 2 ảnh Location hoặc ghép multi-ref node khi ComfyUI hỗ trợ thay vì chỉ lấy `valid_refs[0]` như hiện tại).
   - Tự động kiểm tra node & VRAM sẵn có trên server ComfyUI qua `comfyui_capability.py` (`GET /object_info` + `/system_stats`, cache TTL 60s) trong `test_connection()` (báo rõ trạng thái FaceID Plus v2 / InstantID / FaceDetailer / LoRA) và có **fallback an toàn** về IP-Adapter Plus / txt2img nếu server ComfyUI hiện tại thiếu node nâng cao; tự cảnh báo/chặn combo nặng khi local VRAM `< 6GB`.
3. **Tách `CharacterProfile` thành Face Anchor & Outfit/Stage Variants:**
   - Mở rộng `CharacterProfile` giữ nguyên `image_paths` (để tương thích ngược 100%) đồng thời bổ sung:
     - **Face Anchor:** ảnh khuôn mặt chuẩn (`face_anchor_paths` / ảnh khóa mặt chính diện rõ nét không che mặt) + mô tả đặc trưng khuôn mặt bất biến.
     - **Outfit / Stage Variants:** danh sách biến thể trang phục / cảnh giới (ví dụ: `"Phàm nhân"`, `"Luyện khí - Áo lam"`, `"Hóa thần - Chiến giáp vàng"`), mỗi biến thể gồm tên giai đoạn, mô tả trang phục/tóc/khí chất và ảnh tham chiếu riêng (tối đa 4 ảnh/biến thể).
   - Cập nhật UI `CharacterSyncPanel` để quản lý trực quan vùng **Face Anchor (Khóa mặt gốc)** và vùng **Outfit/Stage Variants (Trang phục theo giai đoạn)**; dữ liệu cũ có `image_paths` khi load lên tự map hiển thị an toàn mà không ghi đè mất ảnh cũ.
   - Cho phép mỗi `StoryboardShot` trong `StoryboardPanel` chọn/gán `character_variants` (nhân vật dùng biến thể trang phục nào ở cảnh đó); `_BatchKeyframeWorker` tự ưu tiên lấy Face Anchor để khóa mặt và mô tả/ảnh Variant để giữ đúng trang phục theo cảnh.

#### 1.3. Giả định tự chốt (Phase 1)
- Khi một `CharacterProfile` cũ chỉ có `image_paths` mà chưa thiết lập `face_anchor_paths`, hệ thống coi `image_paths[0]` (hoặc toàn bộ `image_paths`) là fallback tham chiếu mặt mặc định, không bắt buộc người dùng nhập lại hồ sơ cũ.
- `FaceDetailer` & `InstantID` yêu cầu VRAM cao hơn (`>= 8GB–12GB`), nên nếu người dùng chạy ComfyUI local RTX 3050 4GB thì UI hiển thị cảnh báo khuyến nghị dùng Remote ComfyUI URL (Colab/RunPod) khi bật combo InstantID + FaceDetailer ở độ phân giải SDXL.
- Nếu ComfyUI checkpoint đang chọn là checkpoint Realistic (ví dụ Flux/SDXL Realistic/MajicMIX/ChilloutMix/EpicRealism), `_enhance_positive_prompt` không ép từ khóa phong cách Anime/2D xung đột khi `style_preset` là `xianxia_liveaction` hoặc `cinematic_real`.

#### 1.4. Tiêu chí nghiệm thu (Phase 1)
- **AC-P1-01:** Given người dùng mở `StoryboardPanel`, `CharacterSyncPanel` hoặc `LocationSyncPanel`, When chọn danh sách Phong cách, Then tùy chọn **`xianxia_liveaction`** hiển thị đầy đủ với mô tả tiếng Việt rõ ràng và prompt/negative prompt thuần Live-Action Cổ trang Tiên hiệp (không lẫn từ khóa anime/cartoon).
- **AC-P1-02:** Given một `CharacterProfile` đã có trong `data/characters.json` theo schema cũ (chỉ có `image_paths`), When ứng dụng khởi động và load `CharacterSyncPanel`, Then hồ sơ hiển thị bình thường không lỗi, giữ nguyên danh sách ảnh cũ và cho phép bổ sung Face Anchor + tối thiểu 1 Outfit/Stage Variant rồi lưu lại an toàn.
- **AC-P1-03:** Given server ComfyUI có cài FaceID Plus v2 / InstantID / FaceDetailer / LoRA (hoặc mock `/object_info` tương ứng), When người dùng bấm *Kiểm tra ComfyUI* và *Tải LoRA* trong Settings rồi vẽ keyframe trong `StoryboardPanel`, Then workflow API gửi lên ComfyUI chứa đúng node LoRA, FaceID/InstantID, Multi-Ref và FaceDetailer theo cấu hình; nếu server thiếu node nâng cao, hệ thống tự fallback sang nhánh khả dụng và log cảnh báo rõ ràng (không crash).
- **AC-P1-04:** Given một `StoryboardShot` có 1 nhân vật được gán Outfit Variant `"Chiến giáp vàng"`, When chạy `_BatchKeyframeWorker`, Then prompt và reference images truyền vào `ImageProvider` ưu tiên sử dụng Face Anchor để khóa mặt cùng mô tả/ảnh của Variant `"Chiến giáp vàng"` thay cho trang phục mặc định.

---

### PHASE 2 — Multi-Engine Video Generation (Hybrid ComfyUI Wan 2.1/2.2 + fal.ai Kling/Wan)
#### 2.1. Mục tiêu Phase 2
- Phá vỡ giới hạn chỉ dùng Gemini `interactions`/`veo` vốn đắt và thiếu kiểm soát chuyển động Live-Action Cổ trang; cung cấp đa động cơ tạo video I2V & First-Last Frame chất lượng cao qua **ComfyUI (Wan 2.1 / Wan 2.2 — hỗ trợ cả Local lẫn GPU Cloud URL)** và **fal.ai (Kling / Wan)**, tích hợp liền mạch vào `TaskQueueManager` và UI.

#### 2.2. Phạm vi tính năng chi tiết
1. **Dịch vụ `ComfyUIVideoService` (Wan 2.1 / Wan 2.2):**
   - Hỗ trợ chạy qua cùng cơ chế URL ComfyUI linh hoạt (Local `http://127.0.0.1:8188` hoặc Remote GPU Cloud `https://...trycloudflare.com` / RunPod proxy URL, có tùy chọn URL riêng cho Video ComfyUI nếu người dùng tách 2 máy Image & Video).
   - Hỗ trợ 2 chế độ cốt lõi:
     - **Image-to-Video (I2V):** Nhận `start_image` + `motion_prompt` + `negative_prompt` + `duration_seconds` + `aspect_ratio` (9:16 / 16:9).
     - **First-Last Frame (`START_END_FRAME`):** Nhận cả `start_image` và `end_image` để chuyển tiếp mượt giữa 2 keyframe liên tiếp (đánh kiếm, biến hình, chuyển cảnh).
   - Hỗ trợ cấu hình model Wan 2.1 / Wan 2.2 (`14B`, `5B`, `1.3B` hoặc GGUF quantized), số frames/fps, steps, CFG, shift/motion strength; upload ảnh input qua `/upload/image`, submit `/prompt`, poll `/history/{prompt_id}`, tải file `.mp4`/`.webp`/video output từ `/view` về `outputs/` và hỗ trợ hủy tác vụ (`/interrupt`) qua `cancel_event`.
2. **Dịch vụ `FalVideoService` (Kling / Wan qua fal.ai):**
   - Tận dụng `AppConfig.fal_api_key` đã có sẵn để gọi REST Queue API của `fal.ai` (`queue.fal.run`) bằng `requests` sẵn có (không cài thêm `fal-client` SDK).
   - Hỗ trợ các endpoint chuẩn cho I2V và First-Last Frame (ví dụ: Kling 1.6 / 2.0 / 2.1 Pro/Standard I2V & Start-End Frame, Wan 2.1 / 2.2 I2V trên fal.ai — cho phép chọn từ danh sách gợi ý hoặc nhập model endpoint ID).
   - Xử lý upload/encode ảnh đầu vào (base64 data URI hoặc upload lên endpoint storage nếu cần), submit job vào queue, polling trạng thái theo `poll_interval`, hỗ trợ `cancel_event`, tải video MP4 đầu ra về local.
3. **Tích hợp `TaskQueueManager` & Schema `VideoTask`:**
   - Mở rộng `TaskQueueManager._run_task()` điều phối theo `task.engine`:
     - `"interactions"` / `"veo"` → `GeminiVideoService` (giữ nguyên 100%).
     - `"comfyui_wan"` → `ComfyUIVideoService`.
     - `"fal_kling"` / `"fal_wan"` (hoặc `"fal"` với `task.model` là endpoint fal.ai) → `FalVideoService`.
   - Cập nhật `_prepare_task_for_retry()` để tôn trọng engine/model đã chọn hoặc đồng bộ đúng từ `AppConfig` mới mà không ép sai sang `"interactions"`.
   - Giữ nguyên cơ chế phát signal `shot_video_completed(project_id, shot_id, saved_path)` để `StoryboardPanel` tự động cập nhật `shot.video_path` và trạng thái `video_done`.
4. **Cập nhật UI (`SettingsPanel`, `StoryboardPanel`, `ImageToVideoPanel`, `StartEndPanel`, `CharacterSyncPanel`):**
   - `SettingsPanel`: Mở rộng `engine_combo` thêm **ComfyUI Video (Wan 2.1 / 2.2 — Local hoặc GPU Cloud URL)** và **fal.ai Video (Kling / Wan Cloud API)**; giữ nguyên 100% shared widget `VideoOptionsBar`, chỉ thêm helper `validate_engine_credentials` trong `app/config.py` và ngoại lệ tối thiểu tại `_on_enqueue_requested` / `_refresh_header_badges` của `app/ui/main_window.py`. Chế độ đặc thù Gemini (`VIDEO_EDIT` / `CHARACTER_SYNC`) giữ nguyên phạm vi Gemini và hiển thị thông báo rõ nếu user đang chọn `comfyui_wan`/`fal`.
   - `StoryboardPanel` & các tab Video (`ImageToVideoPanel`, `StartEndPanel`): Cho phép thấy rõ đang render bằng engine nào (hiển thị/override trên toolbar riêng ngoài `VideoOptionsBar`) trước khi đẩy vào `TaskQueueManager`.

#### 2.3. Giả định tự chốt (Phase 2)
- Vì `.venv` không cài thêm package mới, `FalVideoService` giao tiếp trực tiếp với fal.ai REST Queue API (`https://queue.fal.run/...`) bằng `requests` + `Authorization: Key <fal_api_key>` và gửi ảnh dạng `data:image/png;base64,...` (hoặc JPEG nén nhẹ nếu vượt ngưỡng kích thước) để tránh phụ thuộc SDK ngoài.
- Với `ComfyUIVideoService`, đầu ra ưu tiên node `VHS_VideoCombine` (trả về `gifs`/`videos` MP4 trong `/history`) hoặc `SaveVIDEO`/`SaveAnimatedWEBP` (tự convert sang MP4 qua `FFmpegService` nếu server trả về WebP/PNG sequence).
- Tham số thời lượng của Wan/Kling (ví dụ 5s hoặc 10s ở Kling, 81 frames ~5s ở Wan) được ánh xạ thông minh từ `task.duration_seconds` sang giá trị hợp lệ gần nhất của từng engine mà không báo lỗi validation vặt.

#### 2.4. Tiêu chí nghiệm thu (Phase 2)
- **AC-P2-01:** Given người dùng vào `SettingsPanel`, When chọn Engine Video là `ComfyUI Wan 2.1/2.2` hoặc `fal.ai (Kling / Wan)`, nhập URL ComfyUI (local hoặc cloud) / `fal_api_key` và bấm *Lưu cài đặt*, Then cấu hình được lưu vào `data/config.json` và tải lại chính xác sau khi khởi động lại app; các `config.json` cũ không có field mới vẫn load thành công với giá trị mặc định.
- **AC-P2-02:** Given một `VideoTask` (chế độ `IMAGE_TO_VIDEO` hoặc `START_END_FRAME`) có `engine = "comfyui_wan"`, When đưa vào `TaskQueueManager` và chạy, Then `TaskQueueManager` điều phối sang `ComfyUIVideoService`, upload ảnh đầu/cuối, submit workflow Wan, poll tiến độ và lưu MP4 về `output_dir`, phát signal `shot_video_completed` cập nhật `StoryboardShot.status = "video_done"`.
- **AC-P2-03:** Given một `VideoTask` có `engine = "fal"` (Kling hoặc Wan) và `fal_api_key` hợp lệ, When chạy qua `TaskQueueManager`, Then `FalVideoService` submit qua fal.ai queue API, hỗ trợ hủy giữa chừng qua `cancel_event`, tải file MP4 về local và cập nhật `TaskStatus.COMPLETED`.
- **AC-P2-04:** Given tác vụ `comfyui_wan` hoặc `fal` thất bại (mất kết nối, sai key, thiếu node Wan trên server), When người dùng bấm *Chạy lại* trên `ResultsPanel`/`TaskQueueManager`, Then task chuyển về `PENDING` và chạy lại đúng engine cấu hình mà không bị ghi đè nhầm thành `"interactions"`.

---

### PHASE 3 — Lip-Sync & Talking-Head Pipeline
#### 3.1. Mục tiêu Phase 3
- Biến các cảnh nhân vật nói chuyện (Close-Up / Medium Shot) từ video AI câm thành cảnh **khớp khẩu hình (Lip-Sync) và biểu cảm khuôn mặt tự nhiên** đồng bộ trực tiếp với file audio TTS của từng shot trong `AutoEditPanel`.

#### 3.2. Phạm vi tính năng chi tiết
1. **Dịch vụ `LipSyncService`:**
   - Hỗ trợ đa backend tương thích kiến trúc Hybrid:
     - **ComfyUI Lip-Sync:** Hỗ trợ workflow **LatentSync**, **Sonic**, hoặc **LivePortrait** (tự động phát hiện hoặc cho phép chọn mode trong cấu hình; tự kiểm tra node sẵn có trên ComfyUI server trước khi chạy).
     - **fal.ai Lip-Sync (Optional):** Gọi endpoint lip-sync của `fal.ai` (ví dụ `fal-ai/latentsync` / `fal-ai/sync-lipsync`) khi người dùng chọn chạy Cloud API.
   - Đầu vào cho mỗi shot: `source_video` (hoặc `keyframe_path` nếu là cảnh tĩnh dùng LivePortrait/Sonic Talking-Head) + `audio_path` (file TTS `.mp3`/`.wav` của shot đó).
   - Chuẩn hóa audio đầu vào (nếu backend yêu cầu WAV 16kHz/48kHz thì tự convert tạm bằng `FFmpegService`).
   - Lưu file đầu ra không phá hủy bản gốc (ví dụ `data/projects/<id>/lipsync/shot_<id>_lipsync.mp4`) và lưu vào trường `lipsync_video_path` trên `StoryboardShot` (hoặc cờ sử dụng trên `TimelineClip`), giữ nguyên `video_path` gốc để người dùng có thể bật/tắt so sánh hoặc hoàn tác.
2. **Tích hợp quy trình Lip-Sync vào `AutoEditPanel` & `Timeline`:**
   - Trong `AutoEditPanel`, bổ sung nhóm điều khiển **Lip-Sync Khớp Khẩu Hình**:
     - Chọn backend Lip-Sync (`ComfyUI LatentSync`, `ComfyUI Sonic`, `ComfyUI LivePortrait`, `fal.ai Lip-Sync`).
     - Nút **"👄 Chạy Lip-Sync cho cảnh chọn"** và **"👄 Chạy Lip-Sync hàng loạt (các cảnh có TTS)"** chạy trên QThread nền có progress bar, log chi tiết và nút Dừng (`cancel_event`).
     - Cột trạng thái Lip-Sync & checkbox bật/tắt dùng bản Lip-Sync cho từng shot trên `clip_table` (tự động gợi ý bật cho shot có thoại + `speaker != "Người dẫn chuyện"` + có video/keyframe khuôn mặt, tránh chạy thừa lên cảnh dẫn chuyện hoặc cảnh toàn).
   - `build_timeline_from_project()` và `AutoEditService` tự động ưu tiên dùng `lipsync_video_path` khi shot bật Lip-Sync và file tồn tại trên đĩa; fallback mượt về `video_path` / `keyframe_path` nếu chưa có hoặc tắt Lip-Sync.

#### 3.3. Giả định tự chốt (Phase 3)
- Đối với trường hợp thời lượng video I2V (vd 5s) ngắn hơn hoặc dài hơn file audio TTS (vd 6.5s hoặc 3.2s), `LipSyncService` tự xử lý đồng bộ/loop-pingpong hoặc pad frame cuối trước/sau khi gửi backend lip-sync để không bị mất tiếng hoặc đứng hình giữa câu thoại.
- Khi một shot đã chạy Lip-Sync thành công rồi người dùng tạo lại TTS mới (`_regenerate_selected_tts` hoặc `_generate_all_tts`), trạng thái Lip-Sync của shot đó được đánh dấu là cần cập nhật (*stale / cần chạy lại*) để tránh lệch tiếng mới – khẩu hình cũ.
- Với người dùng chỉ có RTX 3050 4GB tại local, hệ thống mặc định khuyến nghị trỏ `ComfyUI URL` sang GPU Cloud hoặc dùng `fal.ai Lip-Sync` thay vì chạy LatentSync/Sonic local 4GB.

#### 3.4. Tiêu chí nghiệm thu (Phase 3)
- **AC-P3-01:** Given một `DramaProject` có các shot đã có file TTS (`audio_path`) và `video_path` (hoặc `keyframe_path`), When người dùng chọn backend Lip-Sync trong `AutoEditPanel` và bấm *Chạy Lip-Sync cho cảnh chọn* hoặc *Chạy Lip-Sync hàng loạt*, Then worker nền xử lý từng shot hợp lệ, hiển thị tiến độ %, cho phép bấm *Dừng* giữa chừng và lưu file kết quả vào thư mục dự án mà không ghi đè mất `video_path` gốc.
- **AC-P3-02:** Given shot có `speaker == "Người dẫn chuyện"` hoặc không có `audio_path`, When chạy chế độ *Lip-Sync hàng loạt thông minh*, Then hệ thống tự bỏ qua các shot này và ghi log lý do rõ ràng, không gửi request thừa lên ComfyUI/fal.ai.
- **AC-P3-03:** Given một shot đã có `lipsync_video_path` hợp lệ và đang bật dùng Lip-Sync, When dựng `EditTimeline` và xuất MP4 qua `AutoEditService`, Then clip đó sử dụng file video đã Lip-Sync; khi người dùng bỏ tích dùng Lip-Sync cho shot đó và dựng lại, hệ thống quay về sử dụng `video_path` gốc.
- **AC-P3-04:** Given shot đã có `lipsync_video_path` nhưng người dùng sửa lời thoại và bấm *Tạo lại TTS riêng cảnh này*, When TTS mới hoàn tất, Then UI hiển thị trạng thái cảnh báo Lip-Sync đã cũ so với audio mới để người dùng chạy lại đúng cảnh đó.

---

### PHASE 4 — Hậu kỳ Điện ảnh & Đồ họa Reels 9:16
#### 4.1. Mục tiêu Phase 4
- Nâng tầm video xuất ra từ mức "ghép clip + phụ đề cơ bản" thành **phim ngắn Reels/TikTok 9:16 chuẩn điện ảnh** vượt trội so với video mẫu: màu phim Cổ trang Tiên hiệp đồng nhất qua LUT `.cube`, chuyển động mượt `1080×1920 @ 30–60fps`, phụ đề nằm đúng vùng an toàn 9:16 không bị giao diện TikTok/Reels che và có highlight kiểu karaoke, thẻ tên nhân vật thư pháp khi xuất hiện lần đầu, lớp âm thanh SFX + hiệu ứng VFX overlay và màn Outro `"Còn tiếp..."` giữ chân người xem sang tập sau.

#### 4.2. Phạm vi tính năng chi tiết
1. **Color Grading với LUT `.cube` (`lut3d`):**
   - Bổ sung cấu hình **Color Grading LUT** trên `EditTimeline` / `AutoEditPanel`: chọn file `.cube` từ máy hoặc từ thư mục preset (`resources/luts/`), kèm thanh **Cường độ LUT (0–100%)** (pha trộn giữa màu gốc và màu sau `lut3d` qua filter `split`/`blend` hoặc `lut3d` trực tiếp).
   - Áp dụng đồng nhất trên tất cả các segment để khắc phục hiện tượng lệch tone màu giữa các cảnh tạo bởi AI.
2. **Tùy chọn Upscale & Nâng FPS (`RIFE` / FFmpeg fallback) đạt `1080×1920 @ 30–60fps`:**
   - Mở rộng `AutoEditPanel` (`fps_combo` thêm `60 fps` bên cạnh `24 fps`, `30 fps`; giữ `1080p` mặc định 9:16 ra `1080×1920`) và bổ sung chế độ **Nâng cấp chất lượng (Upscale / Frame Interpolation)**:
     - **Tắt (FFmpeg Scale/FPS chuẩn):** Nhanh nhất cho máy local.
     - **FFmpeg High-Quality (`lanczos` + `minterpolate`):** Chạy offline bằng `bin/ffmpeg.exe` sẵn có, không cần GPU mạnh.
     - **ComfyUI Upscale / RIFE (`RIFE_VFI` + ESRGAN/UpscaleModel):** Gửi segment hoặc video qua ComfyUI (local hoặc GPU Cloud URL) để nội suy 60fps và upscale nét 1080×1920 mượt không bóng ma.
3. **Vùng an toàn phụ đề 9:16 (72–78%) & Kiểu chữ / Highlight Karaoke:**
   - Nâng cấp `generate_ass_subtitles()` trong `app/services/auto_edit_service.py`:
     - Khi `aspect_ratio == "9:16"`, tự động đặt vị trí phụ đề nằm trong **vùng an toàn 72–78% chiều cao** theo thông số chốt: `MarginV = int(h * 0.24)`, `MarginL = int(w * 0.08)`, `MarginR = int(w * 0.16)` (lệch nhẹ né cột nút tương tác bên phải TikTok/Reels/Shorts).
     - Hỗ trợ chọn **kiểu phụ đề**: *Tiêu chuẩn Viền Đen*, *Cổ trang Vàng Kim / Thư pháp*, và **Highlight Karaoke theo cụm từ/từng từ** (`SubtitleCue.words` cho Edge-TTS + `weighted word split` cho Gemini / ElevenLabs / F5-TTS, sinh thẻ ASS `\kf`).
     - Mọi file LUT (`.cube`), VFX, SFX, Font đều được copy/stage sang tên ASCII ngắn trong `work_dir` trước khi gọi FFmpeg; khi bật `ffmpeg_hq` (`minterpolate` 60fps), tự động giảm `max_workers = 2` bảo vệ RAM.
4. **Thẻ giới thiệu nhân vật thư pháp (`Character Intro Card`):**
   - Cho phép đánh dấu trên shot hoặc clip: *"Giới thiệu nhân vật"* (chọn nhân vật, danh hiệu/cảnh giới phụ, ví dụ: `"Lâm Thanh Huyền · Trúc Cơ Kỳ"`).
   - Tạo overlay PNG trong suốt (tương tự cơ chế `_draw_hud_canvas` bằng `Pillow` sẵn có) theo phong cách **cuộn thư pháp / khung ấn triện Cổ trang** (nền bán trong suốt, viền vàng/mực tàu, font thư pháp/serif hỗ trợ đầy đủ tiếng Việt nếu có trong `resources/fonts/` hoặc fallback font hệ thống) và overlay trượt/fade-in ở phần đầu clip trong `AutoEditService`.
5. **Kênh SFX + VFX Overlay Blend + Outro `"Còn tiếp..."`:**
   - **Kênh SFX theo từng Clip:** Mỗi `TimelineClip` hỗ trợ gắn file hiệu ứng âm thanh (`sfx_path`, `sfx_volume`, `sfx_offset_sec` — ví dụ tiếng kiếm rít, sấm sét, gió rít, tiếng chuông linh khí) trộn cùng giọng TTS và BGM trong FFmpeg (không bị BGM ducking làm méo hoặc có thể cấu hình riêng).
   - **VFX Overlay Blend:** Hỗ trợ gắn video/ảnh hiệu ứng phủ toàn màn hình hoặc theo clip (`vfx_overlay_path`, `vfx_blend_mode`: `screen` / `add` / `overlay`, `vfx_opacity` — ví dụ cánh hoa rơi, hạt linh khí, tia sét, khói sương) blend trực tiếp bằng FFmpeg `blend`/`colorkey`/`format=yuva420p` trước bước burn phụ đề.
   - **Outro `"Còn tiếp..."`:** Tùy chọn tự động tạo/chèn **Outro Card (2–3 giây cuối)** với hiệu ứng fade-to-dark, chữ thư pháp `"Còn tiếp..."` (cho phép sửa nội dung text, ví dụ `"Tập sau: Huyết Chiến Thanh Vân Tông — Còn tiếp..."`) kèm âm thanh kết tập nhẹ nhàng.

#### 4.3. Giả định tự chốt (Phase 4)
- Toàn bộ thao tác Color LUT (`lut3d`), VFX Overlay (`blend=all_mode=screen`), Karaoke ASS, Character Intro Card PNG, SFX mix và Outro `"Còn tiếp..."` thực hiện bằng `Pillow` + `bin/ffmpeg.exe` sẵn có, không cài thêm thư viện Python (`moviepy`, `opencv`, v.v.).
- Font thư pháp/cổ trang tiếng Việt nếu chưa được người dùng đặt trong `resources/fonts/` sẽ tự fallback sang font Windows có đủ dấu tiếng Việt (`timesbd.ttf`, `segoeuib.ttf`...) để tuyệt đối không xảy ra lỗi ô vuông (`tofu`) hoặc mất dấu tiếng Việt.
- Khi `aspect_ratio == "16:9"`, phụ đề giữ nguyên vị trí đáy tiêu chuẩn (`MarginV ~ 6.5%`), chỉ kích hoạt vùng an toàn `72–78%` khi `aspect_ratio == "9:16"` (hoặc khi người dùng bật tùy chọn *Vùng an toàn TikTok/Reels*).

#### 4.4. Tiêu chí nghiệm thu (Phase 4)
- **AC-P4-01:** Given một `EditTimeline` 9:16 có cấu hình file LUT `.cube` (với cường độ `10–100%`), When xuất video qua `AutoEditService`, Then lệnh FFmpeg áp dụng filter `lut3d` đúng đường dẫn (escape an toàn đường dẫn Windows) và video MP4 đầu ra có màu sắc đã grade đồng nhất qua mọi clip.
- **AC-P4-02:** Given người dùng chọn đầu ra `1080p` + `60 fps` trên project `9:16` và chọn chế độ Upscale/RIFE (FFmpeg `minterpolate` hoặc ComfyUI RIFE/Upscale), When hoàn tất render, Then file MP4 đầu ra có kích thước chính xác `1080×1920` và frame rate `60 fps` (kiểm tra qua `ffprobe`).
- **AC-P4-03:** Given một project `9:16` bật phụ đề kiểu Karaoke và vùng an toàn, When `generate_ass_subtitles` tạo file `.ass` và burn vào video, Then file `.ass` có `PlayResX=1080`, `PlayResY=1920`, `MarginV = int(1920 * 0.24)`, `MarginL = int(1080 * 0.08)`, `MarginR = int(1080 * 0.16)` và các dòng `Dialogue` có tag highlight karaoke `\kf` hoạt động trên mọi backend TTS (cả `words` từ Edge-TTS lẫn `weighted word split`).
- **AC-P4-04:** Given một clip có gắn `Character Intro Card` (tên + danh hiệu), `sfx_path`, `vfx_overlay_path` (chế độ `screen`) và bật `Outro "Còn tiếp..."`, When render `AutoEditService` hoàn tất, Then video thành phẩm hiển thị đúng thẻ nhân vật tiếng Việt có dấu, lớp VFX hòa trộn không che đen nền, nghe rõ SFX đúng thời điểm clip, và có màn Outro `"Còn tiếp..."` ở cuối video.

---

### PHASE 5 — Sản xuất Dài tập & TTS Truyền cảm
#### 5.1. Mục tiêu Phase 5
- Mở rộng quy mô sản xuất từ clip ngắn 10–30 cảnh sang **phim bộ dài tập lên tới 120 cảnh/tập**, hỗ trợ **ghép nhiều tập thành tuyển tập / phim dài (`Compilation`)** kèm màn ngăn chuyển tập, và nâng cấp **giọng đọc TTS đa cảm xúc chuẩn phim truyện** bằng ElevenLabs API & Local F5-TTS / VietTTS HTTP API song song với Edge-TTS / Gemini TTS.

#### 5.2. Phạm vi tính năng chi tiết
1. **Nới giới hạn `shots_spin` lên `120` cảnh/tập & Chia lô AI Đạo diễn:**
   - Cập nhật `StoryboardPanel.shots_spin` lên `range(4, 120)`.
   - Nâng cấp `GeminiScriptProvider.generate_storyboard()` hỗ trợ **chia lô thông minh (Multi-Batch / Act Generation)** khi `num_shots > 25`: chia kịch bản thành nhiều hồi liên tiếp (mỗi hồi ~20–25 cảnh), truyền bối cảnh tóm tắt + hồ sơ nhân vật/địa điểm từ hồi trước để không bị đứt mạch hay tràn token, giữ tổng `shots` đạt đúng số lượng yêu cầu (hoặc tối ưu sát yêu cầu), có callback tiến độ theo từng hồi và hỗ trợ hủy giữa chừng.
   - Tối ưu hiệu năng bảng `shot_table` / `clip_table` và lưu dự án khi có 80–120 cảnh (tránh lag UI khi load icon/thumbnail hàng loạt).
2. **`CompilationService` — Ghép nhiều tập kèm màn ngăn chuyển tập:**
   - Tạo dịch vụ `CompilationService` cho phép người dùng chọn từ `2` tập (`DramaProject` đã có video export hoặc timeline) trở lên, sắp xếp thứ tự tập (`Tập 1 → Tập 2 → ...`).
   - Hỗ trợ **Màn ngăn chuyển tập (Episode Intermission / Chapter Card)** tự động render giữa các tập (ví dụ `2.0–3.0s`, nền tối/ảnh bìa mờ + tiêu đề tập tiếp theo bằng chữ thư pháp/hiện đại tiếng Việt + nhạc hiệu chuyển tập hoặc fade-in/fade-out êm ái).
   - Ghép nối liền mạch chuẩn hóa cùng độ phân giải (`1080×1920` hoặc `1920×1080`), fps và sample rate âm thanh (48kHz stereo) qua FFmpeg, đồng thời gộp xuất file phụ đề `.srt` tổng hợp tương ứng với mốc thời gian mới của bản ghép.
   - Bổ sung UI chọn ghép nhiều tập (tích hợp trong `AutoEditPanel` hoặc tab/hộp thoại *Ghép Tuyển tập / Nhiều tập* gọi từ `AutoEditPanel`).
3. **Nâng cấp `TTSProvider` hỗ trợ ElevenLabs API & Local F5-TTS / VietTTS HTTP API:**
   - Giữ nguyên **Edge-TTS** (miễn phí) và **Gemini TTS** (`gemini-tts:*`) làm lựa chọn mặc định, tương thích ngược 100%.
   - Bổ sung **ElevenLabs API** (`elevenlabs:<voice_id>`):
     - Cấu hình `elevenlabs_api_key`, `elevenlabs_model_id` (mặc định `eleven_multilingual_v2` / `eleven_flash_v2_5`) trong `AppConfig` & `SettingsPanel`.
     - Hỗ trợ tải/nhập danh sách giọng ElevenLabs và chỉnh tham số cảm xúc (`stability`, `similarity_boost`, `style`) theo `shot.emotion`.
   - Bổ sung **Local F5-TTS / VietTTS HTTP API** (`local_tts:<voice_preset>`):
     - Cấu hình `local_tts_url` (ví dụ `http://127.0.0.1:7860` / API endpoint chuẩn HTTP POST), chọn mode tương thích (Gradio/FastAPI REST JSON hoặc multipart audio ref + text) và cho phép gắn **mẫu giọng tham chiếu (`ref_audio_path` + `ref_text`)** trên từng `CharacterProfile` hoặc cấu hình chung để clone giọng truyền cảm tiếng Việt qua server Local/Colab HTTP mà không cài thêm package vào `.venv`.
   - Cập nhật `DEFAULT_VIETNAMESE_VOICES`, `CharacterSyncPanel` (chọn giọng nhân vật) và `AutoEditPanel` (chọn giọng mặc định & test giọng nhanh).

#### 5.3. Giả định tự chốt (Phase 5)
- Khi dùng **Local F5-TTS / VietTTS HTTP API**, ứng dụng giao tiếp qua chuẩn REST HTTP (`requests.post`) tới server đang chạy riêng (Local hoặc Colab/LAN) — không nhúng model F5-TTS/VietTTS trực tiếp vào `.venv` của ứng dụng desktop để bảo toàn ràng buộc không cài thêm thư viện.
- Với **CompilationService**, nếu các tập được chọn có video export đã render sẵn (`last_export_path` tồn tại), hệ thống ghép trực tiếp các file MP4 đã export đó (re-encode nhẹ hoặc normalize stream về thông số đích đã chọn để tránh lỗi lệch codec/FPS khi nối `concat`); nếu một tập chưa xuất MP4 thì cảnh báo rõ tập nào chưa xuất thay vì tự động chạy lại toàn bộ 120 cảnh bất ngờ.
- Khi tách batch sinh kịch bản 120 cảnh, mỗi batch mất ~5–10s gọi Gemini; UI cần hiển thị tiến độ rõ (`Đang chia hồi 2/5: cảnh 26–50...`) để người dùng không tưởng app bị treo.

#### 5.4. Tiêu chí nghiệm thu (Phase 5)
- **AC-P5-01:** Given người dùng mở `StoryboardPanel`, When điều chỉnh `shots_spin`, Then có thể chọn tối đa `120` cảnh; khi bấm *AI Đạo diễn tách kịch bản* với `num_shots = 80` hoặc `120`, `GeminiScriptProvider` chia batch tuần tự, trả về danh sách shot liên tục đánh số `1..N` đầy đủ trường dữ liệu mà không bị lỗi cắt JSON.
- **AC-P5-02:** Given người dùng chọn `>= 2` tập phim đã có file video xuất, bật tùy chọn *Màn ngăn chuyển tập* và chạy `CompilationService`, When hoàn tất, Then xuất ra 1 file MP4 tuyển tập hoàn chỉnh gồm Tập 1 → Màn ngăn chuyển tập 2 (hiển thị đúng tên Tập 2 tiếng Việt có dấu) → Tập 2, kèm file `.srt` tổng hợp có mốc thời gian khớp chính xác sau khi cộng dồn thời lượng màn ngăn.
- **AC-P5-03:** Given người dùng cấu hình `elevenlabs_api_key` trong `SettingsPanel` và gán giọng `elevenlabs:<voice_id>` cho một nhân vật (hoặc giọng mặc định), When chạy TTS trong `AutoEditPanel`, Then `TTSProvider` gọi ElevenLabs API thành công, lưu file audio vào `data/projects/<id>/audio/`, đo đúng `duration_seconds` và tạo `subtitle_cues` khớp độ dài câu thoại.
- **AC-P5-04:** Given người dùng cấu hình `local_tts_url` trỏ tới HTTP API của F5-TTS / VietTTS (kèm `ref_audio_path` nếu cần) và gán giọng `local_tts:...`, When chạy TTS, Then `TTSProvider` gửi request HTTP thành công, nhận WAV/MP3 trả về, cập nhật audio cho shot; khi server HTTP tắt hoặc URL sai, báo lỗi tiếng Việt rõ ràng và không làm crash `AutoEditPanel`.
- **AC-P5-05 (Tương thích ngược toàn cục sau cả 5 Phases):** Given dữ liệu dự án, nhân vật, cấu hình cũ từ phiên bản trước trong `data/`, When mở ứng dụng sau khi hoàn tất cả 5 Phases, Then toàn bộ dự án cũ, nhân vật cũ, lịch sử task cũ và 2 giọng mặc định Edge-TTS / Gemini TTS hoạt động bình thường không lỗi schema.

---

## 4. Luồng Người Dùng & Quy Tắc Nghiệp Vụ (Business Rules)

- **BR-01 (Luồng sản xuất chuẩn End-to-End 9:16 Live-Action):**
  1. **Cài đặt hạ tầng (Settings):** Chọn Engine Video (`ComfyUI Wan` / `fal.ai` / `Gemini`), URL ComfyUI (Local hoặc GPU Cloud), API Key (`Gemini` / `fal.ai` / `ElevenLabs`) / Local TTS URL.
  2. **Thiết lập Nhân vật (Character Sync):** Tạo `CharacterProfile` với **Face Anchor** (khóa mặt) + **Outfit/Stage Variants** (trang phục theo giai đoạn) + gán giọng đọc (`Edge-TTS`, `Gemini TTS`, `ElevenLabs`, hoặc `F5-TTS/VietTTS`).
  3. **Viết & Tách kịch bản (Storyboard):** Chọn phong cách `xianxia_liveaction`, khung hình `9:16`, số cảnh `4–120` → AI tách cảnh theo batch → gán biến thể trang phục cho từng cảnh → vẽ Keyframe bằng ComfyUI FaceID/InstantID/FaceDetailer.
  4. **Tạo Video hàng loạt (Task Queue):** Đưa các shot đã có Keyframe vào `TaskQueueManager` chạy I2V hoặc First-Last Frame qua `ComfyUIVideoService` (Wan 2.1/2.2) hoặc `FalVideoService` (Kling/Wan).
  5. **Thẩm định & Lip-Sync + Hậu kỳ (Auto-Edit):** Tạo TTS đa cảm xúc → chạy `LipSyncService` cho các shot nhân vật nói → tinh chỉnh LUT `.cube`, phụ đề Karaoke vùng an toàn 72–78%, Character Intro Card, SFX, VFX overlay, Outro `"Còn tiếp..."` → xuất `1080×1920 @ 30–60fps` MP4.
  6. **Đóng gói dài tập (Compilation):** Ghép nhiều tập đã xuất thành bản tuyển tập hoàn chỉnh kèm màn ngăn chuyển tập.
- **BR-02 (Bảo toàn tài nguyên gốc):** Lip-Sync và Upscale không bao giờ ghi đè phá hủy file keyframe/video I2V gốc; người dùng luôn có thể hoàn tác hoặc chọn dùng bản gốc trên Timeline.
- **BR-03 (Chính sách tương thích ngược dữ liệu):** Mọi thay đổi ở `AppConfig`, `CharacterProfile`, `StoryboardShot`, `DramaProject`, `VideoTask`, `EditTimeline`, `TimelineClip` chỉ thêm field tùy chọn có giá trị mặc định, tuyệt đối không đổi tên hay xóa field cũ trong `data/*.json`.
- **BR-04 (An toàn tài nguyên Local 4GB VRAM):** Không tự động kích hoạt chế độ nặng (Wan I2V 14B, LatentSync, RIFE ComfyUI) vào GPU Local 4GB mà không có cảnh báo hoặc lựa chọn từ người dùng; luôn có phương án cloud (`Remote ComfyUI URL` / `fal.ai`) hoặc fallback nhẹ (`FFmpeg`).
- **BR-05 (Không mở rộng dependency & không chạm `.env*`):** Toàn bộ 5 Phases chỉ sử dụng các thư viện đã có trong `.venv` (`requirements.txt`), `bin/ffmpeg.exe` / `bin/ffprobe.exe` và cấu hình qua `data/config.json`.

---

## 5. Edge Cases Nghiệp Vụ
1. **Server ComfyUI thay đổi giữa chừng (từ Local sang Colab/RunPod hoặc thiếu custom node):**
   - `ComfyUIImageProvider`, `ComfyUIVideoService`, `LipSyncService` phải kiểm tra khả năng node qua `/object_info` (có cache TTL hợp lý và nút làm mới); nếu thiếu FaceID/InstantID/FaceDetailer thì fallback sang IP-Adapter/txt2img; nếu thiếu Wan/LatentSync/RIFE thì báo rõ tên node/model thiếu bằng tiếng Việt để người dùng cài trên Colab/RunPod hoặc chuyển sang fal.ai/FFmpeg.
2. **File ảnh/video/LUT/SFX/VFX nằm ở đường dẫn tiếng Việt có dấu hoặc khoảng trắng trên Windows:**
   - Filter FFmpeg (`lut3d`, `ass`, `movie`/overlay) và `Pillow` phải xử lý escape đường dẫn hoặc chạy từ `work_dir` với tên file chuẩn hóa để FFmpeg không lỗi parser `:` / `\` / dấu tiếng Việt.
3. **Shot có thoại dài hơn thời lượng video I2V (vd TTS dài 7s, video Wan dài 5s) khi chạy Lip-Sync & Auto-Edit:**
   - `LipSyncService` và `AutoEditService` phải đồng bộ độ dài (ping-pong / slow-down hợp lý hoặc `tpad` clone frame mượt) để không bị cắt mất lời thoại hoặc lệch khẩu hình cuối câu.
4. **Người dùng sửa/tạo lại TTS sau khi đã chạy Lip-Sync:**
   - Hệ thống đánh dấu trạng thái Lip-Sync của shot là cần làm mới (*stale*) dựa trên hash/mtime hoặc đường dẫn audio cũ để tránh xuất video bị lệch tiếng-miệng.
5. **Tách kịch bản 120 cảnh bị mất mạng hoặc quá quota ở batch thứ 3/5:**
   - Các hồi/cảnh đã sinh hợp lệ ở batch trước có thể được giữ lại hoặc thông báo rõ batch thất bại để người dùng không mất trắng tiến độ.
6. **File JSON cũ thiếu các trường mới (`face_anchor_paths`, `variants`, `lipsync_video_path`, `lut_path`, `sfx_path`, `vfx_overlay_path`...):**
   - Tất cả phương thức `from_dict()` đều đọc an toàn với giá trị mặc định rỗng/False/mặc định chuẩn.

---

## 6. Tiêu Chí Nghiệm Thu Tổng Hợp (Cross-Phase Verification)
- **AC-SYS-01:** Toàn bộ suite kiểm thử tự động hiện có (`tests/test_audit_fixes.py`) và bộ unit test mới cho 5 Phases đều chạy **PASS** trong `.venv` hiện tại mà không cần cài thêm bất kỳ thư viện ngoài nào.
- **AC-SYS-02:** Không phát sinh thay đổi trái phép lên `.env*`, `requirements.txt` (không ép cài package mới) và không làm hỏng dữ liệu mẫu hiện có trong `data/`.
- **AC-SYS-03:** Người dùng có thể thực hiện khép kín tối thiểu 1 kịch bản ngắn `9:16` phong cách `xianxia_liveaction` từ Storyboard → Keyframe (Face Anchor + Variant) → Video Engine → TTS → Lip-Sync → Hậu kỳ (LUT + Safe-zone Karaoke + Intro Card + SFX/VFX + Outro) → Compilation 2 tập và mở xem được file MP4 đầu ra hợp lệ.

---

## 7. Giả Định Tự Chốt (Assumptions) & Ghi Chú Cho Architect

### 7.1. Giả định tự chốt tổng quát
1. **Phân tách kiến trúc UI:** Giao diện hiện tại sử dụng `PySide6` với `resources/style.qss` và các widget chia sẻ (`VideoOptionsBar`, `FlowLayout`, `ImageDropBox`, `AsyncCallThread`). Các mở rộng UI mới nên kế thừa hoặc bổ sung control theo từng panel liên quan, **tránh sửa phá vỡ hợp đồng của shared widgets**.
2. **Định dạng tài nguyên tĩnh:** Dự án có sẵn thư mục `resources/` tại `PROJECT_ROOT / "resources"`. Có thể quy ước các thư mục con tùy chọn `resources/luts/`, `resources/sfx/`, `resources/vfx/`, `resources/fonts/` để người dùng thả file vào hoặc chọn qua `QFileDialog` từ bất kỳ đâu trên máy.
3. **Thứ tự triển khai theo 5 Phases:** Architect cần thiết kế `02-tech-spec.md` phân rã rõ cấu trúc file/module và contract dữ liệu cho cả 5 Phases để Dev triển khai tuần tự sạch sẽ, dễ kiểm tra từng Phase mà không bị xung đột schema giữa các Phase.

### 7.2. Điểm cần Architect thẩm định hiệu năng / khả thi
1. **Chuẩn hóa Workflow JSON động cho ComfyUI:** ComfyUI server của người dùng có thể cài các phiên bản node khác nhau (`WanImageToVideo` vs `WanFunInpaintToVideo` vs `LatentSync` vs `Sonic` vs `VHS_VideoCombine`). Architect cần thiết kế lớp builder/adapter phát hiện node qua `/object_info` và/hoặc hỗ trợ template workflow JSON tùy biến để tránh hardcode tên class_type dễ gãy.
2. **Quản lý VRAM & Parallelism trên máy Local vs Cloud:** Trong `AutoEditService` (đang dùng `ThreadPoolExecutor(max_workers=4)` render FFmpeg song song) và `TaskQueueManager` (`max_concurrent`), khi bật `lut3d` + `VFX overlay` + `minterpolate` 1080×1920 @ 60fps trên 80–120 cảnh, cần tính toán giới hạn luồng/memory và đường dẫn FFmpeg trên Windows (tránh vượt giới hạn độ dài command line Windows ~32KB khi ghép `xfade` cho 120 cảnh!).
   - *Lưu ý cực kỳ quan trọng cho Architect:* `_stitch_segments()` hiện tại trong `auto_edit_service.py` dùng `cmd.extend(["-i", sp.name])` cho toàn bộ `seg_paths` trong một lệnh `filter_complex` duy nhất. Với **120 cảnh**, ghép 120 input + chuỗi `xfade`/`acrossfade` trong 1 lệnh FFmpeg sẽ làm tràn bộ nhớ RAM hoặc vượt giới hạn tham số/filter graph của FFmpeg! Architect **bắt buộc** phải thiết kế cơ chế **chunked/hierarchical stitching** (ghép theo lô 15–20 clip rồi nối lại) cho Phase 5 (120 cảnh) và `CompilationService`.
3. **Ánh xạ Payload cho fal.ai & Local TTS HTTP API:** Cần chuẩn hóa schema request/response cho `FalVideoService`, `LipSyncService` (fal.ai) và `TTSProvider` (`ElevenLabs`, `F5-TTS/VietTTS HTTP`) thuần bằng `requests`, có timeout, retry hợp lý và hỗ trợ `cancel_event` tức thời.
