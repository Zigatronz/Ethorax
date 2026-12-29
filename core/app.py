from __future__ import annotations
import os
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Optional, List, Type, Dict, Any, Tuple
from types import TracebackType

# Ensure Ethorax root is on sys.path before core imports
BASE_DIR: Path = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

try:
    import time
    from PySide6.QtCore import QEvent, QObject, Qt, QTimer
    from PySide6.QtWidgets import QApplication, QWidget
except ImportError as pyside_exc:
    missing_msg: str = (
        f"Missing required library 'PySide6' ({pyside_exc}).\n"
        "Please run setup_windows.bat (Windows) or ./setup_linux.sh (Linux) first,\n"
        "or install manually with: pip install -r core/requirements.txt"
    )
    sys.stderr.write(f"[Ethorax ERROR] {missing_msg}\n")
    try:
        import tkinter as tk
        from tkinter import messagebox as tk_mb
        root_tk = tk.Tk()
        root_tk.withdraw()
        tk_mb.showerror("Ethorax - Missing Dependency", missing_msg)
        root_tk.destroy()
    except Exception:
        sys.stderr.flush()
    sys.exit(1)

from core.logger import logger
import core.tools.builtin_handlers as _builtin_handlers  # noqa: F401
from core.dependencies import check_and_notify_startup_dependencies
from core.settings import (
    load_settings,
    update_setting,
    detect_address_from_ip,
    get_configured_address,
    SettingsDialog,
    settings_notifier,
)
from core.messagebox import show_error_dialog, show_warning_dialog
from core.tray import SystemTrayManager
from core.hotkey import GlobalHotkeyEngine
from core.ui.chat.overlay_window import ChatOverlayWindow
from core.chat import OllamaHealthCheckWorker
from core.extension_manager import extension_manager, extension_watcher
from core.startup import SingleInstanceGuard, StartupSplashScreen, ExitingOverlayWindow
from core.prompt_overlay import prompt_overlay
from core.toolextractor import tool_extractor
from core.notification import notification_manager, theme_manager, load_ethorax_icon
from core.create_extension import CreateExtensionDialog
from core.mesh.manager import mesh_manager
from core.searxng import searxng_manager
from core.memory import memory_engine
from core.tasks import task_engine


