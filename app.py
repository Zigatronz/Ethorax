import sys
import os
from PySide6.QtWidgets import QApplication
from core.logger import get_logger
from core.settings import load_settings
from core.LM import LMClient
from core.extension_manager import ExtensionManager
from core.chat import ChatManager
from core.hotkey import HotkeyManager
from core.tray import SystemTrayManager
from core.chat_gui import TransparentChatOverlay
from core.settings_gui import show_settings_ui


class EthoraxApp:
    def __init__(self) -> None:
        self.logger = get_logger()
        self.logger.info("Initializing Ethorax Framework...")

        # Load system settings
        self.settings = load_settings()
        hotkey_str = self.settings.get("global_hotkey", "Ctrl+Alt+C")

        # Initialize LM and extension manager
        self.lm_client = LMClient()
        self.ext_manager = ExtensionManager()
        self.chat_manager = ChatManager(
            ext_manager=self.ext_manager,
            lm_client=self.lm_client
        )

        # Build UI overlay and tray icon
        self.overlay = TransparentChatOverlay(
            chat_manager=self.chat_manager,
            lm_client=self.lm_client
        )
        self.tray = SystemTrayManager()

        # Connect system tray signals
        self.tray.toggle_chat_requested.connect(self.toggle_overlay)
        self.tray.open_settings_requested.connect(self.open_settings)
        self.tray.exit_requested.connect(self.quit_app)

        # Initialize zero-CPU background global hotkey engine
        self.hotkey_mgr = HotkeyManager(hotkey_str)
        self.hotkey_mgr.triggered.connect(self.toggle_overlay)

    def start(self) -> None:
        # Starts background listeners and displays tray icon
        self.lm_client.check_health()
        self.tray.show()
        self.hotkey_mgr.start()
        self.logger.info("Ethorax Framework is running in system tray.")

    def toggle_overlay(self) -> None:
        # Toggles translucent launcher overlay visibility
        if self.overlay.isVisible():
            self.overlay.hide()
        else:
            self.overlay.show()

    def open_settings(self) -> None:
        # Opens core configuration GUI window
        show_settings_ui()

    def quit_app(self) -> None:
        # Cleanly releases global hotkey and stops application
        self.logger.info("Shutting down Ethorax Framework...")
        self.hotkey_mgr.stop()
        self.tray.hide()
        QApplication.quit()


def main() -> None:
    # Entry point initialization
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    ethorax = EthoraxApp()
    ethorax.start()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()