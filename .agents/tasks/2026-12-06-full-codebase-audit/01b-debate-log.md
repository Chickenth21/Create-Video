# 01b — Nhật Ký Phản Biện Nội Bộ (`BA ⇄ Architect`)

## Lượt 1
- **BA** `Đề xuất`: Chia rà soát thành 4 nhóm theo kiến trúc (Core/Providers, Services/FFmpeg, UI Panels chính, UI phụ/Widgets/QSS) và đối chiếu chéo với `data/app.log` để bắt đúng các lỗi từng xảy ra khi Giám đốc chạy thực tế.
- **Architect** `Phản biện`: Đồng ý chia 4 nhóm độc lập, bổ sung yêu cầu kiểm tra kỹ 4 điểm nghẽn đặc thù của app PySide6 + FFmpeg trên Windows: (1) vòng đời `QThread` khi `closeEvent`, (2) thao tác I/O & `QPixmap` trên GUI thread, (3) pipe deadlock & thoát đường dẫn Windows có khoảng trắng/dấu nháy, (4) ghi đè dữ liệu JSON khi chạy bất đồng bộ.

## Lượt 2
- **BA** `Chốt`: Thống nhất gắn mức độ `Blocker / Major / Minor` kèm phân loại `P0 / P1 / P2` để Giám đốc chọn lô sửa ưu tiên mà không làm xáo trộn hệ thống đang chạy.
- **Architect** `Xác nhận`: `[ĐÃ CHỐT]` Chuyển giao cho 4 luồng kiểm toán đọc-only thực thi và tổng hợp về `03-review-report.md`.
