from __future__ import annotations
import getpass
import json
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import QObject, Signal
from core.logger import logger, refresh_logger_level


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent.parent

# Path to the immutable constants definition
CONSTANTS_PATH: Path = BASE_DIR / "core" / "constants.json"

# Path to the user dynamic settings file
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Official SVG logo and wordmark paths (resolved without importing QtWidgets)
ETHORAX_LOGO_PATH: Path = BASE_DIR / "core" / "source" / "ethorax_logo.svg"
BRAND_WORDMARK_PATH: Path = BASE_DIR / "core" / "source" / "ethorax_wordmark_logo.svg"


class SettingsChangeNotifier(QObject):
    # Broadcasts whenever any setting is updated via LLM tool or Settings UI
    setting_changed: Signal = Signal(str, object)
    all_settings_reloaded: Signal = Signal()


# Global singleton notifier for live UI & logger synchronization
settings_notifier: SettingsChangeNotifier = SettingsChangeNotifier()


def get_os_username() -> str:
    # Returns the OS current user's username
    try:
        user: str = getpass.getuser().strip()
        return user if user else "User"
    except Exception:
        return "User"


def get_app_metadata() -> Dict[str, Any]:
    # Reads application metadata (name, version, developer) from constants.json
    if CONSTANTS_PATH.is_file():
        try:
            with open(CONSTANTS_PATH, "r", encoding="utf-8") as file_handle:
                data: Dict[str, Any] = json.load(file_handle)
                return dict(data.get("application", {}))
        except Exception as exc:
            logger.warning(f"Failed to read app metadata: {exc}")
    return {
        "name": "Ethorax",
        "version": "1.0.0",
        "developer": "Zigatronz",
        "description": "Low-overhead desktop productivity framework and AI command overlay launcher",
        "motto": "At your service. Zero-overhead intelligence at the speed of thought.",
    }


def get_default_settings() -> Dict[str, Any]:
    # Reads fallback default settings from constants.json
    os_user: str = get_os_username()
    fallback: Dict[str, Any] = {
        "username": os_user,
        "address": "",
        "ollama_host": "127.0.0.1",
        "ollama_port": 11434,
        "main_model": "qwen3:8b",
        "slm_model": "phi4-mini:latest",
        "tool_filter_model": "",
        "vlm_model": "moondream:latest",
        "slm_debounce_ms": 150,
        "tool_prune_interval": 3,
        "react_max_steps": 6,
        "global_hotkey": "Alt+Space",
        "shortcut_new_session": "Ctrl+N",
        "shortcut_next_session": "Ctrl+Tab",
        "shortcut_prev_session": "Ctrl+Shift+Tab",
        "start_with_os": False,
        "log_level": "DEBUG",
        "new_chat_on_open": False,
        "theme": "ethorax",
        "prompt_overlay_max_suggestions": 5,
        "startup_splash_duration_ms": 1000,
        "notification_style": "ethorax",
        "notification_sound_enabled": True,
        "chat_win_width": 1180,
        "chat_win_height": 700,
        "chat_win_offset_x": -1,
        "chat_win_offset_y": -1,
        "chat_main_splitter_sizes": [230, 690, 260],
        "chat_right_splitter_sizes": [260, 260],
        "enabled_extensions": ["datetime", "cookiejar", "discord_bot", "weather"],
        "custom_categories": ["entertainment", "utility", "productivity", "system"],
        "mesh_enabled": True,
        "mesh_discovery_enabled": True,
        "mesh_node_id": "",
        "mesh_node_name": socket.gethostname() if hasattr(socket, "gethostname") else "Ethorax-Node",
        "mesh_allowed_tools": ["*"],
        "searxng_enabled": False,
        "searxng_url": "",
        "searxng_approved_urls": [],
        "searxng_denied_urls": [],
        "deep_research_max_iterations": 3,
        "deep_research_queries_per_round": 3,
        "deep_research_search_results_per_query": 5,
        "deep_research_urls_per_round": 3,
        "deep_research_max_page_chars": 7500,
        "deep_research_page_timeout_sec": 15,
        "deep_research_num_ctx": 8192,
        "deep_research_planner_temp": 0.1,
        "deep_research_report_temp": 0.25,
        "deep_research_model_mode": "main_llm",
        "notification_sound_volume": 80,
        "hidden_tool_save_memory": True,
        "hidden_tool_ask_user_clarification": True,
        "thinking_effort_default": "low",
        "thinking_num_ctx": 4096,
        "thinking_searxng_max_queries": 3,
        "thinking_high_max_iterations": 4,
        "thinking_xhigh_max_search_loops": 4,
        "thinking_xhigh_max_cycles": 10,
        "mesh_rpc_timeout_sec": 600,
        "workspace_max_retries": 3,
        "workspace_max_searxng_queries": 2,
    }
    if not CONSTANTS_PATH.is_file():
        return fallback
    try:
        with open(CONSTANTS_PATH, "r", encoding="utf-8") as file_handle:
            data: Dict[str, Any] = json.load(file_handle)
            defaults: Dict[str, Any] = dict(data.get("default_settings", {}))
            if not str(defaults.get("username", "")).strip():
                defaults["username"] = os_user
            defaults.setdefault("enabled_extensions", ["datetime", "cookiejar", "discord_bot", "weather"])
            defaults.setdefault(
                "custom_categories",
                list(data.get("extension_categories", ["entertainment", "utility", "productivity", "system"])),
            )
            return {**fallback, **defaults}
    except Exception as exc:
        logger.error(f"Failed to read default constants: {exc}")
        return fallback


