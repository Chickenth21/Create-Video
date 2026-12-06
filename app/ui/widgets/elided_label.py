"""Single-line QLabel that cleanly elides overflowing text with an ellipsis."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPaintEvent, QPainter
from PySide6.QtWidgets import QLabel, QStyle, QStyleOption, QWidget


class ElidedLabel(QLabel):
    """QLabel that elides text with '...' when narrower than its full text."""

    def __init__(
        self,
        text: str = "",
        parent: Optional[QWidget] = None,
        elide_mode: Qt.TextElideMode = Qt.ElideRight,
    ) -> None:
        super().__init__(text, parent)
        self._elide_mode = elide_mode
        self._custom_tooltip: Optional[str] = None
        self._cached_key: Optional[tuple[str, int, str]] = None
        self._cached_elided: str = text

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self._cached_key = None
        self._update_auto_tooltip()
        self.updateGeometry()
        self.update()

    def setToolTip(self, tip: str) -> None:  # noqa: N802
        self._custom_tooltip = tip if tip else None
        if self._custom_tooltip is not None:
            super().setToolTip(tip)
        else:
            self._update_auto_tooltip()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(min(hint.width(), 420), hint.height())

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._cached_key = None
        self._update_auto_tooltip()

    def _elided_for_width(self, width: int) -> str:
        text = self.text()
        w = max(0, width)
        key = (text, w, self.font().key())
        if self._cached_key != key:
            self._cached_elided = self.fontMetrics().elidedText(text, self._elide_mode, w)
            self._cached_key = key
        return self._cached_elided

    def _update_auto_tooltip(self) -> None:
        if self._custom_tooltip is not None:
            return
        text = self.text()
        elided = self._elided_for_width(self.contentsRect().width())
        super().setToolTip(text if elided != text else "")

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        opt = QStyleOption()
        opt.initFrom(self)
        self.style().drawPrimitive(QStyle.PE_Widget, opt, painter, self)

        rect = self.contentsRect()
        elided = self._elided_for_width(rect.width())

        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(rect, int(self.alignment()) | Qt.TextSingleLine, elided)
        painter.end()
