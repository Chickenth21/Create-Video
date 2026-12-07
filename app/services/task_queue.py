"""Thread-safe batch task queue manager with Qt signals."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Signal

from app.config import AppConfig
from app.models import TaskStatus, VideoMode, VideoTask, load_history, now_iso, save_history
from app.services.comfyui_video_service import ComfyUIVideoService
from app.services.fal_video_service import FalVideoService
from app.services.gemini_video_service import GeminiVideoService, TaskCancelledError

logger = logging.getLogger(__name__)


class TaskQueueManager(QObject):
    """Manages queued video generation tasks and concurrent execution."""

    tasks_changed = Signal()
    task_updated = Signal(str)
    log_message = Signal(str)
    running_changed = Signal(bool)
    shot_video_completed = Signal(str, str, str)  # project_id, shot_id, saved_path

    def __init__(self, config: AppConfig, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.config = config
        self._lock = threading.Lock()
        self.tasks: list[VideoTask] = load_history()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._executor_workers: int = 0
        self._active_futures: dict[str, Future] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    def update_config(self, config: AppConfig) -> None:
        """Update active configuration reference thread-safely."""
        with self._lock:
            self.config = config

    def list_tasks_snapshot(self) -> list[VideoTask]:
        """Return a thread-safe shallow snapshot of queued/history tasks."""
        with self._lock:
            return list(self.tasks)

    def _ensure_executor(self) -> ThreadPoolExecutor:
        desired = max(1, min(5, int(self.config.max_concurrent)))
        if self._executor is None or (
            self._executor_workers != desired and not self._active_futures
        ):
            if self._executor is not None:
                self._executor.shutdown(wait=False)
            self._executor = ThreadPoolExecutor(
                max_workers=desired, thread_name_prefix="gemini_video"
            )
            self._executor_workers = desired
        return self._executor

    def is_running(self) -> bool:
        """Return True if any tasks are currently executing."""
        with self._lock:
            return bool(self._active_futures)

    def get_task(self, task_id: str) -> Optional[VideoTask]:
        """Return task by ID."""
        with self._lock:
            for task in self.tasks:
                if task.id == task_id:
                    return task
        return None

    def add_tasks(self, new_tasks: list[VideoTask], auto_start: bool = False) -> None:
        """Append new tasks to the queue and optionally start pending ones."""
        if not new_tasks:
            return
        with self._lock:
            self.tasks.extend(new_tasks)
            save_history(self.tasks)
        self._emit_log(f"Đã thêm {len(new_tasks)} tác vụ vào hàng đợi.")
        self.tasks_changed.emit()
        if auto_start:
            self.start_pending()

    def start_pending(self) -> int:
        """Submit all PENDING tasks to the thread pool."""
        started_ids: list[str] = []
        with self._lock:
            executor = self._ensure_executor()
            for task in self.tasks:
                if task.status == TaskStatus.PENDING and task.id not in self._active_futures:
                    cancel_event = threading.Event()
                    self._cancel_events[task.id] = cancel_event
                    task.status = TaskStatus.RUNNING
                    task.error_message = ""
                    task.progress_message = "Đang xếp hàng chạy..."
                    future = executor.submit(self._run_task, task.id, cancel_event)
                    self._active_futures[task.id] = future
                    started_ids.append(task.id)
            save_history(self.tasks)

        if started_ids:
            self._emit_log(f"Bắt đầu chạy {len(started_ids)} tác vụ.")
            self.tasks_changed.emit()
            self.running_changed.emit(True)
        return len(started_ids)

    def _prepare_task_for_retry(self, task: VideoTask) -> None:
        """Reset task status while preserving an explicitly chosen non-default engine."""
        task.status = TaskStatus.PENDING
        task.error_message = ""
        task.progress_message = "Chờ chạy lại..."
        if task.mode == VideoMode.VIDEO_EDIT:
            task.engine = "interactions"
            if self.config.engine == "interactions":
                task.model = self.config.model
        elif not (task.engine or "").strip():
            task.engine = self.config.engine
            task.model = self.config.model

    def retry_failed(self) -> int:
        """Reset all FAILED/CANCELLED tasks to PENDING using current config and start them."""
        count = 0
        with self._lock:
            for task in self.tasks:
                if task.status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                    self._prepare_task_for_retry(task)
                    count += 1
            if count:
                save_history(self.tasks)
        if count:
            self._emit_log(f"Đưa {count} tác vụ lỗi/đã hủy vào chạy lại.")
            self.tasks_changed.emit()
            self.start_pending()
        return count

    def retry_tasks(self, task_ids: list[str]) -> int:
        """Reset specific tasks to PENDING using current config and start them."""
        id_set = set(task_ids)
        count = 0
        with self._lock:
            for task in self.tasks:
                if (
                    task.id in id_set
                    and task.id not in self._active_futures
                    and task.status in (TaskStatus.FAILED, TaskStatus.CANCELLED)
                ):
                    self._prepare_task_for_retry(task)
                    count += 1
            if count:
                save_history(self.tasks)
        if count:
            self._emit_log(f"Chạy lại {count} tác vụ đã chọn.")
            self.tasks_changed.emit()
            self.start_pending()
        return count

    def cancel_all(self) -> None:
        """Signal all running tasks to cancel and mark pending ones cancelled."""
        with self._lock:
            for event in self._cancel_events.values():
                event.set()
            for task in self.tasks:
                if task.status == TaskStatus.PENDING:
                    task.status = TaskStatus.CANCELLED
                    task.progress_message = "Đã hủy"
            save_history(self.tasks)
        self._emit_log("Đã gửi yêu cầu dừng tất cả tác vụ.")
        self.tasks_changed.emit()

    def delete_tasks(self, task_ids: list[str]) -> int:
        """Remove non-running tasks matching task_ids from queue and history."""
        id_set = set(task_ids)
        removed = 0
        with self._lock:
            kept: list[VideoTask] = []
            for task in self.tasks:
                if task.id in id_set and task.id not in self._active_futures:
                    removed += 1
                else:
                    kept.append(task)
            self.tasks = kept
            save_history(self.tasks)
        if removed:
            self._emit_log(f"Đã xóa {removed} tác vụ khỏi danh sách.")
            self.tasks_changed.emit()
        return removed

    def _run_task(self, task_id: str, cancel_event: threading.Event) -> None:
        start_ts = time.monotonic()
        with self._lock:
            task = next((t for t in self.tasks if t.id == task_id), None)
            cfg_snapshot = self.config
        if task is None:
            return

        eng = (task.engine or getattr(cfg_snapshot, "engine", "interactions") or "interactions").strip().lower()
        if eng == "comfyui_wan":
            service = ComfyUIVideoService(cfg_snapshot)
        elif eng in ("fal_kling", "fal_wan", "fal"):
            service = FalVideoService(cfg_snapshot)
        else:
            service = GeminiVideoService(cfg_snapshot)
        output_dir = Path(cfg_snapshot.output_dir)

        def on_progress(msg: str, status_override: Optional[TaskStatus] = None) -> None:
            with self._lock:
                if status_override is not None:
                    task.status = status_override
                elif "tải video" in msg.lower():
                    task.status = TaskStatus.DOWNLOADING
                task.progress_message = msg
            self.task_updated.emit(task_id)

        try:
            self._emit_log(f"[{task_id}] Bắt đầu ({task.mode.label_vi}): {task.prompt[:60]}...")
            saved_path, interaction_id = service.generate_video(
                task=task,
                output_dir=output_dir,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
            elapsed = round(time.monotonic() - start_ts, 1)
            with self._lock:
                task.status = TaskStatus.COMPLETED
                task.output_path = saved_path
                if interaction_id:
                    task.interaction_id = interaction_id
                task.elapsed_seconds = elapsed
                task.completed_at = now_iso()
                task.progress_message = f"Xong ({elapsed}s)"
                task.error_message = ""
                proj_id = task.project_id
                shot_id = task.shot_id
                save_history(self.tasks)
            self._emit_log(f"[{task_id}] Hoàn thành sau {elapsed}s -> {saved_path}")
            if proj_id and shot_id:
                self.shot_video_completed.emit(proj_id, shot_id, saved_path)

        except TaskCancelledError as exc:
            elapsed = round(time.monotonic() - start_ts, 1)
            with self._lock:
                task.status = TaskStatus.CANCELLED
                task.elapsed_seconds = elapsed
                task.progress_message = "Đã hủy"
                task.error_message = str(exc)
                save_history(self.tasks)
            self._emit_log(f"[{task_id}] Đã hủy.")

        except Exception as exc:
            logger.exception("Task %s failed", task_id)
            elapsed = round(time.monotonic() - start_ts, 1)
            with self._lock:
                task.status = TaskStatus.FAILED
                task.elapsed_seconds = elapsed
                task.progress_message = "Lỗi"
                task.error_message = str(exc)
                save_history(self.tasks)
            self._emit_log(f"[{task_id}] LỖI: {exc}")

        finally:
            with self._lock:
                self._active_futures.pop(task_id, None)
                self._cancel_events.pop(task_id, None)
                still_running = bool(self._active_futures)
                self.task_updated.emit(task_id)
                self.running_changed.emit(still_running)

    def _emit_log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_message.emit(f"[{stamp}] {msg}")

    def shutdown(self) -> None:
        """Cancel active tasks and shut down executor cleanly."""
        with self._lock:
            for event in self._cancel_events.values():
                event.set()
            for task in self.tasks:
                if task.status in (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.DOWNLOADING):
                    task.status = TaskStatus.CANCELLED
                    task.progress_message = "Đã dừng khi thoát"
            self._active_futures.clear()
            self._cancel_events.clear()
            save_history(self.tasks)
            executor = self._executor
            self._executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        self.running_changed.emit(False)

