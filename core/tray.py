import os
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QSystemTrayIcon, QMenu
from PySide6.QtGui import QIcon, QAction
from core.logger import get_logger

ROOT_DIR: str = os.path.dirname(os.path.dirname(__file__))
ICON_PATH: str = os.path.join(os.path.dirname(__file__), "icon.ico")


class SystemTrayManager(QObject):
    # Tray actions signals
    toggle_chat_requested = Signal()
    open_settings_requested = Signal()
    exit_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.logger = get_logger()
        self.tray_icon = QSystemTrayIcon()

        # Load icon or default fallback
        if os.path.exists(ICON_PATH):
            self.icon = QIcon(ICON_PATH)
        else:
            self.icon = QIcon()

        self.tray_icon.setIcon(self.icon)
        self.tray_icon.setToolTip("Ethorax Framework Launcher")

        self.setup_menu()

    def setup_menu(self) -> None:
        # Builds system tray context menu
        menu = QMenu()

        action_toggle = QAction("Open Chat AI", menu)
        action_toggle.triggered.connect(self.toggle_chat_requested.emit)
        menu.addAction(action_toggle)

        action_settings = QAction("Settings", menu)
        action_settings.triggered.connect(self.open_settings_requested.emit)
        menu.addAction(action_settings)

        menu.addSeparator()

        action_exit = QAction("Exit Ethorax", menu)
        action_exit.triggered.connect(self.exit_requested.emit)
        menu.addAction(action_exit)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self.on_tray_activated)

    def on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        # Handles left click single-click event vs right-click menu
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_chat_requested.emit()

    def show(self) -> None:
        self.tray_icon.show()

    def hide(self) -> None:
        self.tray_icon.hide()