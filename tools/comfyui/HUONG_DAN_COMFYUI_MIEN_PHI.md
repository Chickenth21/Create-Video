# Hướng dẫn tạo ảnh Anime 2D Đẹp & Miễn Phí 100% với ComfyUI

Ứng dụng đã được tích hợp sẵn **ComfyUI (`comfyui_free`)** kèm **IP-Adapter Plus**, cho phép lấy trực tiếp 4 ảnh góc nhân vật của bạn làm ảnh tham chiếu để giữ đồng bộ khuôn mặt và trang phục mà **không tốn đồng nào (không cần Billing Google)**.

Bạn có thể chọn 1 trong 2 cách dưới đây:

---

## Cách 1 (Khuyên dùng): Chạy miễn phí trên Google Colab GPU T4 (16GB VRAM)

**Ưu điểm:** Không nặng máy laptop, không tốn ổ cứng tải model (~7GB), vẽ mỗi ảnh SDXL nét căng chỉ mất **8–15 giây**, giữ mặt nhân vật chuẩn xác qua IP-Adapter.

1. Mở [Google Colab](https://colab.research.google.com/) bằng tài khoản Google bất kỳ.
2. Chọn **File → Upload notebook** và chọn file:
   `tools/comfyui/ComfyUI_Anime_Colab_Free.ipynb`
3. Vào menu **Runtime → Change runtime type → chọn T4 GPU → Save**.
4. Bấm chạy lần lượt **Cell 1**, **Cell 2**, rồi **Cell 3**.
5. Khi Cell 3 hiện ra link dạng `https://xxxxx.trycloudflare.com`:
   - Mở tab **Cài đặt** trong app **Gemini Video Studio**.
   - Chọn **Nguồn tạo Ảnh:** `🎨 Miễn phí Chất lượng cao — ComfyUI`.
   - Dán link đó vào ô **ComfyUI URL** → bấm **🔌 Kiểm tra ComfyUI** → bấm **💾 Lưu cài đặt**.

---

## Cách 2: Chạy Offline 100% trên Laptop (NVIDIA RTX 3050 4GB VRAM)

**Ưu điểm:** Không phụ thuộc mạng, không bị Google Colab ngắt phiên. Trên RTX 3050 4GB cần chạy ở chế độ `--lowvram` (mỗi ảnh 1024px mất khoảng 45–90 giây).

1. Tải **ComfyUI Portable Windows** chính chủ:
   - Link tải: https://github.com/comfyanonymous/ComfyUI/releases (chọn bản `ComfyUI_windows_portable_nvidia.7z`)
   - Giải nén ra ổ đĩa còn trống ít nhất 15GB (ví dụ `D:\ComfyUI_windows_portable`).
2. Tải Model **Anime 2D SDXL (`animagine-xl-3.1.safetensors`)**:
   - Link tải: https://huggingface.co/cagliostrolab/animagine-xl-3.1/resolve/main/animagine-xl-3.1.safetensors
   - Chép vào thư mục: `ComfyUI_windows_portable\ComfyUI\models\checkpoints\`
3. *(Tùy chọn để khóa mặt từ 4 ảnh góc)* Cài **IP-Adapter Plus**:
   - Giải nén hoặc `git clone` repo https://github.com/cubiq/ComfyUI_IPAdapter_plus vào `ComfyUI\custom_nodes\ComfyUI_IPAdapter_plus`
   - Tải 2 file model sau:
     - `model.safetensors` → đổi tên thành `CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors` chép vào `ComfyUI\models\clip_vision\`
       (Link: https://huggingface.co/h94/IP-Adapter/resolve/main/models/image_encoder/model.safetensors)
     - `ip-adapter-plus_sdxl_vit-h.safetensors` chép vào `ComfyUI\models\ipadapter\`
       (Link: https://huggingface.co/h94/IP-Adapter/resolve/main/sdxl_models/ip-adapter-plus_sdxl_vit-h.safetensors)
4. Chạy file `run_nvidia_gpu.bat` (nếu thiếu VRAM, sửa file `.bat` thêm `--lowvram` sau `main.py`).
5. Trong tab **Cài đặt** của app:
   - **Nguồn tạo Ảnh:** `🎨 Miễn phí Chất lượng cao — ComfyUI`
   - **ComfyUI URL:** `http://127.0.0.1:8188`
   - Bấm **🔌 Kiểm tra ComfyUI** → **💾 Lưu cài đặt**.

---

## Mẹo chỉnh thông số đẹp nhất cho Anime 2D
- **Steps:** `24` (có thể giảm xuống `18` nếu chạy local muốn nhanh hơn).
- **CFG:** `6.5` (từ `6.0` đến `7.0` giữ màu cel-shading đẹp, không bị cháy nét).
- **Độ khóa mặt IP-Adapter:** `0.50` (khoảng `0.40–0.60` là đẹp nhất cho SDXL Anime, tránh đặt quá cao trên `0.70` dễ bị cháy sáng).
