# BRD: Khắc phục OOM CPU RAM khi tạo 4 góc ComfyUI, Làm gọn thông báo lỗi & Cân bằng bố cục CharacterSyncPanel

## 1. Bối Cảnh & Mục Tiêu Kinh Doanh
- **Bối cảnh thực tế:**
  1. Khi người dùng chạy **Tạo 4 góc (AI)** trên laptop cấu hình phổ thông (**16GB RAM hệ thống / GPU RTX 3050 4GB VRAM**) với ComfyUI local dùng model SDXL (`animagine-xl-3.1.safetensors`), quá trình chạy được góc 1–2 và thường bị sập ở góc **3/4** tại node `KSampler` với lỗi:
     `DefaultCPUAllocator: not enough memory: you tried to allocate 1892352 bytes.`
     Nguyên nhân nghiệp vụ/vận hành: ComfyUI khởi chạy qua `start_comfyui.bat` chỉ có `--lowvram` (đẩy trọng số từ VRAM về CPU RAM), kết hợp vòng lặp `generate_character_views()` nạp thêm IP-Adapter/CLIP-Vision từ góc thứ 2 trở đi và không giải phóng cache/bộ nhớ giữa các góc, khiến RAM + Pagefile bị chiếm dụng tích lũy đến ngưỡng sập.
  2. Khi ComfyUI trả về lỗi thực thi (`status['status_str'] == 'error'`), `ComfyUIImageProvider._execute_workflow()` ném nguyên chuỗi đại diện mảng JSON `status.get('messages')` (chứa traceback Python 40+ dòng) lên `CharacterSyncPanel._on_sheet_err()`, làm hộp thoại `QMessageBox.warning` phình kín màn hình và người dùng phổ thông không hiểu nguyên nhân hay cách xử lý.
  3. Trên màn hình `CharacterSyncPanel` ở độ phân giải laptop (`1280x720`, `1366x768`), `scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)` trong `_build_profiles_pane()` ép `QScrollArea` lấy `minimumSizeHint()` theo bề rộng con (`form_widget`), khiến cột trái (`1. Hồ sơ Nhân vật & Thiết kế 4 góc`) chiếm ~75% chiều rộng splitter và bóp cột phải (`2. Kịch bản nhiều cảnh đồng bộ nhân vật`) còn ~25%, lấn át cấu hình `splitter.setSizes([460, 440])`.
- **Mục tiêu:**
  1. Đảm bảo tính năng **Tạo 4 góc (AI)** với ComfyUI local (SDXL `animagine-xl-3.1.safetensors`) chạy ổn định đủ 4 góc trên máy **16GB RAM / 4GB VRAM** mà không bị tích tụ RAM dẫn tới `DefaultCPUAllocator` OOM.
  2. Chuyển đổi lỗi ComfyUI từ JSON traceback thô thành thông báo lỗi tiếng Việt ngắn gọn, phân loại rõ nguyên nhân + hướng dẫn khắc phục, không làm tràn `QMessageBox`.
  3. Khôi phục tỷ lệ hiển thị cân đối (~50/50) cho 2 cột trên `CharacterSyncPanel` ở màn hình `1280x720` và `1366x768`, giữ nguyên toàn bộ thao tác không bị cắt chữ hay mất nút.

