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

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self._update_auto_tooltip()
        self.updateGeometry()
        self.update()

    def setToolTip(self, tip: str) -> None:  # noqa: N802
        self._custom_tooltip = tip
        super().setToolTip(tip)

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_auto_tooltip()

    def _update_auto_tooltip(self) -> None:
        if self._custom_tooltip is not None:
            return
        text = self.text()
        elided = self.fontMetrics().elidedText(
            text, self._elide_mode, max(0, self.contentsRect().width())
        )
        super().setToolTip(text if elided != text else "")

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        opt = QStyleOption()
        opt.initFrom(self)
        self.style().drawPrimitive(QStyle.PE_Widget, opt, painter, self)

        rect = self.contentsRect()
        text = self.text()
        elided = self.fontMetrics().elidedText(text, self._elide_mode, max(0, rect.width()))

        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(rect, int(self.alignment()) | Qt.TextSingleLine, elided)
        painter.end()
