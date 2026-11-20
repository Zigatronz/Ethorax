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
        self.setFixedSize(480, 420)

        # Uses inspect-based isolated userdata path
        self.storage_dir: Path = get_userdata_path()
        self.stats_file: Path = self.storage_dir / "cookie_stats.json"

        self.cracked_count: int = self._load_cracked_count()
        self.current_fortune: str = "Tap the fortune cookie to crack it open!"

        self._init_ui()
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

        # Main glassmorphic card container
        self.card: QFrame = QFrame(self)
        self.card.setStyleSheet(
            """
            QFrame {
                background-color: rgba(24, 28, 38, 0.95);
                border: 1px solid rgba(251, 191, 36, 0.35);
                border-radius: 16px;
            }
            """
        )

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
        title_lbl.setStyleSheet("font-size: 18px; font-weight: bold; color: #fbbf24;")
        header_box.addWidget(title_lbl)
        header_box.addStretch()

        btn_close: QPushButton = QPushButton("✕")
        btn_close.setFixedSize(28, 28)
        btn_close.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 0.1); color: #e2e8f0; "
            "border-radius: 14px; font-size: 13px; font-weight: bold; } "
            "QPushButton:hover { background: #ef4444; color: #ffffff; }"
        )
        btn_close.clicked.connect(self._close_window)
        header_box.addWidget(btn_close)
        card_layout.addLayout(header_box)

        # Cookie Graphic / Icon Button
        self.btn_cookie: QPushButton = QPushButton("🥠")
        self.btn_cookie.setStyleSheet(
            "QPushButton { background: transparent; font-size: 72px; border: none; padding: 10px; } "
            "QPushButton:hover { font-size: 80px; }"
        )
        self.btn_cookie.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cookie.clicked.connect(self._crack_cookie)
        card_layout.addWidget(self.btn_cookie, 0, Qt.AlignmentFlag.AlignCenter)

        # Fortune Paper Slip
        self.lbl_fortune: QLabel = QLabel(self.current_fortune)
        self.lbl_fortune.setWordWrap(True)
        self.lbl_fortune.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_fortune.setStyleSheet(
            "background-color: rgba(254, 243, 199, 0.1); border: 1px dashed #fbbf24; "
            "color: #fef08a; padding: 16px; border-radius: 8px; font-size: 14px; font-style: italic;"
        )
        card_layout.addWidget(self.lbl_fortune)

        # Counter display
        self.lbl_counter: QLabel = QLabel(f"Total Cookies Cracked: {self.cracked_count}")
        self.lbl_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_counter.setStyleSheet("color: #94a3b8; font-size: 12px;")
        card_layout.addWidget(self.lbl_counter)

        # Action button to crack
        self.btn_crack: QPushButton = QPushButton("Crack Another Cookie")
        self.btn_crack.setStyleSheet(
            """
            QPushButton {
                background-color: #d97706;
                color: #ffffff;
                font-weight: 600;
                font-size: 14px;
                border-radius: 8px;
                padding: 10px;
                border: none;
            }
            QPushButton:hover {
                background-color: #b45309;
            }
            """
        )
        self.btn_crack.clicked.connect(self._crack_cookie)
        card_layout.addWidget(self.btn_crack)

        layout.addWidget(self.card)

    def _crack_cookie(self) -> None:
        # Selects a fresh fortune and increments storage counter
        self.cracked_count += 1
        self._save_cracked_count()
        self.lbl_counter.setText(f"Total Cookies Cracked: {self.cracked_count}")

        fortune_chosen: str = random.choice(FORTUNES)
        if self.topic:
            fortune_chosen = f"Regarding {self.topic}: {fortune_chosen}"

        self.lbl_fortune.setText(f'"{fortune_chosen}"')

    def _close_window(self) -> None:
        if self in CookieJarWidget._active_instances:
            CookieJarWidget._active_instances.remove(self)
        self.close()
