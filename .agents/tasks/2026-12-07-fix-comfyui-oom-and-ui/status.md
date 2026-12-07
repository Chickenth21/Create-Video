# Trạng Thái Task: `2026-12-07-fix-comfyui-oom-and-ui`

- **Yêu cầu gốc:** `#do lỗi rồi, hay kiểm tra lại` (Lỗi ComfyUI CPU RAM OOM `DefaultCPUAllocator: not enough memory` khi chạy tạo 4 góc nhân vật trên laptop 16GB RAM / RTX 3050 4GB VRAM, hộp thoại lỗi đổ nguyên traceback dài kín màn hình, và tỷ lệ chia cột `CharacterSyncPanel` bị lệch ~75/25).
- **Trạng thái hiện tại:** `DONE`
- **Vòng kiểm định:** `3/3`
- **Cập nhật lúc:** `2026-12-07 14:40`
- **Lịch sử pha:**
  - `BA`: Hoàn tất `01-brd.md` & Lượt 1 đề xuất.
  - `DEBATE`: BA ↔ Architect phản biện 2 lượt và `[ĐÃ CHỐT]` (`01b-debate-log.md`).
  - `ARCHITECT`: Hoàn tất `02-tech-spec.md` (Auto-Run, 0 chạm Vùng Cấm).
  - `DEV`: Hoàn tất TDD (`RED → GREEN`), smoke test RTX 3050 OK, xuất `02b-dev-handoff.md`.
  - `REVIEW` *(Vòng 1/3)*: `FAIL` (1 Major `CR-01` + 3 Minor `CR-02..CR-04`).
  - `REVIEW` *(Vòng 2/3)*: `FAIL` (`CR-01`, `CR-03` chưa ghi xuống disk).
  - `DEV` *(Vòng 2)*: Ghi trực tiếp `CR-01` & `CR-03` vào `app/ui/panels/character_sync_panel.py`.
  - `REVIEW` *(Vòng 3/3)*: `PASS` (0 Blocker, 0 Major, 0 Minor — `03-review-report.md`).
  - `TEST`: `PASS` — `38/38` unit tests OK, UI 10/10 panels `overlaps=0, crushed=0`, splitter `50/50` (`04-test-report.md`).
  - `DONE`: Sẵn sàng bàn giao Giám đốc.