## 2. Đánh Giá Độ Hợp Lý, Benchmark & Đề Xuất Nâng Cấp
- **Điểm phản biện đề bài gốc:**
  - `[Rủi ro 1: Chỉ chỉnh cờ trong start_comfyui.bat mà không giải phóng memory giữa 4 góc ở tầng app] → [Hệ quả: ComfyUI vẫn giữ tensor/model cache qua từng job (đặc biệt khi góc 2–4 nạp thêm IP-Adapter + CLIP-Vision bên cạnh SDXL FP16 UNet), vẫn có nguy cơ OOM trên máy 16GB RAM hoặc khi user tự chạy ComfyUI không qua .bat] → [Hướng điều chỉnh: Xử lý đồng bộ cả 2 tầng — tối ưu tham số khởi động trong start_comfyui.bat VÀ chủ động giải phóng/dọn cache giữa các lần gọi sinh ảnh liên tiếp trong ComfyUIImageProvider].`
  - `[Rủi ro 2: Đọc lướt thấy chỉ có ComfyUIImageProvider dump status['messages'], nhưng kiểm tra thực tế thấy ComfyUIVideoService (dòng 187) cũng có pattern tương tự và nhiều panel khác cũng dùng ScrollBarAlwaysOff] → [Hệ quả: Nếu sửa lan tràn sang tất cả panel khác dễ phình scope và đụng ngoài vùng lỗi; ngược lại nếu không dùng chung helper parse lỗi ComfyUI thì video service vẫn tiếp tục dump JSON traceback] → [Hướng điều chỉnh: Tách helper parse lỗi ComfyUI gọn nhẹ để dùng chung cho ComfyUIImageProvider (và cân nhắc ComfyUIVideoService nếu an toàn); UI layout chỉ sửa phạm vi CharacterSyncPanel đúng điểm nghẽn được báo cáo].`
  - `[Rủi ro 3: Bắt người dùng chờ tạo lại từ đầu khi góc 3/4 hoặc 4/4 lỗi] → [Hệ quả: Nếu góc 1–2 đã vẽ xong vào assets/characters/<id>/ nhưng lỗi ở góc 3, người dùng mất công sức chờ đợi] → [Hướng điều chỉnh: Đề xuất nâng cấp nhẹ hoặc ghi chú giữ nguyên ảnh đã tạo thành công ở disk; Architect thẩm định xem có nên giữ behavior fail-fast hay lưu partial an toàn trong MVP].`
- **Tham khảo giải pháp tiêu chuẩn:**
  - ComfyUI trên GPU 4GB VRAM + 16GB RAM với SDXL thường cần kết hợp cờ quản lý bộ nhớ CPU/VRAM (tránh giữ pinned cache quá mức / upcast không cần thiết) và API dọn cache (`/free` endpoint của ComfyUI) giữa các batch job nặng.
  - Chuẩn UX desktop (PySide6): Popup cảnh báo chỉ hiển thị tóm tắt hành động được (3–8 dòng), toàn bộ stacktrace/JSON gốc đưa vào log file (`app.log`) để debug.
  - Chuẩn Qt `QScrollArea` trong `QSplitter`: Khi bật `setWidgetResizable(True)`, tắt thanh cuộn ngang (`ScrollBarAlwaysOff`) sẽ đẩy `minimumSizeHint` của `form_widget` lên `QSplitter` trừ khi `form_widget` có `sizePolicy` / `minimumWidth` phù hợp hoặc cho phép thanh cuộn ngang `ScrollBarAsNeeded` / giới hạn chiều rộng tối thiểu các widget con.
- **Nâng cấp đề xuất vào MVP:**
  1. **Parser lỗi ComfyUI thông minh & thân thiện:** Bóc tách `node_type`, `node_id`, `exception_message` từ `status['messages']`, nhận diện các nhóm lỗi phổ biến (`DefaultCPUAllocator` / `not enough memory` → hướng dẫn giảm app nền, tăng Virtual Memory/Pagefile Windows, khởi động lại ComfyUI; `CUDA out of memory` → hướng dẫn giảm size/steps; thiếu checkpoint/node → chỉ rõ tên model/node thiếu), ghi full JSON/traceback ra `logger.warning/error`.
  2. **Lưu/bảo vệ hiển thị `QMessageBox`:** Giới hạn độ dài text hiển thị trên popup lỗi của `CharacterSyncPanel._on_sheet_err` (và không hiện traceback 40+ dòng).
  3. **Dọn bộ nhớ chủ động giữa các góc (`generate_character_views` / batch):** Giải phóng cache ComfyUI giữa các góc trên máy Low-VRAM và cập nhật lại tooltip lỗi thời của nút `✨ Tạo 4 góc (AI)` (hiện đang ghi cứng `"Dùng Gemini Image..."` dù có thể đang dùng ComfyUI).
