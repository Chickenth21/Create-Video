# 01b — Nhật Ký Phản Biện Nội Bộ (`BA ⇄ Architect`)

## Lượt 1
- **BA** `Đề xuất`: Triển khai sửa dứt điểm toàn bộ 23 nhóm lỗi (`CR-01`..`CR-23`) trong một lượt để Giám đốc dùng app ổn định ngay, bao gồm cả sửa `closeEvent` ở `MainWindow` và các shared widgets `async_worker.py`, `elided_label.py`, `flow_layout.py`, `image_drop_box.py`, xóa `image_preview_dialog.py`.
- **Architect** `Phản biện`: Đồng ý gom toàn bộ vào 1 kế hoạch kỹ thuật đồng bộ, nhưng lưu ý 3 ràng buộc bắt buộc:
  1. `app/ui/main_window.py` và `app/ui/widgets/*` nằm trong **Vùng Cấm** (core/shared layout & base widgets). Tuyệt đối không thay đổi giao diện tổng thể hay chữ ký API công khai gây gãy các panel khác; chỉ vá tối thiểu `closeEvent`, badge `"comfyui_free"`, chặn ép reload làm mất JSON đang sửa ở `AutoEditPanel`, và lỗi kỹ thuật nội tại trong 4 shared widgets.
  2. Không cài thêm bất kỳ thư viện pip mới nào — `requests` và `aiohttp` đã có sẵn trong `.venv`, chỉ bổ sung tên vào `requirements.txt` cho khớp môi trường.
  3. Không đụng tới file `.env*`, không lưu mật khẩu/key mới ra ngoài chuẩn hiện tại gây mất key người dùng đang chạy (cảnh báo minh bạch về plaintext trong `config.json` hoặc ưu tiên đọc biến môi trường trước mà vẫn tương thích `config.json` cũ).

## Lượt 2
- **BA** `Chốt`: Thống nhất tách rõ danh sách file **Ngoài Vùng Cấm** và **Trong Vùng Cấm** trong `02-tech-spec.md`, và **DỪNG tại `WAIT_GATE_2`** để trình Giám đốc duyệt 1 lần trước khi `role-dev` thực thi.
- **Architect** `Xác nhận`: `[ĐÃ CHỐT]` Chuyển `status.md` sang `WAIT_GATE_2` và báo cáo gọn cho Giám đốc phê duyệt.