def load_settings() -> Dict[str, Any]:
    # Loads settings from disk with fallback to default constants
    defaults: Dict[str, Any] = get_default_settings()
    if not SETTINGS_PATH.is_file():
        save_settings(defaults)
        return defaults
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
            loaded: Dict[str, Any] = json.load(file_handle)
            merged: Dict[str, Any] = {**defaults, **loaded}
            if not str(merged.get("username", "")).strip():
                merged["username"] = get_os_username()
            return merged
    except Exception as exc:
        logger.error(f"Error loading settings file: {exc}. Reverting to defaults.")
        return defaults


def get_configured_main_model(settings: Optional[Dict[str, Any]] = None) -> str:
    # Dynamically resolves the user's selected main LLM model (preserves explicit blank if user cleared it)
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    if "main_model" in active_settings:
        return str(active_settings.get("main_model", "")).strip()
    return str(get_default_settings().get("main_model", "qwen3:8b")).strip()


def get_configured_slm_model(settings: Optional[Dict[str, Any]] = None) -> str:
    # Dynamically resolves the user's selected general SLM model (default phi4-mini:latest; preserves explicit blank)
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    if "slm_model" in active_settings:
        return str(active_settings.get("slm_model", "")).strip()
    return str(get_default_settings().get("slm_model", "phi4-mini:latest")).strip()


def get_configured_tool_filter_model(settings: Optional[Dict[str, Any]] = None) -> str:
    # Dynamically resolves the model dedicated to Tool Filtering (default allenporter/xlam:1b; preserves explicit blank)
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    if "tool_filter_model" in active_settings:
        return str(active_settings.get("tool_filter_model", "")).strip()
    return str(get_default_settings().get("tool_filter_model", "")).strip()


def get_configured_vlm_model(settings: Optional[Dict[str, Any]] = None) -> str:
    # Returns the user-configured Vision Language Model (default moondream:latest; empty string disables VLM)
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    if "vlm_model" in active_settings:
        return str(active_settings.get("vlm_model", "")).strip()
    return str(get_default_settings().get("vlm_model", "moondream:latest")).strip()


