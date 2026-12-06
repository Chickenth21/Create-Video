"""Entry point for Gemini Video Studio — Personal Local."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import sys

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPalette, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication

from app.config import DATA_DIR, PROJECT_ROOT, load_config
from app.ui.main_window import MainWindow


def build_dark_palette() -> QPalette:
    """Create Obsidian Cinema Studio dark QPalette for Fusion style."""
    palette = QPalette()
    bg_window = QColor("#0B0E14")
    bg_surface = QColor("#151B28")
    bg_well = QColor("#0E131D")
    bg_alt = QColor("#131A28")
    bg_btn = QColor("#1B2336")
    text_primary = QColor("#F1F5F9")
    text_muted = QColor("#64748B")
    accent = QColor("#6366F1")
    link = QColor("#818CF8")

    palette.setColor(QPalette.Window, bg_window)
    palette.setColor(QPalette.WindowText, text_primary)
    palette.setColor(QPalette.Base, bg_well)
    palette.setColor(QPalette.AlternateBase, bg_alt)
    palette.setColor(QPalette.ToolTipBase, QColor("#1E293B"))
    palette.setColor(QPalette.ToolTipText, text_primary)
    palette.setColor(QPalette.Text, text_primary)
    palette.setColor(QPalette.PlaceholderText, text_muted)
    palette.setColor(QPalette.Button, bg_btn)
    palette.setColor(QPalette.ButtonText, text_primary)
    palette.setColor(QPalette.BrightText, QColor("#FFFFFF"))
    palette.setColor(QPalette.Link, link)
    palette.setColor(QPalette.Highlight, accent)
    palette.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))

    # Disabled group
    palette.setColor(QPalette.Disabled, QPalette.WindowText, text_muted)
    palette.setColor(QPalette.Disabled, QPalette.Text, text_muted)
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, text_muted)
    palette.setColor(QPalette.Disabled, QPalette.Base, bg_surface)
    palette.setColor(QPalette.Disabled, QPalette.Button, bg_surface)
    return palette


def build_app_icon() -> QIcon:
    """Render a crisp gradient cinema play icon for the desktop window."""
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)

    grad = QLinearGradient(0, 0, 64, 64)
    grad.setColorAt(0.0, QColor("#4F46E5"))
    grad.setColorAt(1.0, QColor("#7C3AED"))

    painter.setPen(Qt.NoPen)
    painter.setBrush(grad)
    painter.drawRoundedRect(4, 4, 56, 56, 16, 16)

    painter.setBrush(QColor("#FFFFFF"))
    triangle = QPolygonF([
        QPointF(25, 20),
        QPointF(46, 32),
        QPointF(25, 44),
    ])
    painter.drawPolygon(triangle)
    painter.end()

    return QIcon(pixmap)


def configure_logging() -> None:
    """Configure UTF-8 logging to data/app.log and stdout."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_file = DATA_DIR / "app.log"
    handlers = [
        RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ]
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


def load_stylesheet() -> str:
    """Load the dark QSS stylesheet and resolve icon asset paths."""
    qss_path = PROJECT_ROOT / "resources" / "style.qss"
    if not qss_path.is_file():
        return ""
    icons_dir = (PROJECT_ROOT / "resources" / "icons").resolve().as_posix()
    return qss_path.read_text(encoding="utf-8").replace("__ICONS_DIR__", icons_dir)


def main() -> int:
    """Launch the desktop application."""
    configure_logging()
    config = load_config()

    app = QApplication(sys.argv)
    app.setApplicationName("Gemini Video Studio")
    app.setStyle("Fusion")
    app.setPalette(build_dark_palette())
    app.setWindowIcon(build_app_icon())

    stylesheet = load_stylesheet()
    if stylesheet:
        app.setStyleSheet(stylesheet)

    window = MainWindow(config=config)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

