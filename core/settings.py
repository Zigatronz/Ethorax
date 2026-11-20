from __future__ import annotations
import getpass
import json
import os
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from PySide6.QtCore import Qt, QObject, Signal, QRectF, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPaintEvent, QPalette, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QComboBox,
    QSpinBox,
    QCheckBox,
    QPushButton,
    QTabWidget,
    QWidget,
    QScrollArea,
    QFrame,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QInputDialog,
)
from core.logger import logger, refresh_logger_level
from core.notification import (
    ETHORAX_WORDMARK_SVG,
    theme_manager,
    notification_manager,
    MODERN_SCROLLBAR_QSS,
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    load_svg_pixmap,
)


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Path to the immutable constants definition
CONSTANTS_PATH: Path = BASE_DIR / "core" / "constants.json"

# Path to the user dynamic settings file
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Official SVG wordmark brand path
BRAND_WORDMARK_PATH: Path = ETHORAX_WORDMARK_SVG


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
        "ollama_host": "127.0.0.1",
        "ollama_port": 11434,
        "main_model": "qwen3:8b",
        "slm_model": "allenporter/xlam:1b",
        "vlm_model": "",
        "slm_debounce_ms": 500,
        "global_hotkey": "Alt+Space",
        "log_level": "DEBUG",
        "new_chat_on_open": False,
        "theme": "glassmorphic_dark",
        "quick_launch_max_suggestions": 5,
        "startup_splash_duration_ms": 1000,
        "notification_style": "ethorax",
        "notification_sound_enabled": True,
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
            defaults.setdefault("custom_categories", list(data.get("extension_categories", ["entertainment", "utility", "productivity", "system"])))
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
    # Dynamically resolves the user's selected main LLM model from settings.json (fallback to constants.json)
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    chosen: str = str(active_settings.get("main_model", "")).strip()
    if chosen:
        return chosen
    return str(get_default_settings().get("main_model", "")).strip()


def get_configured_slm_model(settings: Optional[Dict[str, Any]] = None) -> str:
    # Dynamically resolves the user's selected speculative SLM model from settings.json (fallback to constants.json)
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    chosen: str = str(active_settings.get("slm_model", "")).strip()
    if chosen:
        return chosen
    return str(get_default_settings().get("slm_model", "")).strip()


