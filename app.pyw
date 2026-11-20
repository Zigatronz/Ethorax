from __future__ import annotations
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Optional, List, Type, Dict, Any
from types import TracebackType
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

# Ensure Ethorax root is on sys.path
BASE_DIR: Path = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from core.logger import logger
from core.settings import load_settings, SettingsDialog, settings_notifier
from core.messagebox import show_error_dialog, show_warning_dialog
from core.tray import SystemTrayManager
from core.hotkey import GlobalHotkeyEngine
from core.chat_gui import ChatOverlayWindow
from core.chat import OllamaHealthCheckWorker, warm_up_both_models
from core.extension_manager import extension_manager, extension_watcher
from core.startup import SingleInstanceGuard, StartupSplashScreen, ExitingOverlayWindow
from core.quick_launch import quick_launch
from core.toolextractor import tool_extractor
from core.notification import notification_manager, theme_manager, load_ethorax_icon
from core.create_extension import CreateExtensionDialog
from core.mesh import mesh_manager


class EthoraxApplication:
    def __init__(self) -> None:
        # Guard against re-entrant exit or restart triggers
        self._is_exiting: bool = False
        self._exiting_window: Optional[ExitingOverlayWindow] = None

        # Create or retrieve the QApplication instance
        self.app: QApplication = QApplication.instance() or QApplication(sys.argv)
        self.app.setApplicationName("Ethorax")
        self.app.setApplicationDisplayName("Ethorax AI Command Overlay")
        self.app.setWindowIcon(load_ethorax_icon())
        self.app.setQuitOnLastWindowClosed(False)

        # Set up global crash handler
        self._setup_exception_hook()

        # Enforce single-instance execution lock
        self.instance_guard: SingleInstanceGuard = SingleInstanceGuard()
        if self.instance_guard.is_another_instance_running:
            logger.warning("Duplicate Ethorax launch detected. Exiting immediately.")
            theme_manager.play_sound("warning")
            show_warning_dialog(
                "Ethorax Already Running",
                "Another instance of Ethorax is already running in your system tray.\n"
                "Press your global hotkey (default: Alt+Space) to summon it.",
            )
            sys.exit(0)

        # Show 320x320 startup splash screen centered on the cursor's monitor
        self.splash: StartupSplashScreen = StartupSplashScreen()
        self.splash.show_splash()
        self.splash.set_status("Loading user settings & theme...")

        # Load user configuration
        self.settings: Dict[str, Any] = load_settings()

        # Instantiate core UI and background engines
        self.splash.set_status("Initializing 3-pane AI overlay...")
        self.overlay: ChatOverlayWindow = ChatOverlayWindow()

        self.splash.set_status("Configuring system tray & notifications...")
        self.tray_manager: SystemTrayManager = SystemTrayManager()
        notification_manager.set_tray_icon(self.tray_manager.tray_icon)

        self.splash.set_status("Binding global zero-CPU hotkey...")
        self.hotkey_engine: GlobalHotkeyEngine = GlobalHotkeyEngine(
            hotkey_str=str(self.settings.get("global_hotkey", "Alt+Space"))
        )

        # Wire all application signals
        self._connect_signals()

    def _setup_exception_hook(self) -> None:
        # Installs centralized exception handling to prevent silent application crashes
        def _handle_exception(
            exc_type: Type[BaseException],
            exc_value: BaseException,
            exc_traceback: Optional[TracebackType],
        ) -> None:
            tb_lines: List[str] = traceback.format_exception(exc_type, exc_value, exc_traceback)
            err_message: str = "".join(tb_lines)
            logger.critical(f"Unhandled exception:\n{err_message}")
            theme_manager.play_sound("error")
            show_error_dialog(
                "Ethorax Critical Error",
                f"An unhandled error occurred:\n{str(exc_value)}\nCheck userdata/logs/ for full details.",
            )

        sys.excepthook = _handle_exception

    def _connect_signals(self) -> None:
        # Connect system tray signals
        self.tray_manager.open_overlay_requested.connect(self.summon_chat_directly)
        self.tray_manager.open_settings_requested.connect(self.open_settings)
        self.tray_manager.reload_extensions_requested.connect(self.reload_extensions)
        self.tray_manager.restart_requested.connect(self.restart_app)
        self.tray_manager.exit_requested.connect(self.quit_app)

        # Connect overlay app lifecycle signals
        self.overlay.app_exit_requested.connect(self.quit_app)
        self.overlay.app_restart_requested.connect(self.restart_app)
        self.overlay.reload_extensions_requested.connect(self.reload_extensions)

        # Connect 3-stage global hotkey cycle
        self.hotkey_engine.hotkey_triggered.connect(self.handle_global_hotkey_cycle)

        # Connect Quick Launch signals
        quick_launch.zero_arg_tool_triggered.connect(self._on_quick_launch_zero_arg_tool)
        quick_launch.freeform_prompt_handoff.connect(self._on_quick_launch_freeform_handoff)
        quick_launch.switch_to_chat_requested.connect(self.summon_chat_directly)

        # Connect low-CPU extension watcher signal
        extension_watcher.changes_detected.connect(self._on_extension_files_changed)

        # Connect incoming peer-to-peer mesh notifications
        mesh_manager.incoming_notification.connect(self._on_mesh_incoming_notification)

        # Subscribe to live settings reload for hotkey updates
        settings_notifier.all_settings_reloaded.connect(self._on_settings_updated)

    def handle_global_hotkey_cycle(self) -> None:
        # 3-stage hotkey cycle:
        # 1st press (from desktop) -> Quick Launch + warm up both models (10m)
        # 2nd press (while Quick Launch is open) -> Close Quick Launch & open 3-Pane Chat GUI
        # 3rd press (while Chat GUI is open) -> Close Chat GUI back to desktop
        if self._is_exiting:
            return

        if self.overlay.isVisible():
            self.overlay.hide()
            logger.debug("Hotkey 3rd stage: Chat GUI hidden back to desktop.")
            return

        if quick_launch.is_visible():
            quick_launch.hide_current()
            self.overlay.summon_overlay()
            logger.debug("Hotkey 2nd stage: Switched from Quick Launch to 3-Pane Chat GUI.")
            return

        # 1st stage: pre-warm both SLM and Main LLM for 10m in VRAM and summon Quick Launch
        warm_up_both_models("10m")
        quick_launch.show_standard_launcher()
        logger.debug("Hotkey 1st stage: Quick Launch summoned and models warmed up for 10m.")

    def summon_chat_directly(self) -> None:
        # Summons the 3-Pane Chat GUI directly on the monitor containing the mouse cursor
        if self._is_exiting:
            return
        if quick_launch.is_visible():
            quick_launch.hide_current()
        self.overlay.summon_overlay()

    def _on_quick_launch_zero_arg_tool(self, tool_name: str) -> None:
        # Executes a zero-argument tool directly from Quick Launch without invoking LLM
        logger.info(f"Quick Launch executing zero-argument tool: '{tool_name}'")
        result_data, _ = tool_extractor.execute_tool(tool_name, {})

        action: str = str(result_data.get("action", ""))
        if action == "open_settings" or tool_name == "open_settings":
            self.open_settings()
            return
        if action == "open_create_extension_wizard" or tool_name == "create_extension":
            dlg = CreateExtensionDialog()
            dlg.exec()
            extension_watcher.refresh_watched_paths()
            return
        if action == "clear_chat_history" or tool_name == "clear_chat_history":
            self.overlay._create_new_session()
            notification_manager.notify(
                title="Chat History Cleared",
                message="Started a fresh Ethorax conversation session.",
                level="notify",
            )
            return
        if action == "reload_extensions" or tool_name == "reload_extensions":
            self.reload_extensions()
            return
        if action == "restart_app" or tool_name == "restart_app":
            self.restart_app()
            return
        if action == "exit_app" or tool_name == "exit_app":
            self.quit_app()
            return

        status: str = str(result_data.get("status", "success")).lower()
        if status == "error":
            err_msg: str = str(result_data.get("message", "Execution error"))
            logger.error(f"Quick Launch tool '{tool_name}' failed: {err_msg}")
            notification_manager.notify(
                title=f"Tool '{tool_name}' Failed",
                message=err_msg,
                level="error",
            )
        else:
            raw_payload: Any = result_data.get("message")
            if raw_payload is None:
                inner_res: Any = result_data.get("result", "Completed")
                if isinstance(inner_res, dict):
                    raw_payload = inner_res.get("message") or str(inner_res)
                else:
                    raw_payload = inner_res
            logger.debug(f"Quick Launch tool '{tool_name}' completed: {raw_payload}")
            notification_manager.notify(
                title=f"Executed: {tool_name.replace('_', ' ')}",
                message=str(raw_payload),
                level="notify",
            )

    def _on_quick_launch_freeform_handoff(self, prompt_text: str) -> None:
        # Hands off unmatched freeform text from Quick Launch to Chat GUI & runs with Main LLM
        logger.info(f"Quick Launch handing off freeform prompt to Chat GUI: '{prompt_text}'")
        self.overlay.summon_overlay(initial_prompt=prompt_text)

    def reload_extensions(self) -> None:
        # Performs an in-place reload of all extensions without restarting Ethorax
        logger.info("Reloading Ethorax extensions in-place...")
        summary: Dict[str, Any] = extension_manager.reload_extensions()
        extension_watcher.refresh_watched_paths()
        self.overlay._update_tool_pills([])
        settings_notifier.all_settings_reloaded.emit()

        total_count: int = int(summary.get("total", 0))
        active_count: int = int(summary.get("active", 0))
        notification_manager.notify(
            title="Extensions Reloaded",
            message=f"Refreshed {total_count} extension(s) ({active_count} active).",
            level="notify",
        )

    def _on_extension_files_changed(self, message: str) -> None:
        # Prompts the user with a 1-click notification whenever the low-CPU watcher sees changes
        logger.info(f"Extension watcher detected change: {message}")
        notification_manager.notify(
            title="Extension Changes Detected",
            message=f"{message} Click to reload extensions now.",
            level="warning",
            callback=self.reload_extensions,
        )

    def _on_mesh_incoming_notification(self, title: str, message: str, level: str) -> None:
        # Routes verified incoming peer notifications onto the Qt main thread
        notification_manager.notify(
            title=title,
            message=message,
            level=level if level in ("notify", "warning", "error") else "notify",
            callback=self.summon_chat_directly,
        )

    def open_settings(self) -> None:
        # Opens modal settings dialog centered on the cursor's monitor
        dlg: SettingsDialog = SettingsDialog()
        dlg.settings_saved.connect(self._on_settings_updated)
        dlg.exec()

    def _on_settings_updated(self) -> None:
        # Reloads configuration and refreshes hotkey & mesh state if modified
        self.settings = load_settings()
        new_hotkey: str = str(self.settings.get("global_hotkey", "Alt+Space"))
        if new_hotkey != self.hotkey_engine.hotkey_str:
            self.hotkey_engine.stop()
            self.hotkey_engine = GlobalHotkeyEngine(hotkey_str=new_hotkey)
            self.hotkey_engine.hotkey_triggered.connect(self.handle_global_hotkey_cycle)
            self.hotkey_engine.start()
            logger.info(f"Hotkey engine restarted with '{new_hotkey}'")

        mesh_enabled: bool = bool(self.settings.get("mesh_enabled", True))
        if mesh_enabled and not mesh_manager.is_running():
            mesh_manager.start()
        elif not mesh_enabled and mesh_manager.is_running():
            mesh_manager.stop()

    def _run_startup_health_check(self) -> None:
        # Pings Ollama daemon non-blocking in background thread
        host: str = str(self.settings.get("ollama_host", "127.0.0.1"))
        port: int = int(self.settings.get("ollama_port", 11434))

        self.health_worker: OllamaHealthCheckWorker = OllamaHealthCheckWorker(host, port)

        def _on_health_result(is_healthy: bool, installed_models: List[str], error: str) -> None:
            if not is_healthy:
                logger.warning(f"Ollama daemon not reachable at {host}:{port}: {error}")
                notification_manager.notify(
                    title="Ollama Daemon Unreachable",
                    message=f"Could not connect to {host}:{port}. Ensure 'ollama serve' is running.",
                    level="warning",
                )
            else:
                from core.settings import get_configured_main_model, get_configured_slm_model
                logger.info(f"Connected to Ollama! Installed models: {installed_models}")
                slm: str = get_configured_slm_model(self.settings)
                main_m: str = get_configured_main_model(self.settings)
                missing: List[str] = []
                if slm and slm not in installed_models and not any(slm in m for m in installed_models):
                    missing.append(slm)
                if main_m and main_m not in installed_models and not any(main_m in m for m in installed_models):
                    missing.append(main_m)
                if missing:
                    logger.warning(f"Recommended models missing in Ollama: {missing}")
                    notification_manager.notify(
                        title="Recommended Models Missing",
                        message=f"Run 'ollama pull {' && ollama pull '.join(missing)}'",
                        level="warning",
                    )

        self.health_worker.health_checked.connect(_on_health_result)
        self.health_worker.start()

    def start(self) -> int:
        # Starts background engines, activates extensions, starts watcher & mesh, and enters Qt loop
        logger.info("Starting Ethorax application lifecycle...")

        # Activate all enabled extensions on startup
        self.splash.set_status("Activating enabled extensions (on_active)...")
        extension_manager.activate_all_enabled_extensions()

        # Start super low-CPU OS-event watcher for extensions/
        self.splash.set_status("Starting low-CPU extension watcher...")
        extension_watcher.start()

        # Start zero-broker Peer-to-Peer Mesh server if enabled
        if bool(self.settings.get("mesh_enabled", True)):
            self.splash.set_status("Starting Peer-to-Peer Mesh server...")
            mesh_manager.start()

        # Display system tray icon
        self.tray_manager.show()

        # Start zero-CPU global hotkey listener
        self.hotkey_engine.start()

        # Finish splash screen respecting user-configured startup_splash_duration_ms
        splash_duration_ms: int = max(0, int(self.settings.get("startup_splash_duration_ms", 1000)))
        self.splash.set_status("Ready. At your service.")
        self.splash.finish_after_minimum(duration_ms=splash_duration_ms)

        # Schedule non-blocking startup health check
        QTimer.singleShot(splash_duration_ms + 100, self._run_startup_health_check)

        logger.info(
            f"Ethorax is running. Press {self.settings.get('global_hotkey', 'Alt+Space')} "
            "once for Quick Launch, twice for AI Chat Overlay."
        )
        return self.app.exec()

    def _spawn_restarted_instance(self) -> None:
        # Spawns a fresh detached Ethorax app.pyw process after the single-instance lock is released
        entry_script: Path = BASE_DIR / "app.pyw"
        cmd: List[str] = [sys.executable, str(entry_script)]
        try:
            if sys.platform == "win32":
                # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                creation_flags: int = 0x00000008 | 0x00000200
                subprocess.Popen(
                    cmd,
                    cwd=str(BASE_DIR),
                    close_fds=True,
                    creationflags=creation_flags,
                )
            else:
                subprocess.Popen(
                    cmd,
                    cwd=str(BASE_DIR),
                    close_fds=True,
                    start_new_session=True,
                )
            logger.info(f"Spawned replacement Ethorax process: {cmd}")
        except Exception as e:
            logger.error(f"Failed to respawn Ethorax during restart: {e}")

    def restart_app(self) -> None:
        # Cleanly shuts down all services and launches a fresh instance of app.pyw
        self.quit_app(restart=True)

    def quit_app(self, restart: bool = False) -> None:
        # Displays a borderless centered Exiting/Restarting floating card until shutdown completes
        if self._is_exiting:
            return
        self._is_exiting = True

        action_label: str = "Restarting Ethorax..." if restart else "Exiting Ethorax..."
        logger.info(action_label)

        exiting_win: ExitingOverlayWindow = ExitingOverlayWindow(
            title=action_label,
            subtitle="Stopping global hotkey & overlays...",
        )
        self._exiting_window = exiting_win
        exiting_win.show_exiting()

        def _perform_shutdown() -> None:
            try:
                self.hotkey_engine.stop()
                if quick_launch.is_visible():
                    quick_launch.hide_current()
                self.tray_manager.hide()
                self.overlay.hide()
                self.overlay.close()

                exiting_win.set_status("Stopping extension file watcher...")
                extension_watcher.stop()

                exiting_win.set_status("Shutting down Peer-to-Peer Mesh server...")
                mesh_manager.stop()

                exiting_win.set_status("Deactivating active extensions...")
                extension_manager.deactivate_all_active_extensions()

                exiting_win.set_status("Releasing single-instance lock...")
                self.instance_guard.release()

                if restart:
                    exiting_win.set_status("Launching fresh Ethorax instance...")
                    self._spawn_restarted_instance()
                else:
                    exiting_win.set_status("Shutdown complete.")
            except Exception as exc:
                logger.error(f"Error during shutdown sequence: {exc}")

            def _finalize_exit() -> None:
                exiting_win.close_exiting()
                self._exiting_window = None
                self.app.quit()

            QTimer.singleShot(260, _finalize_exit)

        QTimer.singleShot(60, _perform_shutdown)


def main() -> None:
    # Main entry point function
    ethorax = EthoraxApplication()
    sys.exit(ethorax.start())


if __name__ == "__main__":
    main()