- **Chủ động cắt bỏ để tránh phình scope:**
  - Không thay đổi các shared core widgets (`ElidedLabel`, `FlowLayout`, `VideoOptionsBar`, `ImageDropBox`) và không sửa layout các tab khác (`SettingsPanel`, `StartEndPanel`, `StoryboardPanel`, `MusicRemixPanel`) trừ khi Architect phát hiện lỗi bắt buộc ở widget dùng chung.
  - Không tự động chỉnh sửa file cấu hình hệ thống Windows (Pagefile/Registry) bằng code; chỉ hướng dẫn người dùng trong thông báo lỗi nếu gặp CPU OOM.
  - Không cài thêm thư viện/package mới (`requirements.txt` giữ nguyên).

## 3. Phạm Vi (Scope)
- **In Scope:**
  1. `start_comfyui.bat`: Tối ưu cờ khởi chạy ComfyUI Portable (`--windows-standalone-build --lowvram --fp8_e4m3fn-unet --disable-pinned-memory --cache-none --listen 127.0.0.1 --port %COMFY_PORT%`) cho cấu hình RTX 3050 4GB VRAM + 16GB RAM nhằm giảm áp lực CPU RAM / pinned memory / cache khi chạy SDXL.
  2. `app/providers/comfyui_image_provider.py`:
     - Bổ sung cơ chế giải phóng bộ nhớ/cache ComfyUI giữa các bước trong `generate_character_views()` và `generate_location_views()`.
     - Kiểm tra cấu hình workflow / giải phóng áp lực RAM khi chạy nối tiếp trên máy Low-VRAM (`< 6GB VRAM`) + OOM retry 1 lần và fallback `txt2img` an toàn.
     - Thay thế việc ném raw `status.get('messages')` trong `_execute_workflow()` bằng `format_comfyui_error()` ngắn gọn, tiếng Việt, có gợi ý xử lý; log raw traceback vào `logger`.
  3. `app/ui/panels/character_sync_panel.py`:
     - Khắc phục nguyên nhân cột trái chiếm ~75% `QSplitter` ở `1280x720` / `1366x768`, đảm bảo 2 cột chia cân đối (~50/50) với `minimumSizeHint().width() <= 360px` cho hai cột và không dùng progress text làm phình nút `gen_sheet_btn`.
     - Đảm bảo `_on_sheet_err()` hiển thị `QMessageBox.warning` gọn gàng qua `_truncate_dialog_error()` (`<= 10` dòng / `<= 600` ký tự), không bao giờ phình kín màn hình.
  4. `app/services/comfyui_capability.py` & `app/services/comfyui_video_service.py`: Đưa `is_comfyui_oom_error()` và `format_comfyui_error()` vào `comfyui_capability.py` để dùng chung cho cả `ComfyUIImageProvider` và `ComfyUIVideoService` (dòng ~187).
  5. Cập nhật/bổ sung unit test trong `tests/test_comfyui_oom_and_ui.py` kiểm chứng parser lỗi, cơ chế giải phóng bộ nhớ / OOM retry (mock HTTP), và tỷ lệ splitter của `CharacterSyncPanel` ở `1280x720` & `1366x768`.
- **Out of Scope (Không làm trong đợt này):**
  - Không đổi thuật toán AI model, không tải thêm checkpoint/LoRA/custom node mới.
  - Không sửa core shared widgets dùng chung nhiều màn hình hoặc thay đổi schema `data/characters.json` / `data/config.json`.
  - Không chỉnh sửa giao diện của các panel khác không liên quan.