class _MainThreadCallbackBridge(QObject):
    # Ensures signals emitted from non-Qt background threads (e.g. Win32 hotkey thread) execute on the main Qt GUI thread
    def __init__(self, callback: Any, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._callback = callback

    def invoke(self) -> None:
        self._callback()


class _ExtensionUISoundFilter(QObject):
    # Plays ui_pop.wav automatically whenever any extension opens a top-level UI window or dialog
    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._last_pop_ts: float = 0.0

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and not event.spontaneous():
            if isinstance(watched, QWidget) and watched.isWindow():
                mod_name: str = str(getattr(type(watched), "__module__", "") or "")
                if mod_name.startswith("extensions.") or mod_name.startswith("ext_"):
                    now: float = time.monotonic()
                    if (now - self._last_pop_ts) >= 0.12:
                        self._last_pop_ts = now
                        theme_manager.play_sound("ui_pop")
        return super().eventFilter(watched, event)


class EthoraxApplication:
    def __init__(self) -> None:
        # Guard against re-entrant exit or restart triggers
        self._is_exiting: bool = False
        self._is_restarting: bool = False
        self._restart_as_admin: bool = False
        self._exiting_window: Optional[ExitingOverlayWindow] = None

        # Create or retrieve the QApplication instance
        self.app: QApplication = QApplication.instance() or QApplication(sys.argv)
        self.app.setApplicationName("Ethorax")
        self.app.setApplicationDisplayName("Ethorax AI Command Overlay")
        self.app.setWindowIcon(load_ethorax_icon())
        self.app.setQuitOnLastWindowClosed(False)

        # Play ui_pop.wav automatically when any extension opens a UI window
        self._ext_ui_sound_filter: _ExtensionUISoundFilter = _ExtensionUISoundFilter(self.app)
        self.app.installEventFilter(self._ext_ui_sound_filter)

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

        # Connect 3-stage global hotkey cycle via main-thread QObject bridge (QueuedConnection)
        self._hotkey_bridge: _MainThreadCallbackBridge = _MainThreadCallbackBridge(
            self.handle_global_hotkey_cycle,
            parent=self.app,
        )
        self.hotkey_engine.hotkey_triggered.connect(
            self._hotkey_bridge.invoke,
            Qt.ConnectionType.QueuedConnection,
        )

        # Connect Prompt Overlay signals
        prompt_overlay.zero_arg_tool_triggered.connect(self._on_prompt_overlay_zero_arg_tool)
        prompt_overlay.freeform_prompt_handoff.connect(self._on_prompt_overlay_freeform_handoff)
        prompt_overlay.switch_to_chat_requested.connect(self.summon_chat_directly)

        # Connect low-CPU extension watcher signal
        extension_watcher.changes_detected.connect(self._on_extension_files_changed)

        # Connect incoming peer-to-peer mesh notifications
        mesh_manager.incoming_notification.connect(self._on_mesh_incoming_notification)

        # Connect SearXNG auto-discovery approval prompt & status updates
        searxng_manager.approval_requested.connect(self._on_searxng_approval_requested)
        searxng_manager.status_changed.connect(self._on_searxng_status_changed)

        # Subscribe to live settings reload for hotkey updates
        settings_notifier.all_settings_reloaded.connect(self._on_settings_updated)

    def handle_global_hotkey_cycle(self) -> None:
        # 3-stage hotkey cycle:
        # 1st press (from desktop) -> Prompt Overlay + warm up both models (10m)
        # 2nd press (while Prompt Overlay is open) -> Close Prompt Overlay & open 3-Pane Chat GUI
        # 3rd press (while Chat GUI is open) -> Close Chat GUI back to desktop
        if self._is_exiting:
            return

        if self.overlay.isVisible():
            self.overlay.hide()
            logger.debug("Hotkey 3rd stage: Chat GUI hidden back to desktop.")
            return

        if prompt_overlay.is_visible():
            prompt_overlay.hide_current()
            self.overlay.summon_overlay()
            logger.debug("Hotkey 2nd stage: Switched from Prompt Overlay to 3-Pane Chat GUI.")
            return

        # 1st stage: summon Prompt Overlay without loading Chat models.
        prompt_overlay.show_standard_launcher()
        logger.debug(
            "Hotkey 1st stage: Prompt Overlay summoned; "
            "Chat model loading remains deferred."
        )

    def summon_chat_directly(self) -> None:
        # Summons the 3-Pane Chat GUI directly on the monitor containing the mouse cursor
        if self._is_exiting:
            return
        if prompt_overlay.is_visible():
            prompt_overlay.hide_current()
        self.overlay.summon_overlay()

    def _on_prompt_overlay_zero_arg_tool(self, tool_name: str) -> None:
        # Executes a zero-argument tool directly from Prompt Overlay without invoking LLM
        logger.info(f"Prompt Overlay executing zero-argument tool: '{tool_name}'")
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
        if action == "restart_app_with_admin" or tool_name == "restart_app_with_admin":
            self.restart_app(as_admin=True)
            return
        if action == "restart_app_with_admin" or tool_name == "restart_app_with_admin":
            self.restart_app(as_admin=True)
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
            logger.error(f"Prompt Overlay tool '{tool_name}' failed: {err_msg}")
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
            logger.debug(f"Prompt Overlay tool '{tool_name}' completed: {raw_payload}")
            if tool_extractor.should_notify_on_complete(tool_name, default=True):
                notification_manager.notify(
                    title=f"Executed: {tool_name.replace('_', ' ')}",
                    message=str(raw_payload),
                    level="notify",
                )

    def _on_prompt_overlay_freeform_handoff(self, prompt_text: str) -> None:
        # Hands off unmatched freeform text from Prompt Overlay to Chat GUI & runs with Main LLM
        logger.info(f"Prompt Overlay handing off freeform prompt to Chat GUI: '{prompt_text}'")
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

    def _on_searxng_approval_requested(self, candidate: Any) -> None:
        # Prompts the user via Prompt Overlay Yes/No dialog when a valid SearXNG instance is discovered
        url: str = str(getattr(candidate, "base_url", getattr(candidate, "url", ""))).strip()
        instance_name: str = str(getattr(candidate, "instance_name", "SearXNG")).strip()
        is_local: bool = bool(getattr(candidate, "is_local", getattr(candidate, "is_localhost", False)))
        scope_tag: str = "Localhost" if is_local else "LAN"
        peer_info: str = (
            candidate.peer_summary()
            if hasattr(candidate, "peer_summary")
            else "Host status unknown"
        )
        question_text: str = (
            f"Allow SearXNG online search ({instance_name})?\n"
            f"{url} [{scope_tag}] — {peer_info}"
        )

        def _handle_decision(answer: str) -> None:
            clean_ans: str = str(answer or "").strip().lower()
            approved: bool = clean_ans in ("yes", "y", "allow", "true", "1")
            searxng_manager.apply_user_decision(candidate, allowed=approved)
            if approved:
                notification_manager.notify(
                    title="SearXNG Online Search Enabled",
                    message=f"Connected to {url} ({peer_info}). Web search & Deep Research are now active.",
                    level="notify",
                )
            else:
                notification_manager.notify(
                    title="SearXNG Declined",
                    message=f"Online search via {url} was declined. You can change this anytime in Settings.",
                    level="notify",
                )

        logger.info(f"Prompting user in Prompt Overlay for SearXNG approval: {url} ({peer_info})")
        prompt_overlay.enqueue_dialog(
            question=question_text,
            options=["Yes", "No"],
            callback=_handle_decision,
            placeholder="Type Yes to allow SearXNG or No to decline...",
        )

    def _on_searxng_status_changed(self, available: bool, active_url: str) -> None:
        # Synchronizes Chat GUI tools list and Deep Research toggle when SearXNG state changes
        logger.debug(f"SearXNG status changed: available={available}, url='{active_url}'")
        if hasattr(self.overlay, "on_searxng_status_changed"):
            self.overlay.on_searxng_status_changed(available, active_url)

    def open_settings(self) -> None:
        # Opens non-modal settings window without starting a nested Qt event loop
        existing: Optional[SettingsDialog] = getattr(self, "_settings_dialog", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.showNormal()
                    existing.raise_()
                    existing.activateWindow()
                    return
            except RuntimeError:
                self._settings_dialog = None
        dlg: SettingsDialog = SettingsDialog()
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dlg.settings_saved.connect(self._on_settings_updated)
        dlg.destroyed.connect(lambda _obj=None: setattr(self, "_settings_dialog", None))
        self._settings_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_settings_updated(self) -> None:
        # Reloads configuration and refreshes hotkey & mesh state if modified
        self.settings = load_settings()
        new_hotkey: str = str(self.settings.get("global_hotkey", "Alt+Space"))
        if new_hotkey != self.hotkey_engine.hotkey_str:
            self.hotkey_engine.stop()
            self.hotkey_engine = GlobalHotkeyEngine(hotkey_str=new_hotkey)
            self.hotkey_engine.hotkey_triggered.connect(
                self._hotkey_bridge.invoke,
                Qt.ConnectionType.QueuedConnection,
            )
            self.hotkey_engine.start()
            logger.info(f"Hotkey engine restarted with '{new_hotkey}'")

        mesh_enabled: bool = bool(self.settings.get("mesh_enabled", True))
        if mesh_enabled and not mesh_manager.is_running():
            mesh_manager.start()
        elif not mesh_enabled and mesh_manager.is_running():
            mesh_manager.stop()

    @staticmethod
    def _is_ollama_model_installed(model_name: str, installed_models: List[str]) -> bool:
        # Checks whether a configured Ollama model tag is present among installed /api/tags entries
        target: str = str(model_name or "").strip().lower()
        if not target:
            return False
        normalized_installed: set[str] = {str(m or "").strip().lower() for m in installed_models if str(m or "").strip()}
        if target in normalized_installed:
            return True
        if ":" not in target and f"{target}:latest" in normalized_installed:
            return True
        if target.endswith(":latest") and target[:-7] in normalized_installed:
            return True
        return False

    def _pull_ollama_model_headless(self, model_name: str, role_label: str) -> None:
        # Runs 'ollama pull <model_name>' headlessly in a background thread with start/completion notifications
        target: str = str(model_name or "").strip()
        if not target:
            return

        logger.info(f"[OllamaCheck] Starting headless install for {role_label}: ollama pull {target}")
        notification_manager.notify(
            title=f"Installing {role_label}",
            message=f"Downloading '{target}' via Ollama in background...",
            level="notify",
            duration_ms=6000,
        )

        def _pull_worker() -> None:
            cmd: List[str] = ["ollama", "pull", target]
            kwargs: Dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            }
            if sys.platform == "win32":
                # CREATE_NO_WINDOW prevents any visible cmd/console window from popping up
                kwargs["creationflags"] = 0x08000000

            try:
                proc = subprocess.Popen(cmd, **kwargs)
                stdout_text, stderr_text = proc.communicate()
                if proc.returncode == 0:
                    logger.info(f"[OllamaCheck] Successfully pulled Ollama model '{target}' for {role_label}.")
                    notification_manager.notify(
                        title=f"{role_label} Installed",
                        message=f"Successfully installed '{target}' in Ollama.",
                        level="notify",
                        duration_ms=6000,
                    )
                    QTimer.singleShot(250, self.overlay, self.overlay._fetch_available_ollama_models)
                else:
                    err_detail: str = (stderr_text or stdout_text or f"exit code {proc.returncode}").strip()
                    err_short: str = err_detail.splitlines()[-1][:180] if err_detail else f"exit code {proc.returncode}"
                    logger.error(f"[OllamaCheck] Failed to pull '{target}' (rc={proc.returncode}): {err_detail}")
                    notification_manager.notify(
                        title=f"Failed to Install {target}",
                        message=f"ollama pull {target} failed: {err_short}",
                        level="error",
                        duration_ms=8000,
                    )
            except FileNotFoundError:
                err_msg: str = "The 'ollama' CLI was not found on PATH. Install Ollama or pull models manually."
                logger.error(f"[OllamaCheck] {err_msg}")
                notification_manager.notify(
                    title="Ollama CLI Not Found",
                    message=err_msg,
                    level="error",
                    duration_ms=8000,
                )
            except Exception as exc:
                logger.error(f"[OllamaCheck] Unexpected error pulling '{target}': {exc}", exc_info=True)
                notification_manager.notify(
                    title=f"Ollama Pull Error ({target})",
                    message=str(exc),
                    level="error",
                    duration_ms=8000,
                )

        threading.Thread(
            target=_pull_worker,
            name=f"Ethorax-OllamaPull-{target}",
            daemon=True,
        ).start()

    def _enqueue_missing_model_prompt(
        self,
        setting_key: str,
        role_label: str,
        configured_model: str,
        default_model: str,
        installed_models: List[str],
    ) -> None:
        # Prompts the user in Prompt Overlay to install the model headlessly, pick an installed model, or Esc for blank
        pull_target: str = configured_model or default_model
        install_choice: str = f"Install {pull_target}"
        options: List[str] = [install_choice]
        for mod_name in installed_models:
            clean_mod: str = str(mod_name or "").strip()
            if clean_mod and clean_mod not in options:
                options.append(clean_mod)

        if not configured_model:
            question_text: str = (
                f"{role_label} is blank.\n"
                f"Pick '{install_choice}', type/select an installed model, or press Esc to leave blank:"
            )
        else:
            question_text = (
                f"{role_label} '{configured_model}' is not installed in Ollama.\n"
                f"Pick '{install_choice}', type/select an installed model, or press Esc to leave blank:"
            )

        def _handle_selection(answer: str) -> None:
            clean_ans: str = str(answer or "").strip()
            if not clean_ans:
                _handle_leave_blank()
                return

            lower_ans: str = clean_ans.lower()
            if lower_ans == install_choice.lower() or lower_ans == "install" or lower_ans.startswith("install "):
                chosen_to_pull: str = pull_target
                if lower_ans.startswith("install ") and len(clean_ans) > 8:
                    chosen_to_pull = clean_ans[8:].strip() or pull_target
                update_setting(setting_key, chosen_to_pull)
                self._pull_ollama_model_headless(chosen_to_pull, role_label)
                return

            # User selected or typed an existing Ollama model name
            update_setting(setting_key, clean_ans)
            logger.info(f"[OllamaCheck] Updated {setting_key} ({role_label}) -> '{clean_ans}'")
            notification_manager.notify(
                title=f"{role_label} Updated",
                message=f"{role_label} is now set to '{clean_ans}'.",
                level="notify",
                duration_ms=5000,
            )

        def _handle_leave_blank() -> None:
            update_setting(setting_key, "")
            logger.info(f"[OllamaCheck] User dismissed prompt (Esc); left {setting_key} ({role_label}) blank.")
            notification_manager.notify(
                title=f"{role_label} Left Blank",
                message=f"{role_label} has been set to blank. You can configure it anytime in Settings.",
                level="warning",
                duration_ms=5000,
            )

        logger.info(
            f"[OllamaCheck] Queueing Prompt Overlay dialog for {role_label} "
            f"(configured='{configured_model}', default='{default_model}', available={len(installed_models)})"
        )
        prompt_overlay.enqueue_dialog(
            question=question_text,
            options=options,
            callback=_handle_selection,
            on_dismiss_callback=_handle_leave_blank,
            show_all_on_empty=True,
            placeholder="Select 'Install ...', pick an installed model (Tab), or Esc for blank...",
        )

    def _run_startup_health_check(self) -> None:
        # Pings Ollama daemon non-blocking and verifies the 4 core models (Main LLM, SLM, Tool Filtering, VLM)
        self.settings = load_settings()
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
                    duration_ms=6000,
                )
                return

            from core.settings import (
                get_configured_main_model,
                get_configured_slm_model,
                get_configured_tool_filter_model,
                get_configured_vlm_model,
            )

            latest_settings: Dict[str, Any] = load_settings()
            logger.info(f"Connected to Ollama! Installed models ({len(installed_models)}): {installed_models}")

            required_slots: List[Tuple[str, str, str, str]] = [
                ("main_model", "Main LLM", get_configured_main_model(latest_settings), "qwen3:8b"),
                ("slm_model", "SLM", get_configured_slm_model(latest_settings), "phi4-mini:latest"),
                ("tool_filter_model", "Tool Filtering Model", get_configured_tool_filter_model(latest_settings), "allenporter/xlam:1b"),
                ("vlm_model", "Vision Model (VLM)", get_configured_vlm_model(latest_settings), "moondream:latest"),
            ]

            for setting_key, role_label, configured_val, default_val in required_slots:
                is_blank: bool = not bool(configured_val)
                is_missing: bool = bool(configured_val) and not self._is_ollama_model_installed(
                    configured_val, installed_models
                )
                if is_blank or is_missing:
                    logger.warning(
                        f"[OllamaCheck] Model check failed for {role_label} ({setting_key}): "
                        f"configured='{configured_val}', blank={is_blank}, missing={is_missing}"
                    )
                    self._enqueue_missing_model_prompt(
                        setting_key=setting_key,
                        role_label=role_label,
                        configured_model=configured_val,
                        default_model=default_val,
                        installed_models=installed_models,
                    )

        self.health_worker.health_checked.connect(_on_health_result)
        self.health_worker.start()
        
    def _auto_detect_address_if_blank(self) -> None:
        # Populates settings['address'] from public IP geolocation in the background if currently blank
        if get_configured_address(self.settings):
            return

        def _worker() -> None:
            detected: str = detect_address_from_ip(timeout=6.0)
            if not detected:
                logger.debug("Startup IP address auto-detection returned no location.")
                return
            latest_settings: Dict[str, Any] = load_settings()
            if not get_configured_address(latest_settings):
                ok, msg = update_setting("address", detected)
                logger.info(f"Startup auto-populated address setting: ok={ok} ({msg})")

        threading.Thread(
            target=_worker,
            name="Ethorax-IPAddressDetect",
            daemon=True,
        ).start()

    def start(self) -> int:
        # Starts background engines, activates extensions, starts watcher & mesh, and enters Qt loop
        logger.info("Starting Ethorax application lifecycle...")

        # Auto-detect approximate address from IP in background when settings['address'] is blank
        self._auto_detect_address_if_blank()

        # Activate all enabled extensions on startup
        self.splash.set_status("Activating enabled extensions (on_active)...")
        extension_manager.activate_all_enabled_extensions()

        # Start super low-CPU OS-event watcher for extensions/
        self.splash.set_status("Starting low-CPU extension watcher...")
        extension_watcher.start()

        # Start Long-Term Memory Engine (Tier 1 RAM index) and zero-CPU Task & Automation Engine
        self.splash.set_status("Initializing Memory & Task Automation engines...")
        memory_engine.start()
        task_engine.start()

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

        # Schedule non-blocking dependency audit, Ollama 4-model check, and SearXNG discovery
        QTimer.singleShot(splash_duration_ms + 50, check_and_notify_startup_dependencies)
        QTimer.singleShot(splash_duration_ms + 150, self._run_startup_health_check)
        QTimer.singleShot(splash_duration_ms + 550, searxng_manager.start_background_scan)

        logger.info(
            f"Ethorax is running. Press {self.settings.get('global_hotkey', 'Alt+Space')} "
            "once for Prompt Overlay, twice for AI Chat Overlay."
        )
        return self.app.exec()

    def _flush_logs(self) -> None:
        try:
            import logging
            for h in list(logging.getLogger().handlers) + list(getattr(logger, "handlers", [])):
                try:
                    h.flush()
                except Exception:
                    pass
            logging.shutdown()
        except Exception:
            pass

    def _resolve_restart_executable(self) -> str:
        logger.debug(f"[RestartDiag] sys.executable={sys.executable!r}, platform={sys.platform!r}, BASE_DIR={str(BASE_DIR)!r}")
        if sys.platform == "win32":
            venv_pyw: Path = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
            if venv_pyw.is_file():
                logger.info(f"[RestartDiag] Using venv pythonw: {venv_pyw}")
                return str(Path(".venv") / "Scripts" / "pythonw.exe")
            exe_path: Path = Path(sys.executable)
            if exe_path.name.lower() == "python.exe":
                pythonw_candidate: Path = exe_path.with_name("pythonw.exe")
                if pythonw_candidate.is_file():
                    logger.info(f"[RestartDiag] Using sibling pythonw: {pythonw_candidate}")
                    return str(pythonw_candidate)
            logger.info(f"[RestartDiag] Falling back to sys.executable: {exe_path}")
            return str(exe_path)
        venv_py: Path = BASE_DIR / ".venv" / "bin" / "python"
        if venv_py.is_file():
            logger.info(f"[RestartDiag] Using Linux venv python: {venv_py}")
            return str(Path(".venv") / "bin" / "python")
        logger.info(f"[RestartDiag] Using Linux sys.executable: {sys.executable}")
        return str(Path(sys.executable))

    def _launch_elevated_windows_process(self, python_exe: str, script_path: str, args: list[str], work_dir: str) -> None:
        import ctypes

        quoted_args: list[str] = [f'"{script_path}"'] + [
            arg if (" " not in arg and '"' not in arg) else f'"{arg.replace(chr(34), chr(92) + chr(34))}"'
            for arg in args
        ]
        params_str: str = " ".join(quoted_args)
        logger.info(
            f"[RestartDiag] Launching elevated Windows process via ShellExecuteW('runas'): "
            f"file={python_exe!r}, params={params_str!r}, cwd={work_dir!r}"
        )
        rc: int = int(
            ctypes.windll.shell32.ShellExecuteW(
                None,
                "runas",
                python_exe,
                params_str,
                work_dir,
                1,
            )
        )
        logger.info(f"[RestartDiag] ShellExecuteW('runas') returned status code={rc}")
        if rc <= 32:
            raise OSError(f"ShellExecuteW('runas') failed with code {rc}")

    def _launch_restarted_process(self, as_admin: bool | None = None) -> None:
        elevated: bool = bool(self._restart_as_admin if as_admin is None else as_admin)
        os.chdir(str(BASE_DIR))
        rel_entry: str = str(Path("core") / "app.py")
        abs_entry: Path = BASE_DIR / rel_entry
        python_bin: str = self._resolve_restart_executable()
        current_pid: int = os.getpid()
        logger.info(
            f"[RestartDiag] _launch_restarted_process start: pid={current_pid}, elevated={elevated}, cwd={os.getcwd()!r}, "
            f"python_bin={python_bin!r} (abs={os.path.abspath(python_bin)!r}, exists={os.path.exists(python_bin)}), "
            f"rel_entry={rel_entry!r} (exists={abs_entry.is_file()})"
        )
        self._flush_logs()

        if sys.platform != "win32":
            if elevated:
                logger.warning("[RestartDiag] restart_app_with_admin requested on non-Windows platform; falling back to standard restart.")
            exec_args: list[str] = [python_bin, rel_entry]
            logger.info(f"[RestartDiag] Executing os.execv restart: {exec_args}")
            os.execv(python_bin, exec_args)

        if elevated:
            try:
                self._launch_elevated_windows_process(
                    python_exe=os.path.abspath(python_bin),
                    script_path=str(abs_entry),
                    args=["--wait-pid", str(current_pid)],
                    work_dir=str(BASE_DIR),
                )
            except Exception as admin_exc:
                logger.error(f"[RestartDiag] Elevated Windows restart failed: {admin_exc}", exc_info=True)
                theme_manager.play_sound("error")
                notification_manager.notify(
                    title="Admin Restart Failed",
                    message=str(admin_exc),
                    level="error",
                )
            finally:
                self._flush_logs()
            return

        self._launch_standard_windows_restart(python_bin=python_bin, rel_entry=rel_entry, current_pid=current_pid)

    def _launch_standard_windows_restart(self, python_bin: str, rel_entry: str, current_pid: int) -> None:
        # Uses relative paths anchored at BASE_DIR: os.execv on Linux, detached pythonw on Windows.
        os.chdir(str(BASE_DIR))
        rel_entry: str = str(Path("core") / "app.py")
        abs_entry: Path = BASE_DIR / rel_entry
        python_bin: str = self._resolve_restart_executable()
        current_pid: int = os.getpid()
        logger.info(
            f"[RestartDiag] _launch_restarted_process start: pid={current_pid}, cwd={os.getcwd()!r}, "
            f"python_bin={python_bin!r} (abs={os.path.abspath(python_bin)!r}, exists={os.path.exists(python_bin)}), "
            f"rel_entry={rel_entry!r} (exists={abs_entry.is_file()})"
        )
        self._flush_logs()

        if sys.platform != "win32":
            exec_args: List[str] = [python_bin, rel_entry]
            logger.info(f"[RestartDiag] Executing os.execv restart: {exec_args}")
            os.execv(python_bin, exec_args)

        cmd_args: List[str] = [python_bin, rel_entry, "--wait-pid", str(current_pid)]
        err_log_path: Path = Path("userdata") / "logs" / "restart_error.log"
        err_log_path.parent.mkdir(parents=True, exist_ok=True)
        err_handle = None
        try:
            err_handle = open(err_log_path, "w", encoding="utf-8")
            logger.info(f"[RestartDiag] Calling subprocess.Popen with args={cmd_args}, creationflags=CREATE_NEW_PROCESS_GROUP")
            proc = subprocess.Popen(
                cmd_args,
                cwd=".",
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err_handle,
                close_fds=True,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            logger.info(f"[RestartDiag] Spawned replacement Windows process: child_pid={proc.pid}, poll={proc.poll()}")
        except Exception as e:
            logger.error(f"[RestartDiag] Failed to respawn Ethorax during restart: {e}", exc_info=True)
        finally:
            if err_handle is not None:
                try:
                    err_handle.close()
                except Exception:
                    pass
            try:
                if err_log_path.is_file():
                    err_content: str = err_log_path.read_text(encoding="utf-8", errors="replace").strip()
                    if err_content:
                        logger.error(f"[RestartDiag] restart_error.log captured stderr:\n{err_content}")
                    else:
                        logger.debug("[RestartDiag] restart_error.log is empty (no immediate child stderr).")
            except Exception as read_exc:
                logger.debug(f"[RestartDiag] Could not read restart_error.log: {read_exc}")
            self._flush_logs()

    def restart_app(self, as_admin: bool = False) -> None:
        # Cleanly shuts down all services and launches a fresh instance (optionally elevated on Windows)
        logger.info(
            f"[RestartDiag] restart_app() invoked: pid={os.getpid()}, as_admin={as_admin}, "
            f"_is_exiting={self._is_exiting}, _is_restarting={self._is_restarting}"
        )
        self.quit_app(restart=True, as_admin=as_admin)

    def quit_app(self, restart: bool = False, as_admin: bool = False) -> None:
        shutdown_budget_seconds: float = 6.0
        watchdog_seconds: float = 8.0

        # Preserve existing re-entrant exit/restart behavior.
        if self._is_exiting:
            return

        self._is_exiting = True
        self._is_restarting = bool(restart)
        self._restart_as_admin = bool(restart and as_admin)

        if restart and as_admin:
            action_label: str = "Restarting Ethorax as Admin..."
        elif restart:
            action_label = "Restarting Ethorax..."
        else:
            action_label = "Exiting Ethorax..."

        logger.info(action_label)

        exiting_win: ExitingOverlayWindow = ExitingOverlayWindow(
            title=action_label,
            subtitle="Stopping global hotkey & overlays...",
        )
        self._exiting_window = exiting_win
        exiting_win.show_exiting()

        shutdown_start: float = time.monotonic()
        shutdown_deadline: float = (
            shutdown_start + shutdown_budget_seconds
        )

        # The watchdog and normal finalizer must never both launch a restart.
        exit_claim_lock = threading.Lock()
        exit_claimed = False

        def _claim_exit_owner(owner: str) -> bool:
            nonlocal exit_claimed

            with exit_claim_lock:
                if exit_claimed:
                    logger.warning(
                        f"[ShutdownDiag] Exit ownership already claimed; "
                        f"{owner} will not launch another process."
                    )
                    return False

                exit_claimed = True
                logger.info(
                    f"[ShutdownDiag] Exit ownership claimed by {owner}."
                )
                return True

        def _remaining_shutdown_ms() -> int:
            remaining = shutdown_deadline - time.monotonic()
            return max(0, int(remaining * 1000))

        def _log_budget(stage: str) -> None:
            elapsed_ms = (time.monotonic() - shutdown_start) * 1000
            remaining_ms = _remaining_shutdown_ms()

            logger.info(
                f"[ShutdownDiag] {stage}: "
                f"elapsed={elapsed_ms:.0f}ms, "
                f"remaining={remaining_ms}ms."
            )

        def _force_process_terminate() -> None:
            logger.warning(
                f"[ShutdownDiag] WATCHDOG fired: "
                f"elapsed={(time.monotonic() - shutdown_start) * 1000:.0f}ms, "
                f"restart={restart}, pid={os.getpid()}."
            )

            # Ownership prevents duplicate restart launches, but must
            # never prevent the watchdog from enforcing process termination.
            watchdog_owns_exit = _claim_exit_owner("watchdog")

            if watchdog_owns_exit and restart:
                try:
                    self._launch_restarted_process(
                        as_admin=as_admin
                    )
                except Exception as wd_exc:
                    logger.error(
                        "[ShutdownDiag] Watchdog restart launch failed: "
                        f"{wd_exc}",
                        exc_info=True,
                    )
            elif not watchdog_owns_exit:
                logger.warning(
                    "[ShutdownDiag] Normal finalizer already owns exit; "
                    "watchdog will terminate without launching another process."
                )

            try:
                self._flush_logs()
            finally:
                os._exit(0)

        watchdog_timer: threading.Timer = threading.Timer(
            watchdog_seconds,
            _force_process_terminate,
        )
        watchdog_timer.daemon = True
        watchdog_timer.start()

        def _run_shutdown_step(
            name: str,
            callback: Any,
            *,
            allow_after_deadline: bool = False,
        ) -> bool:
            remaining_ms = _remaining_shutdown_ms()

            if remaining_ms <= 0 and not allow_after_deadline:
                logger.warning(
                    f"[ShutdownDiag] SKIPPED {name}: "
                    "application shutdown deadline exhausted."
                )
                return False

            started = time.monotonic()

            logger.info(
                f"[ShutdownDiag] START {name}: "
                f"remaining={remaining_ms}ms."
            )

            try:
                callback()
            except Exception as exc:
                logger.error(
                    f"[ShutdownDiag] FAILED {name}: {exc}",
                    exc_info=True,
                )
                return False

            elapsed_ms = (time.monotonic() - started) * 1000

            logger.info(
                f"[ShutdownDiag] COMPLETE {name}: "
                f"elapsed={elapsed_ms:.0f}ms, "
                f"remaining={_remaining_shutdown_ms()}ms."
            )
            return True

        def _perform_shutdown() -> None:
            _log_budget("_perform_shutdown started")

            try:
                exiting_win.set_status("Stopping global hotkey...")
            except Exception:
                pass

            _run_shutdown_step(
                "hotkey_engine.stop",
                self.hotkey_engine.stop,
            )

            _run_shutdown_step(
                "prompt_overlay.hide",
                lambda: (
                    prompt_overlay.hide_current()
                    if prompt_overlay.is_visible()
                    else None
                ),
            )

            _run_shutdown_step(
                "tray_manager.hide",
                self.tray_manager.hide,
            )

            def _stop_overlay_workers() -> None:
                if not hasattr(
                    self.overlay,
                    "stop_all_running_workers",
                ):
                    logger.debug(
                        "[ShutdownDiag] Overlay worker shutdown "
                        "method is unavailable."
                    )
                    return

                remaining_ms = _remaining_shutdown_ms()

                if remaining_ms <= 0:
                    logger.warning(
                        "[ShutdownDiag] Overlay worker wait skipped: "
                        "no remaining budget."
                    )
                    return

                completed = self.overlay.stop_all_running_workers(
                    timeout_ms=remaining_ms
                )

                if completed is False:
                    logger.warning(
                        "[ShutdownDiag] Overlay workers remain active "
                        "after the shared shutdown deadline."
                    )

            _run_shutdown_step(
                "overlay.stop_all_running_workers",
                _stop_overlay_workers,
            )

            # Hide and schedule deletion even if worker waiting was skipped.
            _run_shutdown_step(
                "overlay.hide",
                self.overlay.hide,
                allow_after_deadline=True,
            )

            _run_shutdown_step(
                "overlay.deleteLater",
                self.overlay.deleteLater,
                allow_after_deadline=True,
            )

            try:
                exiting_win.set_status(
                    "Stopping extension file watcher..."
                )
            except Exception:
                pass

            _run_shutdown_step(
                "extension_watcher.stop",
                extension_watcher.stop,
            )

            try:
                exiting_win.set_status(
                    "Stopping Task & Automation engine..."
                )
            except Exception:
                pass

            _run_shutdown_step(
                "task_engine.stop",
                lambda: task_engine.stop(
                    timeout_ms=_remaining_shutdown_ms()
                ),
            )

            try:
                exiting_win.set_status(
                    "Shutting down Peer-to-Peer Mesh server..."
                )
            except Exception:
                pass

            _run_shutdown_step(
                "mesh_manager.stop",
                lambda: mesh_manager.stop(
                    timeout=max(
                        0.0,
                        _remaining_shutdown_ms() / 1000.0,
                    )
                ),
            )

            searxng_stop = getattr(
                searxng_manager,
                "stop",
                None,
            )
            if callable(searxng_stop):
                _run_shutdown_step(
                    "searxng_manager.stop",
                    lambda: searxng_stop(
                        timeout_ms=_remaining_shutdown_ms()
                    ),
                )
            else:
                logger.debug(
                    "[ShutdownDiag] SearXNG manager has no stop method."
                )

            try:
                exiting_win.set_status(
                    "Deactivating active extensions..."
                )
            except Exception:
                pass

            _run_shutdown_step(
                "extension_manager.deactivate_all_active_extensions",
                extension_manager.deactivate_all_active_extensions,
            )

            # Releasing the single-instance lock is mandatory even if
            # the optional shutdown budget has been exhausted.
            try:
                exiting_win.set_status(
                    "Releasing single-instance lock..."
                )
            except Exception:
                pass

            _run_shutdown_step(
                "instance_guard.release",
                self.instance_guard.release,
                allow_after_deadline=True,
            )

            _log_budget("_perform_shutdown finished")

            if restart:
                try:
                    exiting_win.set_status(
                        "Shutting down services before relaunch..."
                    )
                except Exception:
                    pass
            else:
                try:
                    exiting_win.set_status("Shutdown complete.")
                except Exception:
                    pass

            def _finalize_exit() -> None:
                logger.info(
                    f"[ShutdownDiag] _finalize_exit entered: "
                    f"elapsed={(time.monotonic() - shutdown_start) * 1000:.0f}ms, "
                    f"remaining={_remaining_shutdown_ms()}ms, "
                    f"restart={restart}."
                )

                if not _claim_exit_owner("normal finalizer"):
                    return

                watchdog_timer.cancel()

                try:
                    exiting_win.close_exiting()
                except Exception as close_exc:
                    logger.warning(
                        f"[ShutdownDiag] Exiting window close warning: "
                        f"{close_exc}"
                    )

                self._exiting_window = None

                try:
                    self.app.processEvents()
                except Exception as event_exc:
                    logger.warning(
                        f"[ShutdownDiag] processEvents warning: "
                        f"{event_exc}"
                    )

                try:
                    self.app.quit()
                except Exception as quit_exc:
                    logger.warning(
                        f"[ShutdownDiag] QApplication.quit warning: "
                        f"{quit_exc}"
                    )

                try:
                    self._flush_logs()
                except Exception:
                    pass

                if restart:
                    try:
                        self._launch_restarted_process(
                            as_admin=as_admin
                        )
                    except Exception as launch_exc:
                        logger.error(
                            "[ShutdownDiag] Normal restart launch failed: "
                            f"{launch_exc}",
                            exc_info=True,
                        )

                logger.info(
                    f"[ShutdownDiag] Calling os._exit(0) "
                    f"from pid={os.getpid()}."
                )

                try:
                    self._flush_logs()
                finally:
                    os._exit(0)

            logger.debug(
                "[ShutdownDiag] Scheduling normal finalizer in 100ms."
            )
            QTimer.singleShot(100, _finalize_exit)

        logger.info(
            f"[ShutdownDiag] Application shutdown budget: "
            f"{shutdown_budget_seconds:.1f}s; "
            f"watchdog: {watchdog_seconds:.1f}s."
        )

        logger.debug(
            "[ShutdownDiag] Scheduling _perform_shutdown in 60ms."
        )
        QTimer.singleShot(60, _perform_shutdown)


def _wait_for_previous_instance_exit(argv: List[str]) -> None:
    # When launched via restart_app, waits until the old Ethorax PID exits completely so locks/ports/logs are free
    if "--wait-pid" not in argv:
        return
    try:
        idx: int = argv.index("--wait-pid")
        old_pid: int = int(argv[idx + 1])
    except (ValueError, IndexError) as parse_exc:
        logger.warning(f"[RestartDiag] Invalid --wait-pid arguments in {argv}: {parse_exc}")
        return
    if old_pid <= 0 or old_pid == os.getpid():
        logger.debug(f"[RestartDiag] Skipping --wait-pid for old_pid={old_pid}, cur_pid={os.getpid()}")
        return

    logger.info(f"[RestartDiag] New process pid={os.getpid()} waiting for old_pid={old_pid} to exit...")
    if sys.platform == "win32":
        try:
            import ctypes
            SYNCHRONIZE: int = 0x00100000
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(SYNCHRONIZE, False, old_pid)
            if handle:
                logger.debug(f"[RestartDiag] Opened process handle for pid={old_pid}; waiting up to 6000ms...")
                try:
                    wait_res: int = int(kernel32.WaitForSingleObject(handle, 6000))
                    logger.info(f"[RestartDiag] WaitForSingleObject(pid={old_pid}) returned {wait_res} (0=signaled, 258=timeout)")
                finally:
                    kernel32.CloseHandle(handle)
            else:
                logger.debug(f"[RestartDiag] OpenProcess returned NULL for pid={old_pid} (already exited or access denied)")
        except Exception as win_exc:
            logger.warning(f"[RestartDiag] Windows wait-pid error for pid={old_pid}: {win_exc}")
    else:
        import time as _wait_time
        deadline: float = _wait_time.monotonic() + 6.0
        while _wait_time.monotonic() < deadline:
            try:
                os.kill(old_pid, 0)
                _wait_time.sleep(0.05)
            except ProcessLookupError:
                logger.info(f"[RestartDiag] Old process pid={old_pid} exited cleanly.")
                break
            except PermissionError:
                _wait_time.sleep(0.05)


def main() -> None:
    # Main entry point function
    _wait_for_previous_instance_exit(sys.argv[1:])
    ethorax = EthoraxApplication()
    sys.exit(ethorax.start())


if __name__ == "__main__":
    main()
