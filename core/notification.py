from __future__ import annotations
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from PySide6.QtCore import QObject, Qt, QTimer, QPoint, QRect, QSize, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QMouseEvent, QEnterEvent, QPainter, QPixmap, QScreen
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QProgressBar,
    QGraphicsDropShadowEffect,
    QApplication,
    QSystemTrayIcon,
)
from core.logger import logger


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Core built-in themes folder
CORE_THEME_DIR: Path = BASE_DIR / "core" / "theme"

# User customizable themes folder
USER_THEME_DIR: Path = BASE_DIR / "userdata" / "theme"

# Path to settings.json
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Core built-in source assets folder
CORE_SOURCE_DIR: Path = BASE_DIR / "core" / "source"

# Official SVG brand assets (app/tray icon and wordmark logo)
ETHORAX_LOGO_SVG: Path = CORE_SOURCE_DIR / "ethorax_logo.svg"
ETHORAX_WORDMARK_SVG: Path = CORE_SOURCE_DIR / "ethorax_wordmark_logo.svg"

# Sleek transparent modern overlay scrollbar stylesheet (applied globally across scroll areas)
MODERN_SCROLLBAR_QSS: str = """
QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 1px 2px 1px;
    border-radius: 3px;
}
QScrollBar::handle:vertical {
    background: rgba(148, 163, 184, 0.28);
    min-height: 28px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(56, 189, 248, 0.65);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
    background: none;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    height: 0px;
    background: transparent;
}
"""


def get_cursor_screen() -> Optional[QScreen]:
    # Returns the QScreen currently containing the mouse cursor, falling back to primary screen
    app = QApplication.instance()
    if app is None:
        return None
    cursor_pos: QPoint = QCursor.pos()
    screen: Optional[QScreen] = QApplication.screenAt(cursor_pos)
    if screen is None:
        screen = QApplication.primaryScreen()
    return screen