def get_configured_vlm_model(settings: Optional[Dict[str, Any]] = None) -> str:
    # Returns the user-configured Vision Language Model (e.g. moondream:latest); empty string means vision is disabled
    active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
    return str(active_settings.get("vlm_model", "")).strip()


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
        "ollama_host",
        "ollama_port",
        "main_model",
        "slm_model",
        "vlm_model",
        "slm_debounce_ms",
        "global_hotkey",
        "log_level",
        "new_chat_on_open",
        "theme",
        "quick_launch_max_suggestions",
        "startup_splash_duration_ms",
        "notification_style",
        "notification_sound_enabled",
        "mesh_enabled",
        "mesh_discovery_enabled",
        "mesh_node_name",
        "mesh_node_id",
        "mesh_allowed_tools",
        "searxng_enabled",
        "searxng_url",
        "searxng_approved_urls",
        "searxng_denied_urls",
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
        elif clean_key in ("ollama_port", "slm_debounce_ms", "quick_launch_max_suggestions", "startup_splash_duration_ms"):
            normalized_val = max(0, int(value))
        elif clean_key in (
            "new_chat_on_open",
            "notification_sound_enabled",
            "mesh_enabled",
            "mesh_discovery_enabled",
            "searxng_enabled",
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
            themes = theme_manager.get_available_themes()
            t_str: str = str(value).strip()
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

    # Invalidate cached Mesh node identity if node name or ID was updated
    if clean_key in ("mesh_node_name", "mesh_node_id"):
        from core.mesh import mesh_manager
        mesh_manager.invalidate_identity_cache()

    # Broadcast change to any open SettingsDialog or ChatOverlayWindow
    settings_notifier.setting_changed.emit(clean_key, normalized_val)
    settings_notifier.all_settings_reloaded.emit()

    return True, f"Setting '{clean_key}' updated to '{normalized_val}'."


class ModernToggleSwitch(QCheckBox):
    # Sleek modern pill toggle switch replacing standard checkboxes
    def __init__(self, text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(26)

    def hitButton(self, pos: Any) -> bool:
        return self.contentsRect().contains(pos)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter: QPainter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        switch_w: int = 40
        switch_h: int = 20
        y_offset: int = (self.height() - switch_h) // 2

        track_rect: QRectF = QRectF(2.0, float(y_offset), float(switch_w), float(switch_h))
        if self.isChecked():
            painter.setBrush(QColor("#0284c7"))
            painter.setPen(QColor("#38bdf8"))
        else:
            painter.setBrush(QColor("#1e293b"))
            painter.setPen(QColor("#475569"))

        painter.drawRoundedRect(track_rect, 10.0, 10.0)

        # Thumb circle
        thumb_radius: float = 7.0
        thumb_x: float = float(2 + switch_w - 17) if self.isChecked() else 5.0
        thumb_y: float = float(y_offset) + 3.0
        painter.setBrush(QColor("#ffffff") if self.isChecked() else QColor("#94a3b8"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QRectF(thumb_x, thumb_y, thumb_radius * 2.0, thumb_radius * 2.0))

        # Label text
        if self.text():
            painter.setPen(QColor("#e2e8f0"))
            text_rect: QRectF = QRectF(
                float(switch_w + 12),
                0.0,
                float(self.width() - switch_w - 14),
                float(self.height()),
            )
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.text(),
            )
        painter.end()


class MeshPairingDialog(QDialog):
    # Modal pairing dialog with 6-digit code + 60s countdown (Receiver) and IP+Code initiator (Machine B)
    def __init__(
        self,
        parent: Optional[QWidget] = None,
        prefill_ip: str = "",
        prefill_port: int = 11435,
        start_on_connect: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Pair Ethorax Mesh Device")
        self.setFixedSize(490, 380)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._pair_worker: Optional[Any] = None

        self.setStyleSheet(
            """
            QDialog {
                background-color: #10131c;
                color: #e2e8f0;
                font-family: 'Segoe UI', system-ui, sans-serif;
            }
            QTabWidget::pane {
                border: 1px solid rgba(255, 255, 255, 0.1);
                background-color: #161925;
                border-radius: 8px;
                padding: 12px;
            }
            QTabBar::tab {
                background: #0d0f17;
                color: #94a3b8;
                padding: 8px 14px;
                margin-right: 4px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                font-size: 12px;
            }
            QTabBar::tab:selected {
                background: #1e2336;
                color: #38bdf8;
                font-weight: bold;
                border-bottom: 2px solid #38bdf8;
            }
            QLineEdit, QSpinBox {
                background-color: #0b0d13;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 6px;
                color: #f8fafc;
                padding: 7px 10px;
                font-size: 13px;
            }
            QLineEdit:focus, QSpinBox:focus {
                border: 1px solid #38bdf8;
            }
            QPushButton {
                background-color: #0284c7;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover {
                background-color: #0369a1;
            }
            QPushButton#secondaryBtn {
                background-color: #1e293b;
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.1);
            }
            """
        )

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.tabs: QTabWidget = QTabWidget()
        layout.addWidget(self.tabs, 1)

        # Tab 1: Receive Pairing (6-Digit Code + 60s Countdown)
        recv_tab: QWidget = QWidget()
        recv_layout: QVBoxLayout = QVBoxLayout(recv_tab)
        recv_layout.setSpacing(10)

        info_lbl: QLabel = QLabel(
            "Enter this one-time 6-digit code on the other Ethorax machine within 60 seconds.\n"
            "Uses X25519 ECDH + HKDF-SHA256 + AES-128-GCM (locks after 3 wrong attempts)."
        )
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        recv_layout.addWidget(info_lbl)

        self.lbl_code: QLabel = QLabel("------")
        self.lbl_code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_code.setStyleSheet(
            "background-color: #0b0d14; color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.4); "
            "border-radius: 10px; padding: 14px; font-family: monospace; font-size: 34px; "
            "font-weight: 800; letter-spacing: 8px;"
        )
        recv_layout.addWidget(self.lbl_code)

        self.progress_countdown: QProgressBar = QProgressBar()
        self.progress_countdown.setRange(0, 60)
        self.progress_countdown.setValue(60)
        self.progress_countdown.setTextVisible(False)
        self.progress_countdown.setFixedHeight(6)
        self.progress_countdown.setStyleSheet(
            "QProgressBar { background-color: rgba(255, 255, 255, 0.08); border-radius: 3px; border: none; }"
            "QProgressBar::chunk { background-color: #38bdf8; border-radius: 3px; }"
        )
        recv_layout.addWidget(self.progress_countdown)

        self.lbl_countdown: QLabel = QLabel("Expires in 60s  ·  Failed attempts: 0/3")
        self.lbl_countdown.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_countdown.setStyleSheet("color: #cbd5e1; font-size: 11px; font-family: monospace;")
        recv_layout.addWidget(self.lbl_countdown)

        btn_regen: QPushButton = QPushButton("Regenerate 6-Digit Code")
        btn_regen.setObjectName("secondaryBtn")
        btn_regen.clicked.connect(self._open_new_code)
        recv_layout.addWidget(btn_regen)
        recv_layout.addStretch()

        self.tabs.addTab(recv_tab, "Show Pairing Code")

        # Tab 2: Connect to Device (Enter IP + Code)
        conn_tab: QWidget = QWidget()
        conn_layout: QVBoxLayout = QVBoxLayout(conn_tab)
        conn_layout.setSpacing(10)

        ip_port_row: QHBoxLayout = QHBoxLayout()
        ip_col: QVBoxLayout = QVBoxLayout()
        ip_col.addWidget(QLabel("Target Machine IP / Hostname:"))
        self.edit_target_ip: QLineEdit = QLineEdit(prefill_ip)
        self.edit_target_ip.setPlaceholderText("e.g. 192.168.1.42 or 100.x.y.z")
        ip_col.addWidget(self.edit_target_ip)
        ip_port_row.addLayout(ip_col, 3)

        port_col: QVBoxLayout = QVBoxLayout()
        port_col.addWidget(QLabel("Port:"))
        self.spin_target_port: QSpinBox = QSpinBox()
        self.spin_target_port.setRange(1024, 65535)
        self.spin_target_port.setValue(prefill_port)
        port_col.addWidget(self.spin_target_port)
        ip_port_row.addLayout(port_col, 1)
        conn_layout.addLayout(ip_port_row)

        conn_layout.addWidget(QLabel("6-Digit Pairing Code (shown on target device):"))
        self.edit_code_input: QLineEdit = QLineEdit()
        self.edit_code_input.setMaxLength(6)
        self.edit_code_input.setPlaceholderText("000000")
        self.edit_code_input.setStyleSheet("font-family: monospace; font-size: 18px; letter-spacing: 4px;")
        conn_layout.addWidget(self.edit_code_input)

        self.lbl_conn_status: QLabel = QLabel("")
        self.lbl_conn_status.setWordWrap(True)
        self.lbl_conn_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        conn_layout.addWidget(self.lbl_conn_status)

        self.btn_connect_pair: QPushButton = QPushButton("Pair with Target Machine")
        self.btn_connect_pair.clicked.connect(self._start_initiator_pair)
        conn_layout.addWidget(self.btn_connect_pair)
        conn_layout.addStretch()

        self.tabs.addTab(conn_tab, "Connect to Device")

        # Footer Close
        footer_row: QHBoxLayout = QHBoxLayout()
        footer_row.addStretch()
        btn_close: QPushButton = QPushButton("Close")
        btn_close.setObjectName("secondaryBtn")
        btn_close.clicked.connect(self.reject)
        footer_row.addWidget(btn_close)
        layout.addLayout(footer_row)

        # Countdown ticker
        self._tick_timer: QTimer = QTimer(self)
        self._tick_timer.setInterval(500)
        self._tick_timer.timeout.connect(self._update_countdown)

        from core.mesh import mesh_manager
        mesh_manager.pairing_completed.connect(self._on_external_pairing_completed)

        if start_on_connect:
            self.tabs.setCurrentIndex(1)
        else:
            self._open_new_code()

    def _open_new_code(self) -> None:
        from core.mesh import mesh_manager
        info: Dict[str, Any] = mesh_manager.open_pairing_window()
        self.lbl_code.setText(str(info.get("code", "------")))
        self.progress_countdown.setValue(60)
        self.lbl_countdown.setText(
            f"Listening on port {info.get('port', 11435)}  ·  Expires in 60s  ·  Attempts: 0/3"
        )
        self._tick_timer.start()

    def _update_countdown(self) -> None:
        from core.mesh import mesh_manager
        st: Dict[str, Any] = mesh_manager.get_pairing_window_status()
        if not st.get("open", False):
            self._tick_timer.stop()
            self.progress_countdown.setValue(0)
            attempts: int = int(st.get("failed_attempts", 0))
            if attempts >= 3:
                self.lbl_code.setText("LOCKED")
                self.lbl_countdown.setText("Locked out after 3 failed attempts. Regenerate a new code.")
            else:
                self.lbl_code.setText("EXPIRED")
                self.lbl_countdown.setText("Pairing window expired. Click Regenerate for a new code.")
            return
        rem: int = int(st.get("remaining_seconds", 0))
        attempts = int(st.get("failed_attempts", 0))
        self.progress_countdown.setValue(rem)
        self.lbl_countdown.setText(
            f"Listening on port {mesh_manager.active_mesh_port}  ·  Expires in {rem}s  ·  Failed attempts: {attempts}/3"
        )

    def _start_initiator_pair(self) -> None:
        from core.mesh import mesh_manager, MeshPairWorker
        ip_text: str = self.edit_target_ip.text().strip()
        port_val: int = self.spin_target_port.value()
        code_text: str = self.edit_code_input.text().strip()
        if not ip_text or len(code_text) != 6 or not code_text.isdigit():
            self.lbl_conn_status.setStyleSheet("color: #f59e0b; font-size: 11px;")
            self.lbl_conn_status.setText("Enter a valid target IP/hostname and 6-digit numeric code.")
            return

        self.btn_connect_pair.setEnabled(False)
        self.lbl_conn_status.setStyleSheet("color: #38bdf8; font-size: 11px;")
        self.lbl_conn_status.setText("Performing X25519 key exchange & AES-128-GCM verification...")

        worker = MeshPairWorker(mesh_manager, ip_text, port_val, code_text, parent=self)
        self._pair_worker = worker
        worker.pairing_finished.connect(self._on_initiator_pair_done)
        worker.start()

    def _on_initiator_pair_done(self, ok: bool, message: str, _peer_id: str) -> None:
        self.btn_connect_pair.setEnabled(True)
        if ok:
            self.lbl_conn_status.setStyleSheet("color: #10b981; font-size: 11px; font-weight: 700;")
            self.lbl_conn_status.setText(message)
            notification_manager.notify("Mesh Device Paired", message, level="notify")
            QTimer.singleShot(600, self.accept)
        else:
            self.lbl_conn_status.setStyleSheet("color: #ef4444; font-size: 11px;")
            self.lbl_conn_status.setText(message)

    def _on_external_pairing_completed(self, _node_id: str, hostname: str) -> None:
        self._tick_timer.stop()
        self.lbl_countdown.setText(f"Paired successfully with {hostname}!")
        notification_manager.notify("Mesh Device Paired", f"Successfully paired with {hostname}.", level="notify")
        QTimer.singleShot(500, self.accept)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def closeEvent(self, event: Any) -> None:
        from core.mesh import mesh_manager
        self._tick_timer.stop()
        mesh_manager.close_pairing_window()
        super().closeEvent(event)


class SettingsDialog(QDialog):
    # Emits when settings have been updated and saved
    settings_saved: Signal = Signal()

    def __init__(
        self,
        parent_or_tab: Union[Optional[QWidget], str] = None,
        focus_tab: Optional[str] = None,
        initial_tab: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        resolved_parent: Optional[QWidget] = parent
        resolved_tab: Optional[str] = initial_tab or focus_tab
        if isinstance(parent_or_tab, QWidget):
            resolved_parent = parent_or_tab
        elif isinstance(parent_or_tab, str) and not resolved_tab:
            resolved_tab = parent_or_tab

        super().__init__(resolved_parent)
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Ethorax Settings")
        self.resize(950, 650)
        self.setMinimumSize(680, 520)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self.ext_toggles: Dict[str, ModernToggleSwitch] = {}
        self._selected_ext_id: Optional[str] = None

        self._init_ui()
        self._load_current_values()

        # Subscribe to live setting updates so if changed externally, UI stays synced
        settings_notifier.all_settings_reloaded.connect(self._load_current_values)

        if resolved_tab:
            self.select_tab_by_key(resolved_tab)

    def select_tab_by_key(self, tab_key: str) -> None:
        mapping: Dict[str, int] = {
            "general": 0,
            "models": 1,
            "ollama": 1,
            "quick_launch": 2,
            "quicklaunch": 2,
            "extensions": 3,
            "mesh": 4,
            "peers": 4,
            "about": 5,
        }
        idx: int = mapping.get(tab_key.strip().lower(), 0)
        self.tabs.setCurrentIndex(idx)

    def showEvent(self, event: Any) -> None:
        # Always open SettingsDialog centered on the monitor containing the mouse cursor
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def _init_ui(self) -> None:
        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: #10131c;
                color: #e2e8f0;
                font-family: 'Segoe UI', system-ui, sans-serif;
            }}
            QTabWidget::pane {{
                border: 1px solid rgba(255, 255, 255, 0.1);
                background-color: #161925;
                border-radius: 10px;
                padding: 12px;
            }}
            QTabBar::tab {{
                background: #0d0f17;
                color: #94a3b8;
                padding: 8px 16px;
                margin-right: 4px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                font-size: 12px;
            }}
            QTabBar::tab:selected {{
                background: #1e2336;
                color: #38bdf8;
                font-weight: bold;
                border-bottom: 2px solid #38bdf8;
            }}
            QLabel {{
                color: #cbd5e1;
                font-size: 13px;
            }}
            QLineEdit, QComboBox, QSpinBox, QListWidget {{
                background-color: #0b0d13;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 6px;
                color: #f8fafc;
                padding: 6px 10px;
                font-size: 13px;
            }}
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
                border: 1px solid #38bdf8;
            }}
            QComboBox QAbstractItemView {{
                background-color: #0b0d13;
                color: #f8fafc;
                selection-background-color: #0284c7;
                selection-color: #ffffff;
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 6px;
                padding: 4px;
                outline: none;
            }}
            QComboBox QAbstractItemView::item {{
                color: #f8fafc;
                background-color: #0b0d13;
                padding: 6px 10px;
                min-height: 22px;
            }}
            QComboBox QAbstractItemView::item:selected,
            QComboBox QAbstractItemView::item:hover {{
                background-color: #0284c7;
                color: #ffffff;
            }}
            QPushButton {{
                background-color: #0284c7;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font-weight: 600;
                font-size: 12px;
            }}
            QPushButton:hover {{
                background-color: #0369a1;
            }}
            QPushButton#secondaryBtn {{
                background-color: #1e293b;
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.1);
            }}
            QPushButton#secondaryBtn:hover {{
                background-color: #334155;
                color: #ffffff;
            }}
            {MODERN_SCROLLBAR_QSS}
            """
        )

        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(12)

        # Header Row
        header_row: QHBoxLayout = QHBoxLayout()
        title_label: QLabel = QLabel("Ethorax Configuration & Extension Studio")
        title_label.setStyleSheet("font-size: 17px; font-weight: 700; color: #38bdf8;")
        header_row.addWidget(title_label)
        header_row.addStretch()
        root_layout.addLayout(header_row)

        # Tab Widget
        self.tabs: QTabWidget = QTabWidget()
        root_layout.addWidget(self.tabs, 1)

        # Tab 1: General & Theme/Notifications
        self.tab_general: QWidget = self._create_general_tab()
        self.tabs.addTab(self.tab_general, "General & Theme")

        # Tab 2: AI & Ollama
        self.tab_models: QWidget = self._create_models_tab()
        self.tabs.addTab(self.tab_models, "AI & Ollama")

        # Tab 3: Quick Launch
        self.tab_quick_launch: QWidget = self._create_quick_launch_tab()
        self.tabs.addTab(self.tab_quick_launch, "Quick Launch")

        # Tab 4: Extensions Studio
        self.tab_extensions: QWidget = self._create_extensions_tab()
        self.tabs.addTab(self.tab_extensions, "Extensions")

        # Tab 5: Peer-to-Peer Mesh & Peers
        self.tab_mesh: QWidget = self._create_mesh_tab()
        self.tabs.addTab(self.tab_mesh, "Mesh & Peers")

        # Tab 6: About Ethorax (Last Tab)
        self.tab_about: QWidget = self._create_about_tab()
        self.tabs.addTab(self.tab_about, "About")

        # Dialog Footer Buttons
        btn_layout: QHBoxLayout = QHBoxLayout()
        btn_layout.addStretch()

        self.btn_cancel: QPushButton = QPushButton("Close")
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(self.btn_cancel)

        self.btn_save: QPushButton = QPushButton("Save Changes")
        self.btn_save.clicked.connect(self._save_and_close)
        btn_layout.addWidget(self.btn_save)

        root_layout.addLayout(btn_layout)

        # Ensure all QComboBox popup views have readable light text on dark background
        for combo in (
            self.combo_theme,
            self.combo_log_level,
            self.combo_notif_style,
            self.combo_main_model,
            self.combo_slm_model,
            self.combo_vlm_model,
            self.combo_ext_cat_assign,
        ):
            self._style_combobox_popup(combo)

    def _style_combobox_popup(self, combo: QComboBox) -> None:
        # Enforces readable white/slate text and dark background on QComboBox dropdown popup views
        view = combo.view()
        if view is not None:
            pal: QPalette = view.palette()
            pal.setColor(QPalette.ColorRole.Base, QColor("#0b0d13"))
            pal.setColor(QPalette.ColorRole.Window, QColor("#0b0d13"))
            pal.setColor(QPalette.ColorRole.Text, QColor("#f8fafc"))
            pal.setColor(QPalette.ColorRole.WindowText, QColor("#f8fafc"))
            pal.setColor(QPalette.ColorRole.ButtonText, QColor("#f8fafc"))
            pal.setColor(QPalette.ColorRole.Highlight, QColor("#0284c7"))
            pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
            view.setPalette(pal)
            view.setStyleSheet(
                """
                QAbstractItemView {
                    background-color: #0b0d13;
                    color: #f8fafc;
                    selection-background-color: #0284c7;
                    selection-color: #ffffff;
                    border: 1px solid rgba(56, 189, 248, 0.35);
                    outline: none;
                }
                QAbstractItemView::item {
                    color: #f8fafc;
                    background-color: #0b0d13;
                    padding: 6px 10px;
                }
                QAbstractItemView::item:selected,
                QAbstractItemView::item:hover {
                    background-color: #0284c7;
                    color: #ffffff;
                }
                """
            )

    def _create_general_tab(self) -> QWidget:
        widget: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(widget)
        layout.setSpacing(12)

        # Row 1: Username & Global Hotkey
        row1: QHBoxLayout = QHBoxLayout()
        u_col: QVBoxLayout = QVBoxLayout()
        u_col.addWidget(QLabel("Display Username (shown on chat bubbles & extensions):"))
        self.edit_username: QLineEdit = QLineEdit()
        self.edit_username.setPlaceholderText(get_os_username())
        u_col.addWidget(self.edit_username)
        row1.addLayout(u_col, 1)

        hk_col: QVBoxLayout = QVBoxLayout()
        hk_col.addWidget(QLabel("Global Activation Hotkey:"))
        self.edit_hotkey: QLineEdit = QLineEdit()
        self.edit_hotkey.setPlaceholderText("e.g. Alt+Space, Ctrl+Space")
        hk_col.addWidget(self.edit_hotkey)
        row1.addLayout(hk_col, 1)
        layout.addLayout(row1)

        # Row 2: Theme & Log Level
        row2: QHBoxLayout = QHBoxLayout()
        theme_col: QVBoxLayout = QVBoxLayout()
        theme_col.addWidget(QLabel("Visual & Sound Theme (core/theme & userdata/theme):"))
        self.combo_theme: QComboBox = QComboBox()
        themes = theme_manager.get_available_themes()
        for t_id, t_data in themes.items():
            self.combo_theme.addItem(f"{t_data.get('name', t_id)} ({t_id})", userData=t_id)
        theme_col.addWidget(self.combo_theme)
        row2.addLayout(theme_col, 1)

        log_col: QVBoxLayout = QVBoxLayout()
        log_col.addWidget(QLabel("Log Verbosity Level:"))
        self.combo_log_level: QComboBox = QComboBox()
        self.combo_log_level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        log_col.addWidget(self.combo_log_level)
        row2.addLayout(log_col, 1)
        layout.addLayout(row2)

        # Row 3: Notification Style & Test button
        row3: QHBoxLayout = QHBoxLayout()
        notif_col: QVBoxLayout = QVBoxLayout()
        notif_col.addWidget(QLabel("Notification Style:"))
        self.combo_notif_style: QComboBox = QComboBox()
        self.combo_notif_style.addItem("Ethorax Compact (KDE Neon Style)", userData="ethorax")
        self.combo_notif_style.addItem("OS System Tray Notification", userData="os")
        notif_col.addWidget(self.combo_notif_style)
        row3.addLayout(notif_col, 2)

        test_col: QVBoxLayout = QVBoxLayout()
        test_col.addWidget(QLabel("Preview Notification:"))
        btn_test_notif: QPushButton = QPushButton("Test Notification")
        btn_test_notif.setObjectName("secondaryBtn")
        btn_test_notif.clicked.connect(
            lambda: notification_manager.notify(
                "Ethorax Notification",
                "Hover over this card to pause the KDE Neon timeout bar!",
                level="notify",
            )
        )
        test_col.addWidget(btn_test_notif)
        row3.addLayout(test_col, 1)
        layout.addLayout(row3)

        # Row 4: Startup Splash Minimum Duration (ms)
        row4: QHBoxLayout = QHBoxLayout()
        splash_col: QVBoxLayout = QVBoxLayout()
        splash_col.addWidget(QLabel("Startup Splash Minimum Duration (ms):"))
        self.spin_splash_duration: QSpinBox = QSpinBox()
        self.spin_splash_duration.setRange(0, 15000)
        self.spin_splash_duration.setSingleStep(100)
        self.spin_splash_duration.setValue(1000)
        splash_col.addWidget(self.spin_splash_duration)
        row4.addLayout(splash_col, 1)
        layout.addLayout(row4)

        # Modern Toggle Switches
        self.toggle_new_chat: ModernToggleSwitch = ModernToggleSwitch(
            "Start with fresh chat on every summon"
        )
        layout.addWidget(self.toggle_new_chat)

        self.toggle_notif_sound: ModernToggleSwitch = ModernToggleSwitch(
            "Enable Theme Audio Cues (notify.wav, warning.wav, error.wav)"
        )
        layout.addWidget(self.toggle_notif_sound)

        layout.addStretch()
        return widget

    def _create_models_tab(self) -> QWidget:
        scroll: QScrollArea = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        widget: QWidget = QWidget()
        widget.setStyleSheet("background: transparent;")
        layout: QVBoxLayout = QVBoxLayout(widget)
        layout.setSpacing(10)

        host_layout: QHBoxLayout = QHBoxLayout()
        host_vbox: QVBoxLayout = QVBoxLayout()
        host_vbox.addWidget(QLabel("Ollama Host:"))
        self.edit_host: QLineEdit = QLineEdit()
        self.edit_host.setPlaceholderText("127.0.0.1")
        host_vbox.addWidget(self.edit_host)
        host_layout.addLayout(host_vbox, 3)

        port_vbox: QVBoxLayout = QVBoxLayout()
        port_vbox.addWidget(QLabel("Port:"))
        self.spin_port: QSpinBox = QSpinBox()
        self.spin_port.setRange(1, 65535)
        self.spin_port.setValue(11434)
        port_vbox.addWidget(self.spin_port)
        host_layout.addLayout(port_vbox, 1)
        layout.addLayout(host_layout)

        layout.addWidget(QLabel("Main LLM (Command Execution — Kept Alive 10m in VRAM):"))
        self.combo_main_model: QComboBox = QComboBox()
        self.combo_main_model.setEditable(True)
        self.combo_main_model.addItems([
            "qwen3:8b",
            "phi4-mini:latest",
            "allenporter/xlam:1b",
            "llama3.2:latest",
            "mistral:latest",
            "deepseek-r1:8b",
        ])
        layout.addWidget(self.combo_main_model)

        layout.addWidget(QLabel("Speculative SLM (Tool Filtering — Kept Alive 10m in VRAM):"))
        self.combo_slm_model: QComboBox = QComboBox()
        self.combo_slm_model.setEditable(True)
        self.combo_slm_model.addItems(["allenporter/xlam:1b", "phi4-mini:latest", "qwen2.5:0.5b", "smollm2:1.7b"])
        layout.addWidget(self.combo_slm_model)

        layout.addWidget(QLabel("Vision Language Model / VLM (Required for Image Chat & Discord Images):"))
        self.combo_vlm_model: QComboBox = QComboBox()
        self.combo_vlm_model.setEditable(True)
        self.combo_vlm_model.addItems([
            "",
            "moondream:latest",
            "llava:latest",
            "qwen2.5vl:7b",
            "llama3.2-vision:latest",
            "minicpm-v:latest",
        ])
        if self.combo_vlm_model.lineEdit() is not None:
            self.combo_vlm_model.lineEdit().setPlaceholderText("Not configured (set e.g. moondream:latest to enable images)")
        layout.addWidget(self.combo_vlm_model)

        vlm_hint: QLabel = QLabel(
            "Image attachment, clipboard paste (Ctrl+V), drag-and-drop, and Discord image queries require a VLM configured above."
        )
        vlm_hint.setWordWrap(True)
        vlm_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        layout.addWidget(vlm_hint)

        layout.addWidget(QLabel("SLM Debounce Interval (milliseconds):"))
        self.spin_debounce: QSpinBox = QSpinBox()
        self.spin_debounce.setRange(100, 3000)
        self.spin_debounce.setSingleStep(50)
        self.spin_debounce.setValue(500)
        layout.addWidget(self.spin_debounce)

        # SearXNG Online Search & Deep Research Section
        searx_frame: QFrame = QFrame()
        searx_frame.setStyleSheet(
            "QFrame { background-color: rgba(255, 255, 255, 0.03); "
            "border: 1px solid rgba(56, 189, 248, 0.22); border-radius: 8px; padding: 8px; }"
        )
        sx_layout: QVBoxLayout = QVBoxLayout(searx_frame)
        sx_layout.setSpacing(8)

        sx_hdr: QHBoxLayout = QHBoxLayout()
        sx_title: QLabel = QLabel("SearXNG Online Search & Deep Research")
        sx_title.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 700; border: none;")
        sx_hdr.addWidget(sx_title)
        sx_hdr.addStretch()

        self.lbl_searxng_status: QLabel = QLabel("Status: Inactive")
        self.lbl_searxng_status.setStyleSheet("color: #94a3b8; font-size: 11px; font-family: monospace; border: none;")
        sx_hdr.addWidget(self.lbl_searxng_status)
        sx_layout.addLayout(sx_hdr)

        self.toggle_searxng_enabled: ModernToggleSwitch = ModernToggleSwitch(
            "Enable SearXNG web search, webpage reader, and Deep Research tools"
        )
        sx_layout.addWidget(self.toggle_searxng_enabled)

        sx_url_row: QHBoxLayout = QHBoxLayout()
        self.edit_searxng_url: QLineEdit = QLineEdit()
        self.edit_searxng_url.setPlaceholderText("Auto-discovered or manual URL, e.g. http://127.0.0.1:8080")
        sx_url_row.addWidget(self.edit_searxng_url, 1)

        btn_scan_searxng: QPushButton = QPushButton("Scan Localhost & LAN")
        btn_scan_searxng.setObjectName("secondaryBtn")
        btn_scan_searxng.clicked.connect(self._scan_searxng_now)
        sx_url_row.addWidget(btn_scan_searxng)
        sx_layout.addLayout(sx_url_row)

        sx_note: QLabel = QLabel(
            "Scans ports 8080, 8888, 8081, 8880, 8181 on localhost first, then LAN. "
            "Validates via /config before requesting approval in Quick Launch."
        )
        sx_note.setWordWrap(True)
        sx_note.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
        sx_layout.addWidget(sx_note)

        layout.addWidget(searx_frame)
        layout.addStretch()

        scroll.setWidget(widget)
        return scroll

    def _scan_searxng_now(self) -> None:
        from core.searxng import searxng_manager
        self.lbl_searxng_status.setText("Status: Scanning localhost & LAN...")
        self.lbl_searxng_status.setStyleSheet("color: #f59e0b; font-size: 11px; font-family: monospace; border: none;")
        searxng_manager.start_background_scan(force_prompt=True)
        notification_manager.notify(
            title="SearXNG Scan Started",
            message="Scanning localhost and LAN for SearXNG instances...",
            level="notify",
        )

    def _create_quick_launch_tab(self) -> QWidget:
        widget: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(widget)
        layout.setSpacing(14)

        desc: QLabel = QLabel(
            "Quick Launch opens on the 1st hotkey press for ultra-fast, zero-LLM matching of "
            "zero-argument tools. Pressing the hotkey a 2nd time transitions to the full Chat GUI."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #94a3b8; font-size: 12px;")
        layout.addWidget(desc)

        layout.addWidget(QLabel("Maximum Suggestions Shown (Default: 5):"))
        self.spin_ql_max: QSpinBox = QSpinBox()
        self.spin_ql_max.setRange(1, 15)
        self.spin_ql_max.setValue(5)
        layout.addWidget(self.spin_ql_max)

        # Interactive Queue Dialog Test
        queue_frame: QFrame = QFrame()
        queue_frame.setStyleSheet(
            "QFrame { background-color: rgba(255, 255, 255, 0.03); "
            "border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 10px; }"
        )
        q_layout: QVBoxLayout = QVBoxLayout(queue_frame)
        q_lbl: QLabel = QLabel(
            "Extension Dialog Queue System: Extensions can enqueue custom question & answer arrays "
            "(e.g., ['yes', 'no', 'abort', 'cancel']) into Quick Launch. Only one displays at a time."
        )
        q_lbl.setWordWrap(True)
        q_lbl.setStyleSheet("color: #cbd5e1; font-size: 12px; border: none;")
        q_layout.addWidget(q_lbl)

        btn_test_ql: QPushButton = QPushButton("Test Queued Custom Dialog in Quick Launch")
        btn_test_ql.setObjectName("secondaryBtn")
        btn_test_ql.clicked.connect(self._test_quick_launch_dialog)
        q_layout.addWidget(btn_test_ql)

        layout.addWidget(queue_frame)
        layout.addStretch()
        return widget

    def _test_quick_launch_dialog(self) -> None:
        from core.quick_launch import quick_launch
        quick_launch.enqueue_dialog(
            question="Confirm sample action?",
            options=["yes", "no", "abort", "cancel"],
            callback=lambda ans: notification_manager.notify(
                "Quick Launch Dialog Answered",
                f"You selected: {ans}",
                level="notify",
            ),
        )

    def _create_extensions_tab(self) -> QWidget:
        widget: QWidget = QWidget()
        root_vbox: QVBoxLayout = QVBoxLayout(widget)
        root_vbox.setSpacing(10)

        # Top Action Bar: Create Extension + Reload Extensions + Category Manager
        top_bar: QHBoxLayout = QHBoxLayout()
        btn_new_ext: QPushButton = QPushButton("+ Create New Extension Wizard")
        btn_new_ext.clicked.connect(self._open_create_extension_wizard)
        top_bar.addWidget(btn_new_ext)

        btn_reload_ext: QPushButton = QPushButton("Reload Extensions")
        btn_reload_ext.setObjectName("secondaryBtn")
        btn_reload_ext.clicked.connect(self._reload_extensions_now)
        top_bar.addWidget(btn_reload_ext)

        top_bar.addStretch()

        self.edit_new_cat: QLineEdit = QLineEdit()
        self.edit_new_cat.setPlaceholderText("New category name...")
        self.edit_new_cat.setFixedWidth(160)
        top_bar.addWidget(self.edit_new_cat)

        btn_add_cat: QPushButton = QPushButton("Add Category")
        btn_add_cat.setObjectName("secondaryBtn")
        btn_add_cat.clicked.connect(self._add_custom_category)
        top_bar.addWidget(btn_add_cat)

        root_vbox.addLayout(top_bar)

        # Split Master-Detail View
        split_hbox: QHBoxLayout = QHBoxLayout()
        split_hbox.setSpacing(14)

        # Left side: Scrollable Extension Toggle Rows
        left_scroll: QScrollArea = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setStyleSheet("background: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px;")

        self.ext_list_container: QWidget = QWidget()
        self.ext_list_layout: QVBoxLayout = QVBoxLayout(self.ext_list_container)
        self.ext_list_layout.setContentsMargins(8, 8, 8, 8)
        self.ext_list_layout.setSpacing(6)
        left_scroll.setWidget(self.ext_list_container)
        split_hbox.addWidget(left_scroll, 5)

        # Right side: Selected Extension Details & Tools Inspector
        self.detail_frame: QFrame = QFrame()
        self.detail_frame.setObjectName("detailFrame")
        self.detail_frame.setStyleSheet(
            "QFrame#detailFrame { background-color: #0b0d14; border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; }"
        )
        detail_layout: QVBoxLayout = QVBoxLayout(self.detail_frame)
        detail_layout.setContentsMargins(14, 14, 14, 14)
        detail_layout.setSpacing(8)

        self.lbl_ext_title: QLabel = QLabel("Select an extension")
        self.lbl_ext_title.setStyleSheet("color: #38bdf8; font-size: 15px; font-weight: 700; border: none;")
        detail_layout.addWidget(self.lbl_ext_title)

        self.lbl_ext_meta: QLabel = QLabel("Click any extension on the left to inspect its manifest and tools.")
        self.lbl_ext_meta.setWordWrap(True)
        self.lbl_ext_meta.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
        detail_layout.addWidget(self.lbl_ext_meta)

        # Category assignment row
        cat_assign_row: QHBoxLayout = QHBoxLayout()
        cat_assign_row.addWidget(QLabel("Category:"))
        self.combo_ext_cat_assign: QComboBox = QComboBox()
        self.combo_ext_cat_assign.setStyleSheet(
            """
            QComboBox {
                background-color: #0b0d13;
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 6px;
                padding: 5px 10px;
                font-size: 12px;
            }
            QComboBox:focus, QComboBox:hover {
                border: 1px solid #38bdf8;
            }
            QComboBox QAbstractItemView {
                background-color: #0b0d13;
                color: #f8fafc;
                selection-background-color: #0284c7;
                selection-color: #ffffff;
                border: 1px solid rgba(56, 189, 248, 0.35);
                outline: none;
            }
            QComboBox QAbstractItemView::item {
                color: #f8fafc;
                background-color: #0b0d13;
                padding: 6px 10px;
            }
            QComboBox QAbstractItemView::item:selected,
            QComboBox QAbstractItemView::item:hover {
                background-color: #0284c7;
                color: #ffffff;
            }
            """
        )
        self._style_combobox_popup(self.combo_ext_cat_assign)
        self.combo_ext_cat_assign.currentTextChanged.connect(self._on_ext_category_changed)
        cat_assign_row.addWidget(self.combo_ext_cat_assign, 1)
        detail_layout.addLayout(cat_assign_row)

        # Tools available list
        lbl_tools_hdr: QLabel = QLabel("Available Tools in Extension:")
        lbl_tools_hdr.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 600; border: none;")
        detail_layout.addWidget(lbl_tools_hdr)

        self.list_ext_tools: QListWidget = QListWidget()
        self.list_ext_tools.setStyleSheet(
            "QListWidget { background: #10131c; border: 1px solid rgba(255,255,255,0.08); font-size: 11px; }"
        )
        detail_layout.addWidget(self.list_ext_tools, 1)

        # Folder launcher buttons
        folder_btn_row: QHBoxLayout = QHBoxLayout()
        self.btn_open_ext_folder: QPushButton = QPushButton("Open Extension Folder")
        self.btn_open_ext_folder.setObjectName("secondaryBtn")
        self.btn_open_ext_folder.clicked.connect(self._open_selected_ext_folder)
        folder_btn_row.addWidget(self.btn_open_ext_folder)

        self.btn_open_userdata_folder: QPushButton = QPushButton("Open Userdata")
        self.btn_open_userdata_folder.setObjectName("secondaryBtn")
        self.btn_open_userdata_folder.clicked.connect(self._open_selected_ext_userdata)
        folder_btn_row.addWidget(self.btn_open_userdata_folder)

        detail_layout.addLayout(folder_btn_row)
        split_hbox.addWidget(self.detail_frame, 6)

        root_vbox.addLayout(split_hbox, 1)
        self._populate_extensions_list()
        return widget

    def _populate_extensions_list(self) -> None:
        from core.extension_manager import extension_manager, get_allowed_categories

        while self.ext_list_layout.count() > 0:
            item = self.ext_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.ext_toggles.clear()
        extension_manager.scan_extensions()
        all_exts = extension_manager.get_all_extensions()
        settings = load_settings()
        enabled_ids: List[str] = list(settings.get("enabled_extensions", []))

        self.combo_ext_cat_assign.blockSignals(True)
        self.combo_ext_cat_assign.clear()
        self.combo_ext_cat_assign.addItems(get_allowed_categories())
        self.combo_ext_cat_assign.blockSignals(False)

        first_id: Optional[str] = None
        for ext_id, manifest in all_exts.items():
            if first_id is None:
                first_id = ext_id

            row_frame: QFrame = QFrame()
            row_frame.setStyleSheet(
                "QFrame { background-color: rgba(255, 255, 255, 0.03); "
                "border: 1px solid rgba(255, 255, 255, 0.06); border-radius: 6px; }"
            )
            r_layout: QHBoxLayout = QHBoxLayout(row_frame)
            r_layout.setContentsMargins(8, 6, 8, 6)
            r_layout.setSpacing(8)

            toggle: ModernToggleSwitch = ModernToggleSwitch("")
            toggle.setFixedWidth(48)
            toggle.setChecked(ext_id in enabled_ids)
            toggle.toggled.connect(lambda checked, eid=ext_id: self._on_ext_toggled_live(eid, checked))
            self.ext_toggles[ext_id] = toggle
            r_layout.addWidget(toggle)

            btn_select: QPushButton = QPushButton(
                f"{manifest.get('name', ext_id)}  ·  [{manifest.get('type', 'utility')}]"
            )
            btn_select.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_select.setStyleSheet(
                "QPushButton { text-align: left; background: transparent; color: #f8fafc; "
                "font-size: 12px; font-weight: 600; border: none; padding: 4px; }"
                "QPushButton:hover { color: #38bdf8; }"
            )
            btn_select.clicked.connect(lambda checked=False, eid=ext_id: self._inspect_extension(eid))
            r_layout.addWidget(btn_select, 1)

            self.ext_list_layout.addWidget(row_frame)

        self.ext_list_layout.addStretch()
        if first_id is not None:
            self._inspect_extension(first_id)

    def _on_ext_toggled_live(self, ext_id: str, enabled: bool) -> None:
        # Immediately triggers enable_extension (on_active) or disable_extension (on_deactive)
        from core.extension_manager import extension_manager
        if enabled:
            extension_manager.enable_extension(ext_id)
        else:
            extension_manager.disable_extension(ext_id)

    def _inspect_extension(self, ext_id: str) -> None:
        from core.extension_manager import extension_manager
        manifest = extension_manager.get_all_extensions().get(ext_id)
        if not manifest:
            return
        self._selected_ext_id = ext_id
        self.lbl_ext_title.setText(f"{manifest.get('name', ext_id)} (v{manifest.get('version', '1.0.0')})")
        author: str = str(manifest.get("author", "Zigatronz"))
        persist: bool = bool(manifest.get("persist_chat", True))
        desc: str = str(manifest.get("description", ""))
        self.lbl_ext_meta.setText(
            f"ID: {ext_id}  ·  Author: {author}  ·  Persist Chat: {persist}\n{desc}"
        )

        self.combo_ext_cat_assign.blockSignals(True)
        self.combo_ext_cat_assign.setCurrentText(str(manifest.get("type", "utility")))
        self.combo_ext_cat_assign.blockSignals(False)

        self.list_ext_tools.clear()
        for t_def in manifest.get("tools", []):
            func = t_def.get("function", {})
            t_name = func.get("name", "unnamed")
            t_desc = func.get("description", "")
            params = list(func.get("parameters", {}).get("properties", {}).keys())
            item_text = f"• {t_name}({', '.join(params)})\n  {t_desc}"
            self.list_ext_tools.addItem(QListWidgetItem(item_text))

    def _on_ext_category_changed(self, new_cat: str) -> None:
        if not self._selected_ext_id or not new_cat.strip():
            return
        from core.extension_manager import extension_manager
        if extension_manager.update_extension_category(self._selected_ext_id, new_cat):
            self._populate_extensions_list()
            self._inspect_extension(self._selected_ext_id)

    def _add_custom_category(self) -> None:
        new_cat: str = self.edit_new_cat.text().strip().lower()
        if not new_cat:
            return
        settings = load_settings()
        cats: List[str] = list(settings.get("custom_categories", ["entertainment", "utility", "productivity", "system"]))
        if new_cat not in cats:
            cats.append(new_cat)
            settings["custom_categories"] = cats
            save_settings(settings)
        self.edit_new_cat.clear()
        self._populate_extensions_list()

    def _open_selected_ext_folder(self) -> None:
        from core.extension_manager import extension_manager
        if not self._selected_ext_id:
            return
        manifest = extension_manager.get_all_extensions().get(self._selected_ext_id)
        if manifest and "_folder" in manifest:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(manifest["_folder"])))

    def _open_selected_ext_userdata(self) -> None:
        from core.extension_manager import get_userdata_path
        if not self._selected_ext_id:
            return
        u_path = get_userdata_path(self._selected_ext_id)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(u_path)))

    def _reload_extensions_now(self) -> None:
        from core.extension_manager import extension_manager, extension_watcher
        summary: Dict[str, Any] = extension_manager.reload_extensions()
        extension_watcher.refresh_watched_paths()
        self._populate_extensions_list()
        settings_notifier.all_settings_reloaded.emit()
        notification_manager.notify(
            "Extensions Reloaded",
            f"Refreshed {summary.get('total', 0)} extension(s) ({summary.get('active', 0)} active).",
            level="notify",
        )

    def _open_create_extension_wizard(self) -> None:
        from core.create_extension import CreateExtensionDialog
        wiz = CreateExtensionDialog(parent=self)
        wiz.extension_created.connect(lambda _eid: self._populate_extensions_list())
        wiz.exec()

    def _create_mesh_tab(self) -> QWidget:
        # Dedicated Peer-to-Peer Mesh & Peers management tab (ethorax_mesh_feature_specification.md)
        from core.mesh import mesh_manager

        widget: QWidget = QWidget()
        root_vbox: QVBoxLayout = QVBoxLayout(widget)
        root_vbox.setSpacing(10)

        # Top identity + toggles card
        top_frame: QFrame = QFrame()
        top_frame.setObjectName("meshTopCard")
        top_frame.setStyleSheet(
            "QFrame#meshTopCard { background-color: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px; }"
        )
        top_vbox: QVBoxLayout = QVBoxLayout(top_frame)
        top_vbox.setContentsMargins(12, 10, 12, 10)
        top_vbox.setSpacing(8)

        toggles_row: QHBoxLayout = QHBoxLayout()
        self.toggle_mesh_enabled: ModernToggleSwitch = ModernToggleSwitch("Enable Peer-to-Peer Mesh")
        toggles_row.addWidget(self.toggle_mesh_enabled)
        self.toggle_mesh_discovery: ModernToggleSwitch = ModernToggleSwitch("Enable LAN Discovery")
        toggles_row.addWidget(self.toggle_mesh_discovery)
        toggles_row.addStretch()
        top_vbox.addLayout(toggles_row)

        id_row: QHBoxLayout = QHBoxLayout()
        id_row.addWidget(QLabel("This Device Name:"))
        self.edit_mesh_node_name: QLineEdit = QLineEdit()
        self.edit_mesh_node_name.setPlaceholderText(socket.gethostname())
        id_row.addWidget(self.edit_mesh_node_name, 1)

        node_id, _ = mesh_manager.get_node_identity()
        status_tag: str = (
            f"Port {mesh_manager.active_mesh_port} · ID {node_id[:8]}"
            if mesh_manager.is_running()
            else f"Stopped · ID {node_id[:8]}"
        )
        self.lbl_mesh_node_meta: QLabel = QLabel(status_tag)
        self.lbl_mesh_node_meta.setStyleSheet(
            "color: #38bdf8; font-family: monospace; font-size: 11px; padding: 4px 8px; "
            "background: rgba(56, 189, 248, 0.12); border-radius: 5px;"
        )
        id_row.addWidget(self.lbl_mesh_node_meta)
        top_vbox.addLayout(id_row)

        action_row: QHBoxLayout = QHBoxLayout()
        btn_pair_new: QPushButton = QPushButton("Pair New Device")
        btn_pair_new.clicked.connect(lambda: self._open_mesh_pairing_dialog())
        action_row.addWidget(btn_pair_new)

        self.btn_scan_lan: QPushButton = QPushButton("Scan LAN")
        self.btn_scan_lan.setObjectName("secondaryBtn")
        self.btn_scan_lan.clicked.connect(self._trigger_mesh_lan_scan)
        action_row.addWidget(self.btn_scan_lan)

        self.lbl_mesh_scan_status: QLabel = QLabel("Zero-broker AES-128-GCM P2P Mesh")
        self.lbl_mesh_scan_status.setStyleSheet("color: #64748b; font-size: 11px;")
        action_row.addWidget(self.lbl_mesh_scan_status, 1)
        top_vbox.addLayout(action_row)

        root_vbox.addWidget(top_frame)

        # Split columns: Discovered LAN Devices (left) | Paired Peers (right)
        split_row: QHBoxLayout = QHBoxLayout()
        split_row.setSpacing(12)

        # Left column: Discovered LAN Devices
        disc_col: QVBoxLayout = QVBoxLayout()
        disc_hdr: QLabel = QLabel("Discovered LAN / Tailscale Devices")
        disc_hdr.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 700;")
        disc_col.addWidget(disc_hdr)

        disc_scroll: QScrollArea = QScrollArea()
        disc_scroll.setWidgetResizable(True)
        disc_scroll.setStyleSheet("background: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px;")
        self.mesh_disc_container: QWidget = QWidget()
        self.mesh_disc_layout: QVBoxLayout = QVBoxLayout(self.mesh_disc_container)
        self.mesh_disc_layout.setContentsMargins(8, 8, 8, 8)
        self.mesh_disc_layout.setSpacing(6)
        disc_scroll.setWidget(self.mesh_disc_container)
        disc_col.addWidget(disc_scroll, 1)
        split_row.addLayout(disc_col, 4)

        # Right column: Paired Peers
        paired_col: QVBoxLayout = QVBoxLayout()
        paired_hdr: QLabel = QLabel("Paired Peers (Dynamic IP Routing · AES-128-GCM)")
        paired_hdr.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 700;")
        paired_col.addWidget(paired_hdr)

        paired_scroll: QScrollArea = QScrollArea()
        paired_scroll.setWidgetResizable(True)
        paired_scroll.setStyleSheet("background: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 8px;")
        self.mesh_paired_container: QWidget = QWidget()
        self.mesh_paired_layout: QVBoxLayout = QVBoxLayout(self.mesh_paired_container)
        self.mesh_paired_layout.setContentsMargins(8, 8, 8, 8)
        self.mesh_paired_layout.setSpacing(6)
        paired_scroll.setWidget(self.mesh_paired_container)
        paired_col.addWidget(paired_scroll, 1)
        split_row.addLayout(paired_col, 6)

        root_vbox.addLayout(split_row, 1)

        self._mesh_scan_worker: Optional[Any] = None
        mesh_manager.peers_updated.connect(self._refresh_mesh_lists)
        self._refresh_mesh_lists()
        return widget

    def _open_mesh_pairing_dialog(
        self,
        prefill_ip: str = "",
        prefill_port: int = 11435,
        start_on_connect: bool = False,
    ) -> None:
        dlg = MeshPairingDialog(
            parent=self,
            prefill_ip=prefill_ip,
            prefill_port=prefill_port,
            start_on_connect=start_on_connect,
        )
        dlg.exec()
        self._refresh_mesh_lists()

    def _trigger_mesh_lan_scan(self) -> None:
        from core.mesh import mesh_manager, MeshScanWorker
        self.btn_scan_lan.setEnabled(False)
        self.lbl_mesh_scan_status.setText("Scanning RFC1918 LAN & Tailscale ports 11435–11438...")
        worker = MeshScanWorker(mesh_manager, parent=self)
        self._mesh_scan_worker = worker
        worker.scan_completed.connect(self._on_mesh_scan_completed)
        worker.start()

    def _on_mesh_scan_completed(self, discovered: List[Dict[str, Any]]) -> None:
        self.btn_scan_lan.setEnabled(True)
        self.lbl_mesh_scan_status.setText(f"Scan finished: {len(discovered)} Ethorax peer(s) discovered.")
        self._refresh_mesh_lists()

    def _refresh_mesh_lists(self) -> None:
        from core.mesh import mesh_manager

        # Clear discovered list
        while self.mesh_disc_layout.count() > 0:
            item = self.mesh_disc_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

        discovered: List[Dict[str, Any]] = mesh_manager.get_discovered_nodes()
        if not discovered:
            empty_d: QLabel = QLabel("No LAN devices discovered yet.\nClick 'Scan LAN' to probe local peers.")
            empty_d.setWordWrap(True)
            empty_d.setStyleSheet("color: #64748b; font-size: 11px; font-style: italic; padding: 6px;")
            self.mesh_disc_layout.addWidget(empty_d)
        else:
            for node in discovered:
                card: QFrame = QFrame()
                card.setStyleSheet(
                    "QFrame { background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07); border-radius: 6px; }"
                )
                row: QHBoxLayout = QHBoxLayout(card)
                row.setContentsMargins(8, 6, 8, 6)
                row.setSpacing(6)

                col: QVBoxLayout = QVBoxLayout()
                col.setSpacing(1)
                n_lbl: QLabel = QLabel(str(node.get("hostname", "Ethorax-Peer")))
                n_lbl.setStyleSheet("color: #f8fafc; font-size: 12px; font-weight: 600; border: none;")
                col.addWidget(n_lbl)
                sub_lbl: QLabel = QLabel(f"{node.get('ip')}:{node.get('port')} · {str(node.get('node_id', ''))[:8]}")
                sub_lbl.setStyleSheet("color: #64748b; font-size: 10px; font-family: monospace; border: none;")
                col.addWidget(sub_lbl)
                row.addLayout(col, 1)

                if node.get("paired"):
                    tag: QLabel = QLabel("Paired")
                    tag.setStyleSheet("color: #10b981; font-size: 10px; font-weight: 700; border: none;")
                    row.addWidget(tag)
                else:
                    btn_pair: QPushButton = QPushButton("Pair")
                    btn_pair.setFixedHeight(26)
                    btn_pair.clicked.connect(
                        lambda checked=False, ip=str(node["ip"]), port=int(node["port"]): self._open_mesh_pairing_dialog(
                            prefill_ip=ip,
                            prefill_port=port,
                            start_on_connect=True,
                        )
                    )
                    row.addWidget(btn_pair)

                self.mesh_disc_layout.addWidget(card)
        self.mesh_disc_layout.addStretch()

        # Clear paired list
        while self.mesh_paired_layout.count() > 0:
            item = self.mesh_paired_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

        paired_peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()
        if not paired_peers:
            empty_p: QLabel = QLabel("No paired peers yet.\nClick 'Pair New Device' to establish an encrypted link.")
            empty_p.setWordWrap(True)
            empty_p.setStyleSheet("color: #64748b; font-size: 11px; font-style: italic; padding: 6px;")
            self.mesh_paired_layout.addWidget(empty_p)
        else:
            for peer in paired_peers:
                nid: str = str(peer["node_id"])
                dname: str = str(peer["display_name"])
                is_online: bool = bool(peer["online"])
                status_text: str = f"Online ({peer['ip']}:{peer['port']})" if is_online else "Offline"
                status_color: str = "#10b981" if is_online else "#64748b"

                p_card: QFrame = QFrame()
                p_card.setStyleSheet(
                    "QFrame { background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.08); border-radius: 6px; }"
                )
                p_vbox: QVBoxLayout = QVBoxLayout(p_card)
                p_vbox.setContentsMargins(8, 6, 8, 6)
                p_vbox.setSpacing(4)

                top_r: QHBoxLayout = QHBoxLayout()
                name_lbl: QLabel = QLabel(dname)
                name_lbl.setStyleSheet("color: #f8fafc; font-size: 12px; font-weight: 700; border: none;")
                top_r.addWidget(name_lbl, 1)
                st_lbl: QLabel = QLabel(f"● {status_text}")
                st_lbl.setStyleSheet(f"color: {status_color}; font-size: 10px; font-family: monospace; font-weight: 700; border: none;")
                top_r.addWidget(st_lbl)
                p_vbox.addLayout(top_r)

                id_lbl: QLabel = QLabel(f"Node ID: {nid}")
                id_lbl.setStyleSheet("color: #64748b; font-size: 9px; font-family: monospace; border: none;")
                p_vbox.addWidget(id_lbl)

                btns_r: QHBoxLayout = QHBoxLayout()
                btns_r.setSpacing(6)

                btn_ren: QPushButton = QPushButton("Rename")
                btn_ren.setObjectName("secondaryBtn")
                btn_ren.setFixedHeight(24)
                btn_ren.clicked.connect(lambda checked=False, p_id=nid, cur=dname: self._rename_mesh_peer(p_id, cur))
                btns_r.addWidget(btn_ren)

                btn_ping: QPushButton = QPushButton("Test Ping")
                btn_ping.setObjectName("secondaryBtn")
                btn_ping.setFixedHeight(24)
                btn_ping.clicked.connect(lambda checked=False, p_id=nid, cur=dname: self._ping_mesh_peer(p_id, cur))
                btns_r.addWidget(btn_ping)

                btn_rm: QPushButton = QPushButton("Remove")
                btn_rm.setFixedHeight(24)
                btn_rm.setStyleSheet(
                    "QPushButton { background: rgba(239, 68, 68, 0.22); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.4); border-radius: 5px; padding: 2px 10px; font-size: 11px; }"
                    "QPushButton:hover { background: rgba(239, 68, 68, 0.45); color: #ffffff; }"
                )
                btn_rm.clicked.connect(lambda checked=False, p_id=nid: self._remove_mesh_peer(p_id))
                btns_r.addWidget(btn_rm)
                btns_r.addStretch()

                p_vbox.addLayout(btns_r)
                self.mesh_paired_layout.addWidget(p_card)

        self.mesh_paired_layout.addStretch()

    def _rename_mesh_peer(self, node_id: str, current_name: str) -> None:
        from core.mesh import mesh_manager
        new_name, ok = QInputDialog.getText(self, "Rename Mesh Peer", "Display name:", text=current_name)
        if ok and new_name.strip():
            mesh_manager.rename_peer(node_id, new_name.strip())
            self._refresh_mesh_lists()

    def _ping_mesh_peer(self, node_id: str, display_name: str) -> None:
        from core.mesh import mesh_manager
        ok, msg = mesh_manager.ping_peer(node_id)
        notification_manager.notify(
            title=f"Mesh Ping: {display_name}",
            message=msg,
            level="notify" if ok else "warning",
        )
        self._refresh_mesh_lists()

    def _remove_mesh_peer(self, node_id: str) -> None:
        from core.mesh import mesh_manager
        mesh_manager.remove_peer(node_id)
        self._refresh_mesh_lists()

    def _create_about_tab(self) -> QWidget:
        # About Ethorax tab crediting Zigatronz and outlining vision, aim, and motto
        meta: Dict[str, Any] = get_app_metadata()
        widget: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(widget)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        # Brand image
        logo_lbl: QLabel = QLabel()
        pix: QPixmap = load_svg_pixmap(BRAND_WORDMARK_PATH, width=200)
        if not pix.isNull():
            logo_lbl.setPixmap(pix)
        else:
            logo_lbl.setText(meta.get("name", "Ethorax"))
            logo_lbl.setStyleSheet("font-size: 24px; font-weight: 800; color: #38bdf8;")
        layout.addWidget(logo_lbl)

        ver_dev_lbl: QLabel = QLabel(
            f"Version {meta.get('version', '1.0.0')}   ·   Architected & Developed by {meta.get('developer', 'Zigatronz')}"
        )
        ver_dev_lbl.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 700;")
        layout.addWidget(ver_dev_lbl)

        motto_lbl: QLabel = QLabel(f'“{meta.get("motto", "At your service. Zero-overhead intelligence at the speed of thought.")}”')
        motto_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-style: italic;")
        layout.addWidget(motto_lbl)

        about_card: QFrame = QFrame()
        about_card.setObjectName("aboutCard")
        about_card.setStyleSheet(
            "QFrame#aboutCard { background-color: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 10px; }"
        )
        card_vbox: QVBoxLayout = QVBoxLayout(about_card)
        card_vbox.setContentsMargins(14, 14, 10, 14)
        card_vbox.setSpacing(8)

        about_scroll: QScrollArea = QScrollArea()
        about_scroll.setWidgetResizable(True)
        about_scroll.setFrameShape(QFrame.Shape.NoFrame)
        about_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        about_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        about_scroll.setAutoFillBackground(False)
        about_scroll.viewport().setAutoFillBackground(False)
        about_scroll.viewport().setStyleSheet("background: transparent; background-color: transparent; border: none;")
        about_scroll.setStyleSheet(
            "QScrollArea { background: transparent; background-color: transparent; border: none; }\n"
            + MODERN_SCROLLBAR_QSS
        )

        about_html: str = (
            "<b>What Ethorax Does:</b><br/>"
            "Ethorax is a stealthy, zero-CPU global hotkey command overlay and local AI productivity launcher "
            "for Windows and Linux. It combines an instant algorithmic Quick Launch bar with a Dual-Model "
            "Ollama pipeline: a speculative Small Language Model (SLM) filters candidate tools in real time "
            "as you type, while the Main LLM executes commands with minimal token overhead.<br/><br/>"
            "<b>What It Is Used For:</b><br/>"
            "Instant desktop automation, natural-language tool execution, custom PySide6 utility widgets, "
            "and sandboxed plugin workflows without cloud latency or privacy trade-offs.<br/><br/>"
            "<b>Aim & Vision:</b><br/>"
            "To empower developers and power users with a modular, local-first AI operating layer where "
            "every feature is an isolated plugin and every keystroke responds at native speed.<br/><br/>"
            "<b>Developer:</b> Zigatronz"
        )
        self.body_lbl: QLabel = QLabel(about_html)
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.body_lbl.setStyleSheet(
            "color: #cbd5e1; font-size: 12px; line-height: 1.5; background: transparent; border: none; padding-right: 6px;"
        )
        about_scroll.setWidget(self.body_lbl)
        card_vbox.addWidget(about_scroll, 1)

        layout.addWidget(about_card, 1)
        return widget

    def _load_current_values(self) -> None:
        # Populates UI controls with current settings from disk
        settings: Dict[str, Any] = load_settings()

        self.edit_username.setText(str(settings.get("username", get_os_username())))
        self.edit_hotkey.setText(str(settings.get("global_hotkey", "Alt+Space")))

        log_lvl: str = str(settings.get("log_level", "INFO")).upper()
        self.combo_log_level.setCurrentText(log_lvl)

        theme_id: str = str(settings.get("theme", "glassmorphic_dark"))
        for idx in range(self.combo_theme.count()):
            if self.combo_theme.itemData(idx) == theme_id:
                self.combo_theme.setCurrentIndex(idx)
                break

        notif_style: str = str(settings.get("notification_style", "ethorax")).lower()
        for idx in range(self.combo_notif_style.count()):
            if self.combo_notif_style.itemData(idx) == notif_style:
                self.combo_notif_style.setCurrentIndex(idx)
                break

        self.toggle_new_chat.setChecked(bool(settings.get("new_chat_on_open", False)))
        self.toggle_notif_sound.setChecked(bool(settings.get("notification_sound_enabled", True)))

        self.edit_host.setText(str(settings.get("ollama_host", "127.0.0.1")))
        self.spin_port.setValue(int(settings.get("ollama_port", 11434)))

        main_model: str = get_configured_main_model(settings)
        if main_model and self.combo_main_model.findText(main_model) == -1:
            self.combo_main_model.addItem(main_model)
        self.combo_main_model.setCurrentText(main_model)

        slm_model: str = get_configured_slm_model(settings)
        if slm_model and self.combo_slm_model.findText(slm_model) == -1:
            self.combo_slm_model.addItem(slm_model)
        self.combo_slm_model.setCurrentText(slm_model)

        vlm_model: str = get_configured_vlm_model(settings)
        if vlm_model and self.combo_vlm_model.findText(vlm_model) == -1:
            self.combo_vlm_model.addItem(vlm_model)
        self.combo_vlm_model.setCurrentText(vlm_model)

        self.spin_debounce.setValue(int(settings.get("slm_debounce_ms", 500)))
        self.spin_ql_max.setValue(int(settings.get("quick_launch_max_suggestions", 5)))
        self.spin_splash_duration.setValue(int(settings.get("startup_splash_duration_ms", 1000)))

        # Populate SearXNG controls & live status
        self.toggle_searxng_enabled.setChecked(bool(settings.get("searxng_enabled", False)))
        self.edit_searxng_url.setText(str(settings.get("searxng_url", "")).strip())
        try:
            from core.searxng import searxng_manager
            if searxng_manager.is_available():
                self.lbl_searxng_status.setText(f"● Active: {searxng_manager.get_active_url()}")
                self.lbl_searxng_status.setStyleSheet("color: #10b981; font-size: 11px; font-family: monospace; font-weight: 700; border: none;")
            else:
                self.lbl_searxng_status.setText("○ Inactive")
                self.lbl_searxng_status.setStyleSheet("color: #94a3b8; font-size: 11px; font-family: monospace; border: none;")
        except Exception:
            self.lbl_searxng_status.setText("○ Inactive")

        # Populate Mesh & Peers controls
        self.toggle_mesh_enabled.setChecked(bool(settings.get("mesh_enabled", True)))
        self.toggle_mesh_discovery.setChecked(bool(settings.get("mesh_discovery_enabled", True)))
        self.edit_mesh_node_name.setText(str(settings.get("mesh_node_name", "") or socket.gethostname()))

        enabled_list: List[str] = list(settings.get("enabled_extensions", []))
        for ext_id, toggle in self.ext_toggles.items():
            toggle.blockSignals(True)
            toggle.setChecked(ext_id in enabled_list)
            toggle.blockSignals(False)

    def _save_and_close(self) -> None:
        # Collects form fields, saves to settings.json, refreshes logger & theme, and emits signal
        current: Dict[str, Any] = load_settings()

        current["username"] = self.edit_username.text().strip() or get_os_username()
        current["global_hotkey"] = self.edit_hotkey.text().strip() or "Alt+Space"
        current["log_level"] = self.combo_log_level.currentText().upper()
        current["theme"] = str(self.combo_theme.currentData() or "glassmorphic_dark")
        current["notification_style"] = str(self.combo_notif_style.currentData() or "ethorax")
        current["new_chat_on_open"] = self.toggle_new_chat.isChecked()
        current["notification_sound_enabled"] = self.toggle_notif_sound.isChecked()
        current["startup_splash_duration_ms"] = self.spin_splash_duration.value()

        current["ollama_host"] = self.edit_host.text().strip() or "127.0.0.1"
        current["ollama_port"] = self.spin_port.value()
        current["main_model"] = self.combo_main_model.currentText().strip() or get_configured_main_model(current)
        current["slm_model"] = self.combo_slm_model.currentText().strip() or get_configured_slm_model(current)
        current["vlm_model"] = self.combo_vlm_model.currentText().strip()
        current["slm_debounce_ms"] = self.spin_debounce.value()
        current["quick_launch_max_suggestions"] = self.spin_ql_max.value()

        searx_enabled: bool = self.toggle_searxng_enabled.isChecked()
        searx_url: str = self.edit_searxng_url.text().strip().rstrip("/")
        current["searxng_enabled"] = searx_enabled
        current["searxng_url"] = searx_url

        current["mesh_enabled"] = self.toggle_mesh_enabled.isChecked()
        current["mesh_discovery_enabled"] = self.toggle_mesh_discovery.isChecked()
        current["mesh_node_name"] = self.edit_mesh_node_name.text().strip() or socket.gethostname()

        active_exts: List[str] = [
            ext_id for ext_id, toggle in self.ext_toggles.items() if toggle.isChecked()
        ]
        current["enabled_extensions"] = active_exts

        save_settings(current)
        refresh_logger_level(current["log_level"])

        # Synchronize SearXNG runtime availability if toggled or manually configured
        try:
            from core.searxng import searxng_manager
            ok_sx, msg_sx = searxng_manager.configure_manual_url(searx_url, enabled=searx_enabled)
            if searx_enabled and searx_url and not ok_sx:
                notification_manager.notify(
                    title="SearXNG Validation Failed",
                    message=msg_sx,
                    level="warning",
                )
        except Exception as exc:
            logger.warning(f"Failed to sync SearXNG settings: {exc}")

        # Synchronize Mesh identity cache and server running state live
        from core.mesh import mesh_manager
        mesh_manager.invalidate_identity_cache()
        if current["mesh_enabled"] and not mesh_manager.is_running():
            mesh_manager.start()
        elif not current["mesh_enabled"] and mesh_manager.is_running():
            mesh_manager.stop()

        settings_notifier.all_settings_reloaded.emit()
        self.settings_saved.emit()
        self.accept()
