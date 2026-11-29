from __future__ import annotations
import time
from pathlib import Path
from typing import Callable, Optional
from PySide6.QtCore import Qt, QTimer, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPaintEvent
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QFrame,
    QGraphicsDropShadowEffect,
    QApplication,
)
from core.logger import logger
from core.notification import (
    ETHORAX_WORDMARK_SVG,
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    load_svg_pixmap,
)
from core.theme import color_with_alpha, get_colors


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Official SVG wordmark brand path
BRAND_WORDMARK_PATH: Path = ETHORAX_WORDMARK_SVG

# Settings file path for configurable splash screen duration
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Unique local socket server name for single-instance lock
SINGLE_INSTANCE_KEY: str = "Ethorax_Desktop_Overlay_SingleInstance_Lock_v1"


def _load_configured_splash_duration_ms() -> int:
    # Reads user-configured minimum splash screen duration from userdata/settings.json
    if SETTINGS_PATH.is_file():
        try:
            import json
            with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
                data = json.load(file_handle)
                val: int = int(data.get("startup_splash_duration_ms", 1000))
                return max(0, min(15000, val))
        except Exception as exc:
            logger.debug(f"Using default 1000ms splash duration: {exc}")
    return 1000


class SingleInstanceGuard:
    def __init__(self, key: str = SINGLE_INSTANCE_KEY) -> None:
        self.key: str = key
        self.server: Optional[QLocalServer] = None
        self.is_another_instance_running: bool = False
        self._check_existing()

    def _check_existing(self) -> None:
        # Attempts to connect to an existing Ethorax local socket server
        socket: QLocalSocket = QLocalSocket()
        socket.connectToServer(self.key)
        if socket.waitForConnected(250):
            self.is_another_instance_running = True
            socket.disconnectFromServer()
            logger.warning("Detected an existing running instance of Ethorax.")
            return

        # Clean up any stale socket from a previous crash and listen
        QLocalServer.removeServer(self.key)
        self.server = QLocalServer()
        if not self.server.listen(self.key):
            logger.warning(f"Could not bind single-instance lock '{self.key}': {self.server.errorString()}")

    def release(self) -> None:
        # Closes local socket server and destroys pipe handle immediately on exit/restart
        logger.info(f"[SingleInstanceGuard] Releasing lock key='{self.key}' (server_present={self.server is not None})")
        if self.server is not None:
            try:
                self.server.close()
                logger.debug("[SingleInstanceGuard] QLocalServer closed.")
            except Exception as exc:
                logger.warning(f"[SingleInstanceGuard] QLocalServer.close() error: {exc}")
            try:
                removed: bool = QLocalServer.removeServer(self.key)
                logger.debug(f"[SingleInstanceGuard] QLocalServer.removeServer() -> {removed}")
            except Exception as exc:
                logger.warning(f"[SingleInstanceGuard] QLocalServer.removeServer() error: {exc}")
            try:
                self.server.deleteLater()
                logger.debug("[SingleInstanceGuard] QLocalServer scheduled for deleteLater().")
            except Exception as exc:
                logger.warning(f"[SingleInstanceGuard] QLocalServer.deleteLater() error: {exc}")
            self.server = None