def center_widget_on_cursor_screen(widget: QWidget) -> None:
    # Centers a window or dialog on the monitor where the mouse cursor currently resides
    screen: Optional[QScreen] = get_cursor_screen()
    if screen is None:
        return
    avail: QRect = screen.availableGeometry()
    geo: QRect = widget.frameGeometry()
    width: int = geo.width() if geo.width() > 0 else widget.width()
    height: int = geo.height() if geo.height() > 0 else widget.height()
    x_pos: int = avail.x() + max(0, (avail.width() - width) // 2)
    y_pos: int = avail.y() + max(0, (avail.height() - height) // 2)
    widget.move(x_pos, y_pos)


def fit_overlay_to_cursor_screen(widget: QWidget) -> None:
    # Positions and sizes a full-screen overlay window to match the monitor containing the mouse cursor
    screen: Optional[QScreen] = get_cursor_screen()
    if screen is None:
        return
    widget.setGeometry(screen.geometry())


def load_svg_pixmap(
    svg_path: Path,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> QPixmap:
    # Renders an SVG brand asset cleanly at crisp resolution while preserving aspect ratio
    if not svg_path.is_file():
        return QPixmap()

    try:
        from PySide6.QtSvg import QSvgRenderer

        renderer: QSvgRenderer = QSvgRenderer(str(svg_path))
        if renderer.isValid():
            default_size: QSize = renderer.defaultSize()
            orig_w: int = max(1, default_size.width())
            orig_h: int = max(1, default_size.height())

            if width is not None and height is not None:
                target_w, target_h = width, height
            elif width is not None:
                target_w = max(1, width)
                target_h = max(1, int(round(orig_h * (target_w / float(orig_w)))))
            elif height is not None:
                target_h = max(1, height)
                target_w = max(1, int(round(orig_w * (target_h / float(orig_h)))))
            else:
                target_w, target_h = orig_w, orig_h

            pixmap: QPixmap = QPixmap(target_w, target_h)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter: QPainter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            renderer.render(painter)
            painter.end()
            return pixmap
    except Exception as exc:
        logger.debug(f"QtSvg rendering fallback for {svg_path.name}: {exc}")

    # Fallback via QIcon/QPixmap native Qt image plugin
    fallback_pix: QPixmap = QPixmap(str(svg_path))
    if fallback_pix.isNull():
        icon: QIcon = QIcon(str(svg_path))
        req_w: int = width or height or 64
        req_h: int = height or width or 64
        fallback_pix = icon.pixmap(req_w, req_h)
    if fallback_pix.isNull():
        return fallback_pix
    if width is not None and height is not None:
        return fallback_pix.scaled(
            width,
            height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    if width is not None:
        return fallback_pix.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
    if height is not None:
        return fallback_pix.scaledToHeight(height, Qt.TransformationMode.SmoothTransformation)
    return fallback_pix


def load_ethorax_icon() -> QIcon:
    # Builds a multi-size QIcon from ethorax_logo.svg for tray, taskbar, and window headers
    if ETHORAX_LOGO_SVG.is_file():
        icon: QIcon = QIcon()
        for sz in (16, 24, 32, 48, 64, 128):
            pix: QPixmap = load_svg_pixmap(ETHORAX_LOGO_SVG, width=sz, height=sz)
            if not pix.isNull():
                icon.addPixmap(pix)
        if not icon.isNull():
            return icon
        direct_icon: QIcon = QIcon(str(ETHORAX_LOGO_SVG))
        if not direct_icon.isNull():
            return direct_icon

    # Programmatic fallback icon if SVG file is missing
    pixmap: QPixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter: QPainter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(14, 165, 233))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)
    painter.setBrush(QColor(15, 23, 42))
    painter.drawRoundedRect(8, 8, 48, 48, 10, 10)
    painter.end()
    return QIcon(pixmap)


class ThemeManager:
    def __init__(self) -> None:
        self.themes: Dict[str, Dict[str, Any]] = {}
        self.scan_themes()

    def scan_themes(self) -> Dict[str, Dict[str, Any]]:
        # Scans both core/theme/*/theme.json and userdata/theme/*/theme.json
        self.themes.clear()
        for root_dir, source_tag in [(CORE_THEME_DIR, "core"), (USER_THEME_DIR, "userdata")]:
            if not root_dir.is_dir():
                root_dir.mkdir(parents=True, exist_ok=True)
                continue
            for folder in root_dir.iterdir():
                if not folder.is_dir():
                    continue
                theme_json: Path = folder / "theme.json"
                if not theme_json.is_file():
                    continue
                try:
                    with open(theme_json, "r", encoding="utf-8") as file_handle:
                        data: Dict[str, Any] = json.load(file_handle)
                    theme_id: str = str(data.get("id", folder.name))
                    data["_id"] = theme_id
                    data["_folder"] = str(folder)
                    data["_source"] = source_tag
                    self.themes[theme_id] = data
                except Exception as exc:
                    logger.warning(f"Failed to load theme {theme_json}: {exc}")
        return self.themes

    def get_available_themes(self) -> Dict[str, Dict[str, Any]]:
        # Returns dictionary of all discovered themes
        self.scan_themes()
        return self.themes

    def get_active_theme_id(self) -> str:
        # Reads active theme id from settings.json
        if SETTINGS_PATH.is_file():
            try:
                with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
                    data: Dict[str, Any] = json.load(file_handle)
                    return str(data.get("theme", "glassmorphic_dark"))
            except Exception as exc:
                logger.debug(f"Fallback to default theme id: {exc}")
        return "glassmorphic_dark"

    def get_active_theme(self) -> Dict[str, Any]:
        # Returns the active theme dictionary with fallback defaults
        theme_id: str = self.get_active_theme_id()
        if theme_id not in self.themes:
            self.scan_themes()
        if theme_id in self.themes:
            return self.themes[theme_id]
        if "glassmorphic_dark" in self.themes:
            return self.themes["glassmorphic_dark"]
        return {
            "id": "glassmorphic_dark",
            "name": "Glassmorphic Dark",
            "_folder": str(CORE_THEME_DIR / "glassmorphic_dark"),
            "colors": {
                "bg_overlay": "rgba(15, 18, 26, 0.94)",
                "bg_pane_side": "rgba(11, 13, 20, 0.65)",
                "bg_input": "#0b0d14",
                "bg_input_focus": "#0f121d",
                "bg_user_bubble": "#0284c7",
                "bg_assistant_bubble": "#1e2230",
                "bg_tool_bubble": "#0f172a",
                "accent": "#38bdf8",
                "accent_hover": "#0369a1",
                "accent_muted": "rgba(56, 189, 248, 0.15)",
                "border": "rgba(255, 255, 255, 0.12)",
                "text_primary": "#f8fafc",
                "text_secondary": "#94a3b8",
                "text_muted": "#64748b",
            },
            "sounds": {
                "notify": "sounds/notify.wav",
                "warning": "sounds/warning.wav",
                "error": "sounds/error.wav",
            },
        }

    def resolve_sound_path(self, sound_key: str) -> Optional[Path]:
        # Resolves notify, warning, or error WAV file path from active theme or fallback
        active_theme: Dict[str, Any] = self.get_active_theme()
        folder_str: str = str(active_theme.get("_folder", ""))
        sounds_map: Dict[str, str] = active_theme.get("sounds", {})
        rel_sound: str = sounds_map.get(sound_key, f"sounds/{sound_key}.wav")

        if folder_str:
            candidate: Path = Path(folder_str) / rel_sound
            if candidate.is_file():
                return candidate

        fallback: Path = CORE_THEME_DIR / "glassmorphic_dark" / "sounds" / f"{sound_key}.wav"
        if fallback.is_file():
            return fallback
        return None

    def play_sound(self, sound_key: str) -> None:
        # Plays notify, warning, or error WAV sound non-blockingly if sound is enabled
        sound_enabled: bool = True
        if SETTINGS_PATH.is_file():
            try:
                with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
                    data: Dict[str, Any] = json.load(file_handle)
                    sound_enabled = bool(data.get("notification_sound_enabled", True))
            except Exception:
                sound_enabled = True

        if not sound_enabled:
            return

        wav_path: Optional[Path] = self.resolve_sound_path(sound_key)
        if wav_path is None or not wav_path.is_file():
            logger.debug(f"Sound file for '{sound_key}' not found.")
            return

        def _play_worker(file_path: str) -> None:
            try:
                if sys.platform == "win32":
                    import winsound
                    winsound.PlaySound(file_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                else:
                    for player in ["paplay", "aplay", "ffplay"]:
                        try:
                            cmd = [player, file_path] if player != "ffplay" else [player, "-nodisp", "-autoexit", file_path]
                            subprocess.run(
                                cmd,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                timeout=4.0,
                                check=False,
                            )
                            break
                        except FileNotFoundError:
                            continue
            except Exception as exc:
                logger.debug(f"Audio playback skipped: {exc}")

        threading.Thread(target=_play_worker, args=(str(wav_path),), daemon=True).start()


# Singleton theme manager instance
theme_manager: ThemeManager = ThemeManager()


# Minimum display duration for every Ethorax and OS notification (5 seconds)
MIN_NOTIFICATION_DURATION_MS: int = 5000


class KDENeonNotificationCard(QWidget):
    def __init__(
        self,
        title: str,
        message: str,
        level: str = "notify",
        duration_ms: int = MIN_NOTIFICATION_DURATION_MS,
        callback: Optional[Callable[[], None]] = None,
        on_closed: Optional[Callable[[KDENeonNotificationCard], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.title: str = title
        self.message: str = message
        self.level: str = level
        self.duration_ms: int = max(MIN_NOTIFICATION_DURATION_MS, int(duration_ms))
        self.remaining_ms: int = self.duration_ms
        self.callback: Optional[Callable[[], None]] = callback
        self.on_closed: Optional[Callable[[KDENeonNotificationCard], None]] = on_closed
        self._is_hovered: bool = False

        # Frameless always-on-top tool overlay window
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setFixedSize(356, 98)

        if self.callback is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._init_ui()

        # High-frequency timer for smooth KDE Neon bottom progress bar countdown
        self.tick_timer: QTimer = QTimer(self)
        self.tick_timer.setInterval(30)
        self.tick_timer.timeout.connect(self._on_tick)
        self.tick_timer.start()

    def _init_ui(self) -> None:
        theme: Dict[str, Any] = theme_manager.get_active_theme()
        colors: Dict[str, str] = theme.get("colors", {})
        accent_color: str = colors.get("accent", "#38bdf8")

        if self.level == "warning":
            accent_color = "#f59e0b"
        elif self.level == "error":
            accent_color = "#ef4444"

        outer_layout: QVBoxLayout = QVBoxLayout(self)
        outer_layout.setContentsMargins(6, 6, 6, 6)

        self.card: QFrame = QFrame(self)
        self.card.setObjectName("kdeNeonCard")
        self.card.setStyleSheet(
            f"""
            QFrame#kdeNeonCard {{
                background-color: rgba(16, 20, 29, 0.96);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 10px;
            }}
            """
        )

        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setColor(QColor(0, 0, 0, 170))
        shadow.setOffset(0, 4)
        self.card.setGraphicsEffect(shadow)

        card_layout: QVBoxLayout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        # Top content row
        body_widget: QWidget = QWidget()
        body_layout: QHBoxLayout = QHBoxLayout(body_widget)
        body_layout.setContentsMargins(12, 10, 10, 8)
        body_layout.setSpacing(10)

        # Icon badge (ethorax_logo.svg for standard notifications, color badges for warning/error)
        icon_lbl: QLabel = QLabel()
        icon_lbl.setFixedSize(32, 32)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if self.level == "notify" and ETHORAX_LOGO_SVG.is_file():
            logo_pix: QPixmap = load_svg_pixmap(ETHORAX_LOGO_SVG, width=28, height=28)
            if not logo_pix.isNull():
                icon_lbl.setPixmap(logo_pix)
                icon_lbl.setStyleSheet("QLabel { background: transparent; border: none; }")
            else:
                icon_lbl.setText("i")
                icon_lbl.setStyleSheet(
                    f"QLabel {{ background-color: rgba(255, 255, 255, 0.06); color: {accent_color}; "
                    f"border: 1px solid {accent_color}; border-radius: 16px; font-size: 14px; font-weight: 700; }}"
                )
        else:
            badge_symbol: str = "i"
            if self.level == "warning":
                badge_symbol = "!"
            elif self.level == "error":
                badge_symbol = "✕"
            icon_lbl.setText(badge_symbol)
            icon_lbl.setStyleSheet(
                f"""
                QLabel {{
                    background-color: rgba(255, 255, 255, 0.06);
                    color: {accent_color};
                    border: 1px solid {accent_color};
                    border-radius: 16px;
                    font-size: 14px;
                    font-weight: 700;
                }}
                """
            )
        body_layout.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)

        # Title + message column
        text_col: QVBoxLayout = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        title_lbl: QLabel = QLabel(self.title)
        title_lbl.setStyleSheet("color: #f8fafc; font-size: 12px; font-weight: 700; background: transparent;")
        text_col.addWidget(title_lbl)

        msg_lbl: QLabel = QLabel(self.message)
        msg_lbl.setWordWrap(True)
        msg_lbl.setStyleSheet("color: #cbd5e1; font-size: 11px; background: transparent;")
        text_col.addWidget(msg_lbl)
        text_col.addStretch()

        body_layout.addLayout(text_col, 1)

        # Close button
        btn_close: QPushButton = QPushButton("✕")
        btn_close.setFixedSize(20, 20)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setStyleSheet(
            """
            QPushButton {
                background: transparent;
                color: #64748b;
                border: none;
                border-radius: 10px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 0.1);
                color: #f8fafc;
            }
            """
        )
        btn_close.clicked.connect(self.dismiss)
        body_layout.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignTop)

        card_layout.addWidget(body_widget, 1)

        # Thin timeout progress bar at the bottom (KDE Neon style)
        self.progress_bar: QProgressBar = QProgressBar()
        self.progress_bar.setRange(0, self.duration_ms)
        self.progress_bar.setValue(self.duration_ms)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(3)
        self.progress_bar.setStyleSheet(
            f"""
            QProgressBar {{
                background-color: rgba(255, 255, 255, 0.06);
                border: none;
                border-bottom-left-radius: 10px;
                border-bottom-right-radius: 10px;
            }}
            QProgressBar::chunk {{
                background-color: {accent_color};
                border-bottom-left-radius: 10px;
                border-bottom-right-radius: 10px;
            }}
            """
        )
        card_layout.addWidget(self.progress_bar)

        outer_layout.addWidget(self.card)

    def _on_tick(self) -> None:
        # Pauses countdown while mouse hovers over the notification
        if self._is_hovered:
            return
        self.remaining_ms -= 30
        if self.remaining_ms <= 0:
            self.dismiss()
        else:
            self.progress_bar.setValue(self.remaining_ms)

    def enterEvent(self, event: QEnterEvent) -> None:
        # Hold timeout while hovered
        self._is_hovered = True
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        # Resume timeout when mouse leaves
        self._is_hovered = False
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        # Trigger callback if specified when notification is clicked
        if event.button() == Qt.MouseButton.LeftButton:
            if self.callback is not None:
                try:
                    self.callback()
                except Exception as exc:
                    logger.error(f"Notification callback error: {exc}")
            self.dismiss()
        else:
            super().mousePressEvent(event)

    def dismiss(self) -> None:
        self.tick_timer.stop()
        self.hide()
        if self.on_closed is not None:
            self.on_closed(self)
        self.deleteLater()


class _NotificationMainThreadDispatcher(QObject):
    dispatch_requested: Signal = Signal(object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.dispatch_requested.connect(self._on_dispatch, Qt.ConnectionType.QueuedConnection)

    def _on_dispatch(self, callback_fn: Any) -> None:
        if callable(callback_fn):
            try:
                callback_fn()
            except Exception as exc:
                logger.error(f"Notification main-thread dispatch error: {exc}")


class NotificationManager:
    def __init__(self) -> None:
        self._active_cards: List[KDENeonNotificationCard] = []
        self._tray_icon: Optional[QSystemTrayIcon] = None
        self._dispatcher: Optional[_NotificationMainThreadDispatcher] = None

    def _run_on_gui_thread(self, fn: Callable[[], None]) -> None:
        # Ensures UI widgets and tray balloons are always created on the main Qt GUI thread
        app = QApplication.instance()
        if app is None:
            fn()
            return
        if self._dispatcher is None:
            self._dispatcher = _NotificationMainThreadDispatcher()
        gui_thread = app.thread()
        if self._dispatcher.thread() != gui_thread:
            self._dispatcher.moveToThread(gui_thread)
        self._dispatcher.dispatch_requested.emit(fn)

    def set_tray_icon(self, tray_icon: QSystemTrayIcon) -> None:
        # Registers system tray icon for OS-native notification fallback and binds GUI-thread dispatcher
        self._tray_icon = tray_icon
        app = QApplication.instance()
        if app is not None and self._dispatcher is None:
            self._dispatcher = _NotificationMainThreadDispatcher()
            if self._dispatcher.thread() != app.thread():
                self._dispatcher.moveToThread(app.thread())

    def notify(
        self,
        title: str,
        message: str,
        level: str = "notify",
        duration_ms: int = MIN_NOTIFICATION_DURATION_MS,
        callback: Optional[Callable[[], None]] = None,
        play_audio: bool = True,
        style_override: Optional[str] = None,
    ) -> None:
        # Enforces a 5-second minimum timeout on every notification regardless of caller value
        effective_duration_ms: int = max(MIN_NOTIFICATION_DURATION_MS, int(duration_ms))

        # Plays corresponding sound cue (notify.wav, warning.wav, or error.wav)
        if play_audio:
            sound_key: str = level if level in ("notify", "warning", "error") else "notify"
            theme_manager.play_sound(sound_key)

        # Determine configured notification style ('ethorax' vs 'os'), allowing an immediate override
        style: str = str(style_override or "").strip().lower()
        if not style:
            style = "ethorax"
            if SETTINGS_PATH.is_file():
                try:
                    with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
                        data: Dict[str, Any] = json.load(file_handle)
                        style = str(data.get("notification_style", "ethorax")).strip().lower()
                except Exception:
                    style = "ethorax"

        if style == "os" and self._tray_icon is not None:
            icon_type = QSystemTrayIcon.MessageIcon.Information
            if level == "warning":
                icon_type = QSystemTrayIcon.MessageIcon.Warning
            elif level == "error":
                icon_type = QSystemTrayIcon.MessageIcon.Critical

            def _dispatch_os_tray() -> None:
                try:
                    if self._tray_icon is not None:
                        if not self._tray_icon.isVisible():
                            self._tray_icon.show()
                        self._tray_icon.showMessage(title, message, icon_type, effective_duration_ms)
                except Exception as exc:
                    logger.warning(f"Failed to display OS tray notification: {exc}")

            self._run_on_gui_thread(_dispatch_os_tray)
            return

        # Spawn KDE Neon style notification card in bottom-right corner
        def _spawn() -> None:
            card = KDENeonNotificationCard(
                title=title,
                message=message,
                level=level,
                duration_ms=effective_duration_ms,
                callback=callback,
                on_closed=self._on_card_closed,
            )
            self._active_cards.append(card)
            self._reposition_cards()
            card.show()

        self._run_on_gui_thread(_spawn)

    def _on_card_closed(self, card: KDENeonNotificationCard) -> None:
        if card in self._active_cards:
            self._active_cards.remove(card)
        self._reposition_cards()

    def _reposition_cards(self) -> None:
        # Stacks active KDE Neon notifications upward from the bottom-right corner of the cursor's monitor
        screen: Optional[QScreen] = get_cursor_screen()
        if screen is None:
            return
        avail: QRect = screen.availableGeometry()
        margin_right: int = 18
        margin_bottom: int = 18
        spacing: int = 10

        current_bottom: int = avail.bottom() - margin_bottom
        for card in self._active_cards:
            x_pos: int = avail.right() - card.width() - margin_right
            y_pos: int = current_bottom - card.height()
            card.move(QPoint(x_pos, y_pos))
            current_bottom = y_pos - spacing


# Global singleton notification manager
notification_manager: NotificationManager = NotificationManager()
