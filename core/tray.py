from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, Optional
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QSystemTrayIcon, QMenu, QWidget
from core.logger import logger
from core.notification import load_ethorax_icon
from core.theme import get_colors, theme_manager


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent


def create_default_app_icon() -> QIcon:
    # Loads the official ethorax_logo.svg icon for the system tray and application windows
    return load_ethorax_icon()


class SystemTrayManager(QObject):
    # Signals for menu actions
    open_overlay_requested: Signal = Signal()
    open_settings_requested: Signal = Signal()
    reload_extensions_requested: Signal = Signal()
    restart_requested: Signal = Signal()
    exit_requested: Signal = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.tray_icon: QSystemTrayIcon = QSystemTrayIcon(parent)
        self.tray_icon.setIcon(create_default_app_icon())
        self.tray_icon.setToolTip("Ethorax - AI Command Overlay")

        self._build_context_menu()
        self._apply_theme_styles()
        theme_manager.theme_changed.connect(self._apply_theme_styles)
        self.tray_icon.activated.connect(self._on_tray_activated)

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        c: Dict[str, str] = get_colors()
        self.context_menu.setStyleSheet(
            f"""
            QMenu {{
                background-color: {c["bg_card"]};
                color: {c["text_primary"]};
                border: 1px solid {c["border_strong"]};
                border-radius: 6px;
                padding: 6px;
                font-family: 'Segoe UI', system-ui, sans-serif;
                font-size: 13px;
            }}
            QMenu::item {{
                padding: 8px 24px;
                border-radius: 4px;
            }}
            QMenu::item:selected {{
                background-color: {c["primary"]};
                color: {c["on_primary"]};
            }}
            QMenu::separator {{
                height: 1px;
                background-color: {c["border_subtle"]};
                margin: 4px 8px;
            }}
            """
        )

    def _build_context_menu(self) -> None:
        # Context menu retained on self to prevent garbage collection
        self.context_menu: QMenu = QMenu()

        # Open Overlay Action
        action_open = self.context_menu.addAction("Open Chat AI (Overlay)")
        action_open.triggered.connect(self.open_overlay_requested.emit)

        # Open Settings Action
        action_settings = self.context_menu.addAction("Settings...")
        action_settings.triggered.connect(self.open_settings_requested.emit)

        self.context_menu.addSeparator()

        # Reload Extensions Action (fast in-process refresh)
        action_reload = self.context_menu.addAction("Reload Extensions")
        action_reload.triggered.connect(self.reload_extensions_requested.emit)

        # Restart Ethorax Action
        action_restart = self.context_menu.addAction("Restart Ethorax")
        action_restart.triggered.connect(self.restart_requested.emit)

        self.context_menu.addSeparator()

        # Exit Action
        action_exit = self.context_menu.addAction("Exit Ethorax")
        action_exit.triggered.connect(self.exit_requested.emit)

        self.tray_icon.setContextMenu(self.context_menu)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Toggle overlay when left-clicking the tray icon
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_overlay_requested.emit()

    def show(self) -> None:
        # Displays the icon in the system tray area
        self.tray_icon.show()
        logger.info("System tray icon initialized and shown.")

    def hide(self) -> None:
        # Hides the tray icon
        self.tray_icon.hide()