## 4. Luồng Người Dùng & Quy Tắc Nghiệp Vụ (Business Rules)
- **BR-01 (Quản lý bộ nhớ khi sinh tuần tự trên Low-VRAM):** Khi chạy `Tạo 4 góc (AI)` qua ComfyUI trên máy Low-VRAM (hoặc sau mỗi lượt sinh ảnh trong batch 4 góc), hệ thống phải chủ động phát tín hiệu dọn cache/memory tới ComfyUI trước/giữa các góc tiếp theo; việc dọn cache là best-effort (không được làm crash luồng nếu server ComfyUI bản cũ/remote không hỗ trợ endpoint dọn cache).
- **BR-02 (Định dạng lỗi thân thiện cho người dùng):** Mọi lỗi từ ComfyUI `status['messages']` phải được chuẩn hóa theo cấu trúc tối đa 3 phần ngắn gọn: `[Lỗi tại node <NodeName>]` + `[Mô tả nguyên nhân dễ hiểu]` + `[Gợi ý khắc phục cụ thể]`. Raw JSON/traceback chỉ được ghi vào log hệ thống (`logger`), tuyệt đối không hiển thị thô lên UI.
- **BR-03 (Phân loại lỗi OOM rõ ràng):** Nếu chuỗi lỗi ComfyUI chứa dấu hiệu hết RAM/Pagefile (`DefaultCPUAllocator`, `not enough memory`, `can't allocate memory`) hoặc hết VRAM (`CUDA out of memory`, `OutOfMemoryError`), thông báo phải phân biệt rõ là thiếu RAM hệ thống hay thiếu VRAM GPU và đưa hướng dẫn hành động đúng (ví dụ: đóng bớt trình duyệt/app nặng, kiểm tra Pagefile Windows, khởi động lại `start_comfyui.bat`).
- **BR-04 (Bảo vệ bố cục `CharacterSyncPanel`):** Trên cửa sổ kích thước laptop (`1280x720`, `1366x768`), cả hai cột `1. Hồ sơ Nhân vật & Thiết kế 4 góc` và `2. Kịch bản nhiều cảnh đồng bộ nhân vật` phải cân đối (~45%–55% mỗi bên ở trạng thái mặc định) và người dùng vẫn kéo được thanh splitter qua lại bình thường.

## 5. Rủi Ro & Edge Cases Nghiệp Vụ
- **Rủi ro:**
  1. *Hiệu năng vs Bộ nhớ:* Nếu giải phóng hoàn toàn model (`unload_models=True`) giữa mỗi góc trên 16GB RAM, tốc độ nạp lại model từ SSD cho 4 góc sẽ chậm hơn một chút; cần Architect cân nhắc mức dọn cache tối ưu (`free_memory=True` vs `unload_models` hoặc cờ `--disable-smart-memory` / `--cache-none` / giảm size/steps khi Low-VRAM) để vừa không OOM vừa không quá chậm.
  2. *Cờ dòng lệnh ComfyUI không tương thích phiên bản Portable:* Một số cờ CLI ComfyUI thay đổi theo version; nếu dùng cờ không tồn tại sẽ làm `start_comfyui.bat` thoát ngay với `ExitCode != 0`. Architect cần chọn các cờ chuẩn chính thống của ComfyUI (hoặc kiểm tra trực tiếp nếu bản portable có sẵn trong `tools/comfyui/`).
  3. *Thanh cuộn ngang hoặc cắt chữ trên cột trái:* Nếu sửa `ScrollBarAlwaysOff` bằng `ScrollBarAsNeeded` nhưng không chỉnh `minimumWidth`/layout của các hàng nút dài (`anchor_row`, `var_btns`, `clone_row`), cột trái vẫn có thể xuất hiện thanh cuộn ngang khó chịu hoặc bị xô lệch khi thu hẹp.