class SplashSpinnerWidget(QWidget):
    def __init__(self, parent: Optional[QWidget] = None, color_token: str = "accent") -> None:
        super().__init__(parent)
        self._color_token: str = color_token
        self.setFixedSize(16, 16)
        self._angle: int = 0
        self._timer: QTimer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._rotate)
        self._timer.start()

    def _rotate(self) -> None:
        self._angle = (self._angle + 18) % 360
        self.update()

    def stop(self) -> None:
        self._timer.stop()

    def paintEvent(self, event: QPaintEvent) -> None:
        c = get_colors()
        stroke_hex: str = c.get(self._color_token, c["accent"])
        painter: QPainter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen: QPen = QPen(QColor(stroke_hex), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        rect: QRectF = QRectF(2.0, 2.0, 12.0, 12.0)
        painter.drawArc(rect, -self._angle * 16, 270 * 16)
        painter.end()


class StartupSplashScreen(QWidget):
    def __init__(
        self,
        minimum_duration_ms: Optional[int] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._shown_timestamp: float = 0.0
        self._minimum_duration_ms: int = (
            minimum_duration_ms
            if minimum_duration_ms is not None
            else _load_configured_splash_duration_ms()
        )

        # Frameless centered splash window matching splash.html specification
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.SplashScreen
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(load_ethorax_icon())
        self.setFixedSize(360, 360)

        self._init_ui()
        self._center_on_screen()

    def _init_ui(self) -> None:
        outer_layout: QVBoxLayout = QVBoxLayout(self)
        outer_layout.setContentsMargins(20, 20, 20, 20)

        c = get_colors()

        # 320x320 themed splash card
        self.card: QFrame = QFrame(self)
        self.card.setObjectName("splashCard")
        self.card.setFixedSize(320, 320)
        self.card.setStyleSheet(
            f"""
            QFrame#splashCard {{
                background-color: {color_with_alpha(c["bg_surface"], 0.94)};
                border: 1px solid {color_with_alpha(c["accent"], 0.34)};
                border-radius: 14px;
            }}
            """
        )

        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(36)
        shadow.setColor(QColor(0, 0, 0, 200))
        shadow.setOffset(0, 12)
        self.card.setGraphicsEffect(shadow)

        card_layout: QVBoxLayout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(24, 24, 24, 24)
        card_layout.setSpacing(0)

        card_layout.addStretch(1)

        # Center Brand Section (ethorax_wordmark_logo.svg + "AT YOUR SERVICE.")
        brand_layout: QVBoxLayout = QVBoxLayout()
        brand_layout.setSpacing(8)
        brand_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.logo_label: QLabel = QLabel()
        self.logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix: QPixmap = load_svg_pixmap(BRAND_WORDMARK_PATH, width=215)
        if not pix.isNull():
            self.logo_label.setPixmap(pix)
        else:
            self.logo_label.setText("ETHORAX")
            self.logo_label.setStyleSheet(
                f"color: {c['text_primary']}; font-size: 32px; font-weight: 800; letter-spacing: 4px; background: transparent; border: none;"
            )
        brand_layout.addWidget(self.logo_label)

        self.tagline_label: QLabel = QLabel("AT YOUR SERVICE.")
        self.tagline_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tagline_label.setStyleSheet(
            f"color: {c['text_muted']}; font-size: 11px; font-weight: 600; letter-spacing: 2px; background: transparent; border: none;"
        )
        brand_layout.addWidget(self.tagline_label)

        card_layout.addLayout(brand_layout)
        card_layout.addStretch(1)

        # Bottom Footer Section (status text on left, spinner on right)
        footer_layout: QHBoxLayout = QHBoxLayout()
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.setSpacing(12)

        self.footer_text: QLabel = QLabel("INITIALIZING CORE MODULES...")
        self.footer_text.setStyleSheet(
            f"color: {c['text_muted']}; font-size: 10px; font-weight: 600; letter-spacing: 1px; background: transparent; border: none;"
        )
        footer_layout.addWidget(self.footer_text, 1, Qt.AlignmentFlag.AlignBottom)

        self.spinner: SplashSpinnerWidget = SplashSpinnerWidget(self.card)
        footer_layout.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignBottom)

        card_layout.addLayout(footer_layout)
        outer_layout.addWidget(self.card)

    def _center_on_screen(self) -> None:
        # Centers splash screen on the monitor containing the mouse cursor
        center_widget_on_cursor_screen(self)

    def show_splash(self) -> None:
        self._center_on_screen()
        self._shown_timestamp = time.monotonic()
        self.show()
        self.raise_()
        QApplication.processEvents()

    def set_status(self, status_message: str) -> None:
        # Updates the footer status text on the startup UI
        self.footer_text.setText(status_message.upper())
        QApplication.processEvents()

    def finish_after_minimum(
        self,
        on_finished: Optional[Callable[[], None]] = None,
        duration_ms: Optional[int] = None,
    ) -> None:
        # Guarantees the splash screen stays visible for the user-configured startup_splash_duration_ms
        target_ms: int = (
            max(0, int(duration_ms))
            if duration_ms is not None
            else _load_configured_splash_duration_ms()
        )
        self._minimum_duration_ms = target_ms
        elapsed_ms: int = int((time.monotonic() - self._shown_timestamp) * 1000.0)
        remaining_ms: int = max(0, target_ms - elapsed_ms)

        def _complete() -> None:
            self.spinner.stop()
            self.hide()
            if on_finished is not None:
                on_finished()
            self.deleteLater()

        QTimer.singleShot(remaining_ms, _complete)

    def finish_with_minimum_duration(
        self,
        on_finished: Optional[Callable[[], None]] = None,
        duration_ms: Optional[int] = None,
    ) -> None:
        # Alias for finish_after_minimum respecting configured startup_splash_duration_ms
        self.finish_after_minimum(on_finished=on_finished, duration_ms=duration_ms)


class ExitingOverlayWindow(QWidget):
    # Compact borderless floating window centered on the cursor's monitor during graceful exit or restart
    def __init__(
        self,
        title: str = "Exiting Ethorax...",
        subtitle: str = "Shutting down background services...",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(load_ethorax_icon())
        self.setFixedSize(320, 116)
        self._init_ui(title, subtitle)

    def _init_ui(self, title: str, subtitle: str) -> None:
        c = get_colors()
        outer_layout: QVBoxLayout = QVBoxLayout(self)
        outer_layout.setContentsMargins(14, 14, 14, 14)

        self.card: QFrame = QFrame(self)
        self.card.setObjectName("exitingCard")
        self.card.setStyleSheet(
            f"""
            QFrame#exitingCard {{
                background-color: {color_with_alpha(c["bg_surface"], 0.96)};
                border: 1px solid {color_with_alpha(c["accent"], 0.38)};
                border-radius: 12px;
            }}
            """
        )

        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setColor(QColor(0, 0, 0, 200))
        shadow.setOffset(0, 8)
        self.card.setGraphicsEffect(shadow)

        card_layout: QHBoxLayout = QHBoxLayout(self.card)
        card_layout.setContentsMargins(18, 14, 18, 14)
        card_layout.setSpacing(14)

        self.spinner: SplashSpinnerWidget = SplashSpinnerWidget(self.card)
        card_layout.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col: QVBoxLayout = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(4)

        self.lbl_title: QLabel = QLabel(title)
        self.lbl_title.setStyleSheet(
            f"color: {c['text_primary']}; font-size: 14px; font-weight: 700; background: transparent; border: none;"
        )
        text_col.addWidget(self.lbl_title)

        self.lbl_status: QLabel = QLabel(subtitle)
        self.lbl_status.setStyleSheet(
            f"color: {c['text_muted']}; font-size: 11px; background: transparent; border: none;"
        )
        text_col.addWidget(self.lbl_status)

        card_layout.addLayout(text_col, 1)
        outer_layout.addWidget(self.card)

    def show_exiting(self) -> None:
        # Positions centered on the monitor containing the mouse cursor and displays immediately
        center_widget_on_cursor_screen(self)
        self.show()
        self.raise_()
        QApplication.processEvents()

    def set_status(self, message: str) -> None:
        # Updates the live shutdown status line and flushes paint events
        self.lbl_status.setText(message)
        QApplication.processEvents()

    def close_exiting(self) -> None:
        # Stops spinner and cleanly hides/closes the exiting overlay
        self.spinner.stop()
        self.hide()
        self.close()
        QApplication.processEvents()
