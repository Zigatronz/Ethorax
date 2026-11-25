from __future__ import annotations
import json
import random
from pathlib import Path
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QColor
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QGraphicsDropShadowEffect,
)
from core.extension_manager import get_userdata_path
from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.theme import color_with_alpha, get_colors, theme_manager


FORTUNES: List[str] = [
    "A journey of a thousand miles begins with a single hotkey.",
    "Your code will compile without warnings on the very first try.",
    "Good things come to those who use speculative SLM filters.",
    "A bug discovered today is a feature remembered tomorrow.",
    "The secret to productivity is a responsive desktop overlay.",
    "Peace of mind is found in zero-CPU background threads.",
    "A serendipitous idea will strike before midnight.",
]


class CookieJarWidget(QWidget):
    # Static container for keeping references to open cookie jar windows
    _active_instances: List[CookieJarWidget] = []

    def __init__(self, topic: Optional[str] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.topic: Optional[str] = topic

        # Frameless floating glassmorphic window
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowIcon(load_ethorax_icon())
        self.setFixedSize(480, 420)

        # Uses inspect-based isolated userdata path
        self.storage_dir: Path = get_userdata_path()
        self.stats_file: Path = self.storage_dir / "cookie_stats.json"

        self.cracked_count: int = self._load_cracked_count()
        self.current_fortune: str = "Tap the fortune cookie to crack it open!"

        self._init_ui()
        self._apply_theme_styles()
        theme_manager.theme_changed.connect(self._apply_theme_styles)
        CookieJarWidget._active_instances.append(self)

    def _load_cracked_count(self) -> int:
        # Reads persistent cracked cookie count from isolated extension userdata
        if not self.stats_file.is_file():
            return 0
        try:
            with open(self.stats_file, "r", encoding="utf-8") as file_handle:
                data: Dict[str, Any] = json.load(file_handle)
                return int(data.get("cracked_count", 0))
        except Exception:
            return 0

    def _save_cracked_count(self) -> None:
        # Writes updated stats into isolated extension userdata
        try:
            with open(self.stats_file, "w", encoding="utf-8") as file_handle:
                json.dump({"cracked_count": self.cracked_count}, file_handle, indent=4)
        except Exception:
            return

    def _init_ui(self) -> None:
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)

        # Main themed card container
        self.card: QFrame = QFrame(self)
        self.card.setObjectName("cookieJarCard")

        shadow: QGraphicsDropShadowEffect = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(30)
        shadow.setColor(QColor(0, 0, 0, 160))
        shadow.setOffset(0, 8)
        self.card.setGraphicsEffect(shadow)

        card_layout: QVBoxLayout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(24, 24, 24, 24)
        card_layout.setSpacing(16)

        # Header with title and close button
        header_box: QHBoxLayout = QHBoxLayout()
        title_lbl: QLabel = QLabel("🥠 Fortune Cookie Jar")
        title_lbl.setObjectName("cookieJarTitle")
        header_box.addWidget(title_lbl)
        header_box.addStretch()

        btn_close: QPushButton = QPushButton("✕")
        btn_close.setObjectName("cookieCloseBtn")
        btn_close.setFixedSize(28, 28)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self._close_window)
        header_box.addWidget(btn_close)
        card_layout.addLayout(header_box)

        # Cookie Graphic / Icon Button
        self.btn_cookie: QPushButton = QPushButton("🥠")
        self.btn_cookie.setObjectName("cookieEmojiBtn")
        self.btn_cookie.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cookie.clicked.connect(self._crack_cookie)
        card_layout.addWidget(self.btn_cookie, 0, Qt.AlignmentFlag.AlignCenter)

        # Fortune Paper Slip
        self.lbl_fortune: QLabel = QLabel(self.current_fortune)
        self.lbl_fortune.setObjectName("cookieFortuneSlip")
        self.lbl_fortune.setWordWrap(True)
        self.lbl_fortune.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(self.lbl_fortune)

        # Counter display
        self.lbl_counter: QLabel = QLabel(f"Total Cookies Cracked: {self.cracked_count}")
        self.lbl_counter.setObjectName("cookieCounterLabel")
        self.lbl_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        card_layout.addWidget(self.lbl_counter)

        # Action button to crack
        self.btn_crack: QPushButton = QPushButton("Crack Another Cookie")
        self.btn_crack.setObjectName("cookieCrackBtn")
        self.btn_crack.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_crack.clicked.connect(self._crack_cookie)
        card_layout.addWidget(self.btn_crack)

        layout.addWidget(self.card)

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        c: Dict[str, str] = get_colors()
        self.card.setStyleSheet(
            f"""
            QFrame#cookieJarCard {{
                background-color: {color_with_alpha(c["bg_surface"], 0.95)};
                border: 1px solid {color_with_alpha(c["accent"], 0.40)};
                border-radius: 16px;
            }}
            QLabel#cookieJarTitle {{
                font-size: 18px;
                font-weight: bold;
                color: {c["accent"]};
                background: transparent;
                border: none;
            }}
            QPushButton#cookieCloseBtn {{
                background-color: {c["bg_elevated"]};
                color: {c["text_secondary"]};
                border: 1px solid {c["border_subtle"]};
                border-radius: 14px;
                font-size: 13px;
                font-weight: bold;
            }}
            QPushButton#cookieCloseBtn:hover {{
                background-color: {c["error_fill"]};
                color: {c["on_error"]};
                border-color: {c["error_border"]};
            }}
            QPushButton#cookieEmojiBtn {{
                background: transparent;
                font-size: 72px;
                border: none;
                padding: 10px;
            }}
            QPushButton#cookieEmojiBtn:hover {{
                font-size: 80px;
            }}
            QLabel#cookieFortuneSlip {{
                background-color: {c["accent_muted"]};
                border: 1px dashed {c["accent"]};
                color: {c["accent_bright"]};
                padding: 16px;
                border-radius: 8px;
                font-size: 14px;
                font-style: italic;
            }}
            QLabel#cookieCounterLabel {{
                color: {c["text_muted"]};
                font-size: 12px;
                background: transparent;
                border: none;
            }}
            QPushButton#cookieCrackBtn {{
                background-color: {c["primary"]};
                color: {c["on_primary"]};
                font-weight: 600;
                font-size: 14px;
                border-radius: 8px;
                padding: 10px;
                border: none;
            }}
            QPushButton#cookieCrackBtn:hover {{
                background-color: {c["primary_hover"]};
            }}
            QPushButton#cookieCrackBtn:pressed {{
                background-color: {c["primary_active"]};
            }}
            """
        )

    def _crack_cookie(self) -> None:
        # Selects a fresh fortune and increments storage counter
        self.cracked_count += 1
        self._save_cracked_count()
        self.lbl_counter.setText(f"Total Cookies Cracked: {self.cracked_count}")

        fortune_chosen: str = random.choice(FORTUNES)
        if self.topic:
            fortune_chosen = f"Regarding {self.topic}: {fortune_chosen}"

        self.lbl_fortune.setText(f'"{fortune_chosen}"')

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def _close_window(self) -> None:
        try:
            theme_manager.theme_changed.disconnect(self._apply_theme_styles)
        except Exception:
            pass
        if self in CookieJarWidget._active_instances:
            CookieJarWidget._active_instances.remove(self)
        self.close()