def get_ollama_base_url(settings: Optional[Dict[str, Any]] = None) -> str:
    # Builds the base Ollama HTTP endpoint URL from host and port settings
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    host: str = str(active_settings.get("ollama_host", "127.0.0.1")).strip() or "127.0.0.1"
    port: int = int(active_settings.get("ollama_port", 11434) or 11434)
    return f"http://{host}:{port}"


def get_configured_address(settings: Optional[Dict[str, Any]] = None) -> str:
    # Returns the configured user address (used by weather and location-aware extensions)
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    return str(active_settings.get("address", "")).strip()


def detect_address_from_ip(timeout: float = 5.0) -> str:
    # Resolves an approximate city/region/country address from public IP geolocation services
    endpoints: List[Tuple[str, str]] = [
        ("http://ip-api.com/json/?fields=status,city,regionName,country", "ip-api"),
        ("https://ipinfo.io/json", "ipinfo"),
    ]
    for url, provider in endpoints:
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Ethorax/1.0 (+https://ethorax.local)"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) != 200:
                    continue
                payload: Dict[str, Any] = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if provider == "ip-api":
                    if payload.get("status") != "success":
                        continue
                    parts: List[str] = [
                        str(payload.get("city", "")).strip(),
                        str(payload.get("regionName", "")).strip(),
                        str(payload.get("country", "")).strip(),
                    ]
                else:
                    parts = [
                        str(payload.get("city", "")).strip(),
                        str(payload.get("region", "")).strip(),
                        str(payload.get("country", "")).strip(),
                    ]
                cleaned: List[str] = []
                for part in parts:
                    if part and part not in cleaned:
                        cleaned.append(part)
                if cleaned:
                    detected: str = ", ".join(cleaned)
                    logger.info(f"Auto-detected address from IP ({provider}): '{detected}'")
                    return detected
        except Exception as exc:
            logger.debug(f"IP address geolocation lookup via {provider} failed: {exc}")
    return ""


def sync_start_with_os(enabled: bool) -> Tuple[bool, str]:
    # Creates or removes the OS startup entry for Ethorax on Windows (.lnk) and Linux (.desktop)
    try:
        if sys.platform == "win32":
            appdata: str = os.environ.get("APPDATA", "")
            if not appdata:
                return False, "APPDATA environment variable is not set."
            startup_dir: Path = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
            shortcut_path: Path = startup_dir / "Ethorax.lnk"

            if not enabled:
                if shortcut_path.exists():
                    shortcut_path.unlink()
                    logger.info(f"Removed Windows startup shortcut: {shortcut_path}")
                return True, "Disabled Start with OS (Windows startup shortcut removed)."

            startup_dir.mkdir(parents=True, exist_ok=True)
            venv_pyw: Path = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
            py_exe: Path = Path(sys.executable)
            pythonw: Path = py_exe.parent / "pythonw.exe"
            target_exe: str = str(venv_pyw if venv_pyw.is_file() else (pythonw if pythonw.is_file() else py_exe))
            app_script: str = str(Path("core") / "app.py")
            work_dir: str = str(BASE_DIR)

            def _ps_escape(val: str) -> str:
                return val.replace("'", "''")

            ps_cmd: str = (
                "$ws = New-Object -ComObject WScript.Shell; "
                f"$sc = $ws.CreateShortcut('{_ps_escape(str(shortcut_path))}'); "
                f"$sc.TargetPath = '{_ps_escape(target_exe)}'; "
                f"$sc.Arguments = '\"{_ps_escape(app_script)}\"'; "
                f"$sc.WorkingDirectory = '{_ps_escape(work_dir)}'; "
                "$sc.Description = 'Ethorax AI Command Overlay'; "
                "$sc.Save();"
            )
            creation_flags: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=creation_flags,
            )
            if res.returncode != 0:
                err_txt: str = (res.stderr or res.stdout or "PowerShell shortcut error").strip()
                logger.warning(f"Failed to create Windows startup shortcut: {err_txt}")
                return False, f"Failed to create Windows startup shortcut: {err_txt}"
            logger.info(f"Created Windows startup shortcut: {shortcut_path}")
            return True, "Enabled Start with OS (Windows startup shortcut created)."

        # Linux / XDG autostart (.desktop)
        xdg_config: str = os.environ.get("XDG_CONFIG_HOME", "")
        config_root: Path = Path(xdg_config) if xdg_config else (Path.home() / ".config")
        autostart_dir: Path = config_root / "autostart"
        desktop_path: Path = autostart_dir / "ethorax.desktop"

        if not enabled:
            if desktop_path.exists():
                desktop_path.unlink()
                logger.info(f"Removed Linux autostart entry: {desktop_path}")
            return True, "Disabled Start with OS (Linux autostart entry removed)."

        autostart_dir.mkdir(parents=True, exist_ok=True)
        venv_py: Path = BASE_DIR / ".venv" / "bin" / "python"
        entry_file: Path = BASE_DIR / "core" / "app.py"
        if venv_py.is_file():
            exec_cmd: str = f'"{venv_py}" "{entry_file}"'
        else:
            exec_cmd = f'"{sys.executable}" "{entry_file}"'

        desktop_content: str = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Version=1.0\n"
            "Name=Ethorax\n"
            "Comment=Ethorax AI Command Overlay\n"
            f"Exec={exec_cmd}\n"
            f"Path={BASE_DIR}\n"
            f"Icon={ETHORAX_LOGO_PATH}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
        )
        with open(desktop_path, "w", encoding="utf-8") as fh:
            fh.write(desktop_content)
        try:
            os.chmod(desktop_path, 0o755)
        except Exception:
            pass
        logger.info(f"Created Linux autostart desktop entry: {desktop_path}")
        return True, "Enabled Start with OS (Linux autostart entry created)."
    except Exception as exc:
        logger.error(f"Error synchronizing Start with OS ({enabled}): {exc}")
        return False, f"Failed to configure Start with OS: {exc}"