- **Edge Cases:**
  1. `status.get('messages')` có cấu trúc bất thường (`None`, `[]`, string thô, dict thiếu `exception_message`, hoặc `traceback` là list trống/rất dài).
  2. ComfyUI bị crash hẳn tiến trình Python giữa góc 3/4 (mất kết nối `ConnectionError` thay vì trả JSON error) → thông báo lỗi vẫn phải rõ ràng, gợi ý người dùng xem cửa sổ `start_comfyui.bat` và bật lại.
  3. Người dùng bấm nút `⏹ Dừng` khi đang chuyển giữa góc 2 và góc 3 → phải dừng sạch, không gọi nhầm bước dọn memory gây treo.
  4. Màn hình có DPI scaling Windows (125% / 150%) trên `1366x768` hoặc `1280x720` (vùng khả dụng của `CharacterSyncPanel` chỉ còn ~`950x600` sau khi trừ sidebar) → tỷ lệ splitter vẫn không được bị lệch về ~75/25.

## 6. Bảng Tiêu Chí Nghiệm Thu (Acceptance Criteria)

| Mã AC | Tiêu chí (Given / When / Then) | Điều kiện kiểm chứng cụ thể |
| :--- | :--- | :--- |
| **AC-01** | **Given** người dùng khởi chạy ComfyUI local bằng `start_comfyui.bat` trên máy 16GB RAM / GPU 4GB VRAM.<br>**When** kiểm tra tham số dòng lệnh khởi động ComfyUI.<br>**Then** script sử dụng đúng bộ cờ `--windows-standalone-build --lowvram --fp8_e4m3fn-unet --disable-pinned-memory --cache-none --listen 127.0.0.1 --port %COMFY_PORT%` tương thích `ComfyUI 0.47.0` và kiểm tra cú pháp batch hợp lệ. | Đọc nội dung `start_comfyui.bat` và xác nhận cờ khớp `comfy/cli_args.py` của `ComfyUI 0.47.0`; kiểm tra live ComfyUI chạy không exit lỗi. |
| **AC-02** | **Given** `ComfyUIImageProvider.generate_character_views()` chạy sinh tuần tự 4 góc trên server ComfyUI.<br>**When** chuyển sang góc kế tiếp (`idx > 0`) hoặc gặp OOM trong `generate_image()`.<br>**Then** giữa các góc (`idx > 0`) gọi best-effort `POST /free` (`unload_models=False, free_memory=True`); khi gặp OOM trong `generate_image()` gọi `POST /free` với `unload_models=True` + retry tối đa 1 lần (tôn trọng `cancel_event.wait(0.5)`), và nếu vẫn OOM với IP-Adapter/LoRA/FaceDetailer thì tự fallback về `txt2img` kèm `on_progress`; giữ nguyên ảnh góc trước đã lưu trên disk. | Unit test mock HTTP chứng minh chuỗi 4 góc gọi `/free` giữa các ảnh, OOM retry tối đa 1 lần + fallback `txt2img`, endpoint `/free` 404 vẫn chạy bình thường, và `cancel_event` dừng ngay. |
| **AC-03** | **Given** ComfyUI trả về `/history/{prompt_id}` có `status_str == "error"` kèm `messages` chứa mảng JSON traceback Python dài 40+ dòng (như lỗi `DefaultCPUAllocator` tại `KSampler`).<br>**When** `ComfyUIImageProvider._execute_workflow()` hoặc `ComfyUIVideoService` gọi `format_comfyui_error()` từ `app/services/comfyui_capability.py`.<br>**Then** exception ném ra KHÔNG chứa mảng JSON thô hay traceback 40+ dòng; thông điệp lỗi tiếng Việt ngắn gọn (≤ 8 dòng), nêu tên node lỗi (`KSampler`), phân loại nguyên nhân và hướng dẫn cách khắc phục; chi tiết thô được ghi vào `logger`. | Unit test với payload `DefaultCPUAllocator` + traceback 45 dòng, payload CUDA OOM, payload thiếu model/node, và payload `messages` rỗng/lỗi định dạng cho `format_comfyui_error()` và cả Image/Video flow. |
| **AC-04** | **Given** `CharacterSyncPanel._on_sheet_err(err)` nhận chuỗi lỗi dài (từ worker hoặc exception bất kỳ > 600 ký tự / > 10 dòng).<br>**When** `_truncate_dialog_error()` xử lý và hiển thị `QMessageBox.warning`.<br>**Then** nội dung truyền vào `QMessageBox` được cắt ngưỡng an toàn (`<= 10` dòng và `<= 600` ký tự) để popup không bao giờ phình kín màn hình `1280x720` / `1366x768`, đồng thời log toàn bộ lỗi vào `logger.error`. | Unit test gọi `_on_sheet_err` với chuỗi lỗi 50 dòng / 4000 ký tự (mock `QMessageBox.warning`) và kiểm tra text truyền vào `QMessageBox.warning` `<= 10` dòng và `<= 600` ký tự. |
| **AC-05** | **Given** `CharacterSyncPanel` được khởi tạo và hiển thị trong cửa sổ kích thước `1280x720` và `1366x768`.<br>**When** giao diện hoàn tất layout ban đầu (`show()` + `processEvents()`).<br>**Then** `minimumSizeHint().width()` của cả 2 cột `<= 360px`, `profiles_pane` và `scenes_pane` chia cân đối trong khoảng **45%–55%** tổng chiều rộng splitter (`overlaps=0, crushed=0`), và text nút `gen_sheet_btn` giữ ngắn gọn cố định khi `progress_changed` phát tín hiệu. | Automated Qt offscreen test dựng `MainWindow` / `CharacterSyncPanel` ở `1280x720` và `1366x768`, đo `splitter.sizes()`, `minimumSizeHint().width()`, kiểm tra không lộ thanh cuộn ngang thừa và mô phỏng `progress_changed`. |
| **AC-06** | **Given** toàn bộ bộ kiểm thử hiện có trong `tests/` và test mới bổ sung.<br>**When** chạy test suite sau lần chỉnh sửa cuối cùng.<br>**Then** tất cả test pass (exit code 0), không gây hồi quy cho các tính năng tạo/lưu hồ sơ, chọn ảnh tham chiếu, Face Anchor, biến thể, hủy worker hoặc fallback txt2img của `ComfyUIImageProvider`. | Chạy `.venv\Scripts\python.exe -m unittest discover -s tests` (hoặc các file test trong `tests/`) và xác nhận exit code `0`, 0 failures/errors. |

