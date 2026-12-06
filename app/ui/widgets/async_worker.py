"""Generic background QThread worker for short non-queue tasks."""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from PySide6.QtCore import QThread, Signal


class AsyncCallThread(QThread):
    """Runs a callable off the UI thread and emits success or error."""

    finished_ok = Signal(object)
    finished_err = Signal(str)

    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        parent=None,
        cancel_event: Optional[threading.Event] = None,
        auto_delete: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(parent)
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self.cancel_event = cancel_event or threading.Event()
        if auto_delete:
            self.finished.connect(self.deleteLater)

    def request_cancel(self) -> None:
        """Signal cooperative cancellation to listeners."""
        self.cancel_event.set()

    def run(self) -> None:
        try:
            result = self._fn(*self._args, **self._kwargs)
            if not self.cancel_event.is_set():
                self.finished_ok.emit(result)
        except Exception as exc:
            if not self.cancel_event.is_set():
                msg = str(exc).strip() or exc.__class__.__name__
                self.finished_err.emit(msg)

