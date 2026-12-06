# Code Review Report — Vòng 1/3

- **Kết luận:** `PASS`
- **Kiểm tra Vùng Cấm & Package:** `Đạt` (không sửa `.env*` hay `data/`, không cài mới package ngoài `requests`/`aiohttp` vốn có trong `.venv`; các file Vùng Cấm `app/ui/main_window.py` và `app/ui/widgets/*` khớp đúng phạm vi Giám đốc đã duyệt tại `WAIT_GATE_2`).
- **Kiểm tra cú pháp & smoke GUI:** `py_compile` đạt; `MainWindow` offscreen PySide6 init & `closeEvent` smoke test (`MAIN_WINDOW_SMOKE_OK`).

## Danh Sách Lỗi Phát Hiện
- **Blocker:** `0`
- **Major:** `0`

| Mã | Mức độ | Vị trí (`file:dòng`) | Mô tả vấn đề | Đề xuất sửa |
| :--- | :--- | :--- | :--- | :--- |
| CR-M01 | Minor | `app/services/ffmpeg_service.py:47-50, 128-148` | `probe_stream_info` chưa so sánh `sample_aspect_ratio` trước `-c copy` (nhánh re-encode đã có `setsar=1`). | Có thể bổ sung `sample_aspect_ratio` vào tuple chữ ký stream ở bản cập nhật sau. |
| CR-M02 | Minor | `app/services/capcut_export_service.py:468-469` | `generate_srt_subtitles(timeline, srt_file, clips=clips)` chưa truyền `schedule` nối tiếp của CapCut. | Truyền thêm `schedule` nếu muốn SRT khớp sát nhịp cut CapCut khi có transition. |
| CR-M03 | Minor | `app/ui/panels/results_panel.py:270-278` | `_on_task_updated` gọi lại `_populate_row` thay vì cập nhật tại chỗ ô trạng thái/tiến độ. | Tối ưu tại chỗ nếu hàng đợi rất lớn. |
| CR-M04 | Minor | `app/core/project_store.py:130-141` | `list_projects()` vẫn gọi `load_project()` đầy đủ cho mỗi thư mục dự án. | Chấp nhận được với số tập vừa phải. |
| CR-M05 | Minor | `app/services/task_queue.py:259-264` | `emit()` đặt trong `with self._lock:` (an toàn `QueuedConnection`, lưu ý nếu dùng `DirectConnection`). | Tách `emit()` ra ngoài lock nếu cần test `DirectConnection`. |

## Tóm Tắt Bàn Giao
- Toàn bộ 23 nhóm lỗi theo [02-tech-spec.md](file:///d:/Render%20Video/.agents/tasks/2026-12-06-fix-all-audit-bugs/02-tech-spec.md) và [02b-dev-handoff.md](file:///d:/Render%20Video/.agents/tasks/2026-12-06-fix-all-audit-bugs/02b-dev-handoff.md) đã đạt yêu cầu kiểm duyệt vòng `1/3` (`0` Blocker, `0` Major).
- Đủ điều kiện bàn giao **Tester (`role-tester`)** thực thi kiểm thử tự động trong `tests/`.