## 7. Giả Định Tự Chốt (Assumptions) & Ghi Chú Cho Architect
- **Giả định tự chốt:**
  1. Stack dự án: Python (`.venv`), PySide6 (`>=6.8.0`), `requests`, `Pillow`, test runner chuẩn là `unittest` với `QT_QPA_PLATFORM=offscreen` (xác nhận từ `requirements.txt` và `tests/test_audit_fixes.py`).
  2. Không tạo `.agents/project-context.md`, áp dụng Vùng Cấm mặc định: không sửa `.env*`, không sửa schema `models.py` / `data/*.json`, không sửa shared UI widgets dùng chung trừ khi thật sự là nguyên nhân gốc duy nhất và không phá vỡ màn hình khác.
  3. Lỗi `DefaultCPUAllocator` ở `KSampler` tại ảnh 3/4 đến từ ComfyUI `0.47.0` trên PyTorch `2.14.1` bật mặc định DynamicVRAM (làm `--lowvram` vô hiệu) và cho phép `MAX_PINNED_MEMORY = ram * 0.40` (~6.4 GB RAM khóa) cùng UNet SDXL FP16 (~5.1 GB) + IP-Adapter/CLIP-Vision tích lũy qua các góc.
- **Trạng thái chốt:** `[ĐÃ CHỐT]` giữa BA và Architect qua `01b-debate-log.md` (Lượt 1–2).
