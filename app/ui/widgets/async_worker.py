"""Generic background QThread worker for short non-queue tasks."""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QThread, Signal


class AsyncCallThread(QThread):
    """Runs a callable off the UI thread and emits success or error."""

    finished_ok = Signal(object)
    finished_err = Signal(str)

    def __init__(self, fn: Callable[..., Any], *args: Any, parent=None, **kwargs: Any) -> None:
        super().__init__(parent)
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self) -> None:
        try:
            result = self._fn(*self._args, **self._kwargs)
            self.finished_ok.emit(result)
        except Exception as exc:
            self.finished_err.emit(str(exc))