def save_settings(new_settings: Dict[str, Any]) -> bool:
    # Persists dictionary settings to disk with 4-space indentation
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(SETTINGS_PATH, "w", encoding="utf-8") as file_handle:
            json.dump(new_settings, file_handle, indent=4)
        logger.info("Application settings saved successfully.")
        return True
    except Exception as exc:
        logger.error(f"Failed to write settings to {SETTINGS_PATH}: {exc}")
        return False


def get_setting(key: str, fallback: Any = None) -> Any:
    # Retrieves a single configuration value by key (or all settings if key == 'all')
    settings: Dict[str, Any] = load_settings()
    if key == "all" or not key:
        return settings
    return settings.get(key, fallback)


def update_setting(key: str, value: Any) -> Tuple[bool, str]:
    # Validates, normalizes, and updates a single setting key and broadcasts change
    clean_key: str = str(key).strip()
    settings: Dict[str, Any] = load_settings()

    valid_keys: set[str] = {
        "username",
        "address",
        "ollama_host",
        "ollama_port",
        "main_model",
        "slm_model",
        "tool_filter_model",
        "vlm_model",
        "slm_debounce_ms",
        "tool_prune_interval",
        "react_max_steps",
        "global_hotkey",
        "shortcut_new_session",
        "shortcut_next_session",
        "shortcut_prev_session",
        "start_with_os",
        "log_level",
        "new_chat_on_open",
        "theme",
        "prompt_overlay_max_suggestions",
        "startup_splash_duration_ms",
        "notification_style",
        "notification_sound_enabled",
        "chat_win_width",
        "chat_win_height",
        "chat_win_offset_x",
        "chat_win_offset_y",
        "chat_main_splitter_sizes",
        "chat_right_splitter_sizes",
        "mesh_enabled",
        "mesh_discovery_enabled",
        "mesh_node_name",
        "mesh_node_id",
        "mesh_allowed_tools",
        "searxng_enabled",
        "searxng_url",
        "searxng_approved_urls",
        "searxng_denied_urls",
        "deep_research_max_iterations",
        "deep_research_queries_per_round",
        "deep_research_search_results_per_query",
        "deep_research_urls_per_round",
        "deep_research_max_page_chars",
        "deep_research_page_timeout_sec",
        "deep_research_num_ctx",
        "deep_research_planner_temp",
        "deep_research_report_temp",
        "deep_research_model_mode",
        "notification_sound_volume",
        "hidden_tool_save_memory",
        "hidden_tool_ask_user_clarification",
        "thinking_effort_default",
        "thinking_num_ctx",
        "thinking_searxng_max_queries",
        "thinking_high_max_iterations",
        "thinking_xhigh_max_search_loops",
        "thinking_xhigh_max_cycles",
        "mesh_rpc_timeout_sec",
        "workspace_max_retries",
        "workspace_max_searxng_queries",
    }

    if clean_key not in valid_keys and clean_key not in settings:
        return False, f"Unknown setting key '{clean_key}'. Valid keys: {sorted(valid_keys)}"

    normalized_val: Any = value
    try:
        if clean_key == "log_level":
            lvl: str = str(value).strip().upper()
            if lvl not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
                return False, f"Invalid log_level '{value}'. Must be DEBUG, INFO, WARNING, ERROR, or CRITICAL."
            normalized_val = lvl
        elif clean_key in (
            "ollama_port",
            "slm_debounce_ms",
            "tool_prune_interval",
            "react_max_steps",
            "prompt_overlay_max_suggestions",
            "startup_splash_duration_ms",
            "chat_win_width",
            "chat_win_height",
            "deep_research_max_iterations",
            "deep_research_queries_per_round",
            "deep_research_search_results_per_query",
            "deep_research_urls_per_round",
            "deep_research_max_page_chars",
            "deep_research_page_timeout_sec",
            "deep_research_num_ctx",
            "notification_sound_volume",
            "thinking_num_ctx",
            "thinking_searxng_max_queries",
            "thinking_high_max_iterations",
            "thinking_xhigh_max_search_loops",
            "thinking_xhigh_max_cycles",
            "mesh_rpc_timeout_sec",
            "workspace_max_retries",
            "workspace_max_searxng_queries",
        ):
            int_val: int = max(0, int(value))
            if clean_key == "tool_prune_interval":
                int_val = max(1, min(50, int_val))
            elif clean_key == "react_max_steps":
                int_val = max(1, min(25, int_val))
            elif clean_key == "chat_win_width":
                int_val = max(860, min(3840, int_val))
            elif clean_key == "chat_win_height":
                int_val = max(560, min(2160, int_val))
            elif clean_key == "deep_research_max_iterations":
                int_val = max(1, min(8, int_val))
            elif clean_key == "deep_research_queries_per_round":
                int_val = max(1, min(6, int_val))
            elif clean_key == "deep_research_search_results_per_query":
                int_val = max(2, min(15, int_val))
            elif clean_key == "deep_research_urls_per_round":
                int_val = max(1, min(8, int_val))
            elif clean_key == "deep_research_max_page_chars":
                int_val = max(1000, min(25000, int_val))
            elif clean_key == "deep_research_page_timeout_sec":
                int_val = max(5, min(60, int_val))
            elif clean_key in ("deep_research_num_ctx", "thinking_num_ctx"):
                int_val = max(2048, min(32768, int_val))
            elif clean_key == "notification_sound_volume":
                int_val = max(0, min(100, int_val))
            elif clean_key == "thinking_searxng_max_queries":
                int_val = max(1, min(6, int_val))
            elif clean_key in ("thinking_high_max_iterations", "thinking_xhigh_max_search_loops"):
                int_val = max(1, min(8, int_val))
            elif clean_key == "thinking_xhigh_max_cycles":
                int_val = max(4, min(15, int_val))
            elif clean_key == "mesh_rpc_timeout_sec":
                int_val = max(30, min(1800, int_val))
            elif clean_key == "workspace_max_retries":
                int_val = max(1, min(8, int_val))
            elif clean_key == "workspace_max_searxng_queries":
                int_val = max(0, min(5, int_val))
            normalized_val = int_val
        elif clean_key in ("chat_win_offset_x", "chat_win_offset_y"):
            normalized_val = int(value)
        elif clean_key in ("chat_main_splitter_sizes", "chat_right_splitter_sizes"):
            if isinstance(value, list):
                normalized_val = [max(0, int(v)) for v in value]
            else:
                return False, f"{clean_key} must be a list of integers." 
        elif clean_key in ("deep_research_planner_temp", "deep_research_report_temp"):
            normalized_val = round(max(0.0, min(1.0, float(value))), 2)
        elif clean_key == "deep_research_model_mode":
            mode_str: str = str(value).strip().lower()
            if mode_str not in ("main_llm", "slm_for_summary", "slm_only"):
                return False, "deep_research_model_mode must be 'main_llm', 'slm_for_summary', or 'slm_only'."
            normalized_val = mode_str
        elif clean_key == "thinking_effort_default":
            eff_str: str = str(value).strip().lower()
            if eff_str not in ("off", "low", "medium", "high", "xhigh"):
                return False, "thinking_effort_default must be 'off', 'low', 'medium', 'high', or 'xhigh'."
            normalized_val = eff_str
        elif clean_key in (
            "new_chat_on_open",
            "notification_sound_enabled",
            "mesh_enabled",
            "mesh_discovery_enabled",
            "searxng_enabled",
            "start_with_os",
            "hidden_tool_save_memory",
            "hidden_tool_ask_user_clarification",
        ):
            if isinstance(value, bool):
                normalized_val = value
            else:
                normalized_val = str(value).strip().lower() in ("true", "1", "yes", "on")
        elif clean_key in ("mesh_allowed_tools", "searxng_approved_urls", "searxng_denied_urls"):
            if isinstance(value, list):
                normalized_val = [str(v).strip() for v in value if str(v).strip()]
            else:
                normalized_val = [v.strip() for v in str(value).split(",") if v.strip()]
            if clean_key == "mesh_allowed_tools" and not normalized_val:
                normalized_val = ["*"]
        elif clean_key == "notification_style":
            style_str: str = str(value).strip().lower()
            if style_str not in ("ethorax", "os"):
                return False, "notification_style must be 'ethorax' or 'os'."
            normalized_val = style_str
        elif clean_key == "theme":
            from core.theme import theme_manager

            themes = theme_manager.get_available_themes()
            t_str: str = str(value).strip().lower()
            if t_str not in themes:
                return False, f"Theme '{t_str}' not found. Available themes: {list(themes.keys())}"
            normalized_val = t_str
        else:
            normalized_val = str(value).strip()
    except Exception as exc:
        return False, f"Invalid value '{value}' for setting '{clean_key}': {exc}"

    settings[clean_key] = normalized_val
    saved_ok: bool = save_settings(settings)
    if not saved_ok:
        return False, f"Failed to write setting '{clean_key}' to settings.json."

    # Immediately synchronize logger severity if log_level was updated
    if clean_key == "log_level":
        refresh_logger_level(str(normalized_val))

    # Synchronize OS autostart entry immediately if toggled
    if clean_key == "start_with_os":
        sync_start_with_os(bool(normalized_val))

    # Invalidate cached Mesh node identity if node name or ID was updated
    if clean_key in ("mesh_node_name", "mesh_node_id"):
        from core.mesh.manager import mesh_manager

        mesh_manager.invalidate_identity_cache()

    # Notify active theme subscribers if theme changed
    if clean_key == "theme":
        from core.theme import theme_manager

        theme_manager.notify_theme_changed()

    # Broadcast change to any open SettingsDialog or ChatOverlayWindow
    settings_notifier.setting_changed.emit(clean_key, normalized_val)
    settings_notifier.all_settings_reloaded.emit()

    return True, f"Setting '{clean_key}' updated to '{normalized_val}'."