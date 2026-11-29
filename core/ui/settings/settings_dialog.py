from __future__ import annotations
from datetime import datetime
import socket
from typing import Any, Dict, List, Optional, Union
from PySide6.QtCore import Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidgetItem,
    QPushButton,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from core.logger import logger, refresh_logger_level
from core.notification import (
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    notification_manager,
)
from core.theme import build_base_qss, color_with_alpha, get_colors, theme_manager
from core.ui.settings.config_store import (
    get_configured_address,
    get_configured_main_model,
    get_configured_slm_model,
    get_configured_tool_filter_model,
    get_configured_vlm_model,
    get_os_username,
    load_settings,
    save_settings,
    settings_notifier,
    sync_start_with_os,
)
from core.ui.settings.dialogs import (
    MemoryEditorDialog,
    MeshPairingDialog,
    TaskEditorDialog,
)
from core.ui.settings.tab_about import build_about_tab
from core.ui.settings.tab_extensions import build_extensions_tab
from core.ui.settings.tab_general import build_general_tab
from core.ui.settings.tab_memory import build_memory_tab
from core.ui.settings.tab_mesh import build_mesh_tab
from core.ui.settings.tab_models import build_models_tab
from core.ui.settings.tab_prompt_overlay import build_prompt_overlay_tab
from core.ui.settings.tab_tasks import build_tasks_tab
from core.ui.settings.tab_theme import build_theme_tab
from core.ui.widgets import ModernToggleSwitch, clear_layout, style_combobox_popup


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
        self.resize(960, 660)
        self.setMinimumSize(680, 520)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self.ext_toggles: Dict[str, ModernToggleSwitch] = {}
        self._selected_ext_id: Optional[str] = None
        self._models_fetch_worker: Optional[Any] = None
        self._mesh_ping_workers: List[Any] = []
        self._memory_sort_col: int = 2
        self._memory_sort_desc: bool = True
        self._searxng_status_state: str = "muted"

        self._init_ui()
        self._load_current_values()
        self._fetch_ollama_models_async()

        settings_notifier.all_settings_reloaded.connect(self._load_current_values)
        theme_manager.theme_changed.connect(self._apply_theme_styles)
        try:
            from core.tasks import task_engine

            task_engine.tasks_changed.connect(self._refresh_tasks_list)
        except Exception as exc:
            logger.debug(f"Could not bind task_engine signal in SettingsDialog: {exc}")
        try:
            from core.memory import memory_engine

            memory_engine.memories_changed.connect(self._refresh_memories_list)
            memory_engine.optimization_finished.connect(self._on_memory_optimization_finished)
        except Exception as exc:
            logger.debug(f"Could not bind memory_engine signal in SettingsDialog: {exc}")

        if resolved_tab:
            self.select_tab_by_key(resolved_tab)

    def select_tab_by_key(self, tab_key: str) -> None:
        mapping: Dict[str, int] = {
            "general": 0,
            "theme": 1,
            "themes": 1,
            "models": 2,
            "ollama": 2,
            "quick_launch": 3,
            "quicklaunch": 3,
            "extensions": 4,
            "mesh": 5,
            "peers": 5,
            "tasks": 6,
            "memory": 7,
            "about": 8,
        }
        idx: int = mapping.get(tab_key.strip().lower(), 0)
        self.tabs.setCurrentIndex(idx)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        theme_manager.play_sound("ui_pop")
        center_widget_on_cursor_screen(self)

    def _set_searxng_status(self, text: str, state: str = "muted") -> None:
        self._searxng_status_state = state
        if hasattr(self, "lbl_searxng_status"):
            self.lbl_searxng_status.setText(text)
            self._apply_searxng_status_style()

    def _apply_searxng_status_style(self, colors: Optional[Dict[str, str]] = None) -> None:
        if not hasattr(self, "lbl_searxng_status"):
            return
        c: Dict[str, str] = colors if colors is not None else get_colors()
        state: str = getattr(self, "_searxng_status_state", "muted")
        color_map: Dict[str, str] = {
            "success": c["success"],
            "warning": c["warning"],
            "error": c["error"],
            "muted": c["text_muted"],
        }
        fg: str = color_map.get(state, c["text_muted"])
        weight: str = "700" if state in ("success", "warning", "error") else "500"
        self.lbl_searxng_status.setStyleSheet(
            f"color: {fg}; font-size: 11px; font-family: monospace; font-weight: {weight}; border: none;"
        )

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        # Applies the active algorithmic OKLCH theme stylesheet across all SettingsDialog tabs and sub-widgets
        c: Dict[str, str] = get_colors()
        accent_border: str = color_with_alpha(c["accent"], 0.30)
        extra_qss: str = f"""
QTabBar::tab:hover {{
    background: {c["bg_card"]};
    color: {c["text_primary"]};
}}
QToolTip {{
    background-color: {c["bg_elevated"]};
    color: {c["text_primary"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 4px;
    padding: 4px 8px;
}}
QAbstractScrollArea::corner {{
    background: transparent;
}}
QWidget#settingsTabPage,
QWidget#settingsTransparentBody,
QWidget#settingsTransparentViewport,
QScrollArea#settingsTransparentScroll {{
    background: transparent;
    background-color: transparent;
    border: none;
}}
QScrollArea#settingsInsetScroll {{
    background-color: {c["bg_canvas"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
}}
QWidget#settingsInsetViewport {{
    background-color: {c["bg_canvas"]};
    border: none;
}}
QFrame#settingsSubCard {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    padding: 10px;
}}
QFrame#settingsSectionCard {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
}}
QFrame#searxSettingsCard,
QFrame#deepResearchSettingsCard {{
    background-color: {c["bg_surface"]};
    border: 1px solid {accent_border};
    border-radius: 8px;
    padding: 8px;
}}
QFrame#aboutCard {{
    background-color: {c["bg_canvas"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
}}
QFrame#meshTopCard,
QFrame#detailFrame {{
    background-color: {c["bg_canvas"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
}}
QFrame#settingsListRow {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border_subtle"]};
    border-radius: 6px;
}}
QFrame#settingsListRow:hover {{
    border: 1px solid {c["border"]};
}}
QFrame#themeListRowSelected {{
    background-color: {c["bg_elevated"]};
    border: 1px solid {c["border_strong"]};
    border-radius: 6px;
}}
QFrame#themeListRowActive {{
    background-color: {c["accent_muted"]};
    border: 1px solid {c["accent"]};
    border-radius: 6px;
}}
QFrame#themeSwatchCard {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border_subtle"]};
    border-radius: 6px;
}}
QLabel#themeActivePill {{
    background-color: {c["primary"]};
    color: {c["on_primary"]};
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 9px;
    font-weight: 700;
    font-family: monospace;
    border: none;
}}
QPushButton#themeListSelectActiveBtn {{
    text-align: left;
    background: transparent;
    color: {c["accent_bright"]};
    font-size: 12px;
    font-weight: 700;
    border: none;
    padding: 4px;
}}
QPushButton#themeListSelectActiveBtn:hover {{
    background: transparent;
    color: {c["text_primary"]};
}}
QLabel#settingsDialogTitle {{
    font-size: 17px;
    font-weight: 700;
    color: {c["accent"]};
    border: none;
}}
QLabel#aboutLogoFallback {{
    font-size: 24px;
    font-weight: 800;
    color: {c["accent"]};
    border: none;
}}
QLabel#detailAccentTitle {{
    color: {c["accent"]};
    font-size: 15px;
    font-weight: 700;
    border: none;
}}
QLabel#sectionAccentTitle,
QLabel#accentSubtitleLabel {{
    color: {c["accent"]};
    font-size: 13px;
    font-weight: 700;
    border: none;
}}
QLabel#accentBadgeLabel {{
    color: {c["accent"]};
    font-family: monospace;
    font-size: 11px;
    font-weight: 600;
    padding: 4px 8px;
    background-color: {c["accent_muted"]};
    border: 1px solid {accent_border};
    border-radius: 5px;
}}
QLabel#sectionSubHeader {{
    color: {c["text_primary"]};
    font-size: 12px;
    font-weight: 700;
    border: none;
}}
QLabel#secondaryBodyLabel {{
    color: {c["text_secondary"]};
    font-size: 12px;
    border: none;
}}
QLabel#aboutBodyLabel {{
    color: {c["text_secondary"]};
    font-size: 12px;
    line-height: 1.5;
    background: transparent;
    border: none;
    padding-right: 12px;
}}
QLabel#mutedDescLabel {{
    color: {c["text_muted"]};
    font-size: 12px;
    border: none;
}}
QLabel#italicMutedLabel {{
    color: {c["text_muted"]};
    font-size: 12px;
    font-style: italic;
    border: none;
}}
QLabel#hintLabel,
QLabel#mutedSmallLabel {{
    color: {c["text_muted"]};
    font-size: 11px;
    border: none;
}}
QLabel#emptyItalicLabel {{
    color: {c["text_muted"]};
    font-size: 11px;
    font-style: italic;
    padding: 6px;
    border: none;
}}
QLabel#listItemTitle {{
    color: {c["text_primary"]};
    font-size: 12px;
    font-weight: 600;
    border: none;
}}
QLabel#listItemTitleBold {{
    color: {c["text_primary"]};
    font-size: 12px;
    font-weight: 700;
    border: none;
}}
QLabel#listItemMonoMeta {{
    color: {c["text_muted"]};
    font-size: 10px;
    font-family: monospace;
    border: none;
}}
QLabel#listItemMonoSmall {{
    color: {c["text_muted"]};
    font-size: 9px;
    font-family: monospace;
    border: none;
}}
QLabel#statusSuccessLabel {{
    color: {c["success"]};
    font-size: 10px;
    font-family: monospace;
    font-weight: 700;
    border: none;
}}
QLabel#statusMutedLabel {{
    color: {c["text_muted"]};
    font-size: 10px;
    font-family: monospace;
    font-weight: 700;
    border: none;
}}
QListWidget#extToolsList {{
    background-color: {c["bg_surface"]};
    border: 1px solid {c["border"]};
    border-radius: 6px;
    color: {c["text_primary"]};
    font-size: 11px;
    padding: 4px;
}}
QListWidget#extToolsList::item {{
    padding: 4px 6px;
    border-radius: 4px;
}}
QListWidget#extToolsList::item:selected {{
    background-color: {c["accent_muted"]};
    color: {c["text_primary"]};
}}
QListWidget#extToolsList::item:hover {{
    background-color: {c["bg_elevated"]};
}}
QTableWidget#settingsDataTable {{
    background-color: {c["bg_input"]};
    border: 1px solid {c["border"]};
    border-radius: 8px;
    gridline-color: {c["border_subtle"]};
    color: {c["text_primary"]};
    selection-background-color: {c["accent_muted"]};
    selection-color: {c["text_primary"]};
}}
QTableWidget#settingsDataTable QHeaderView::section {{
    background-color: {c["bg_elevated"]};
    color: {c["text_secondary"]};
    padding: 6px;
    border: none;
    border-bottom: 1px solid {c["border_subtle"]};
    font-weight: 600;
    font-size: 11px;
}}
QTableWidget#settingsDataTable QTableCornerButton::section {{
    background-color: {c["bg_elevated"]};
    border: none;
}}
QTableWidget#settingsDataTable::item:selected {{
    background-color: {c["accent_muted"]};
    color: {c["text_primary"]};
}}
QPushButton#extListSelectBtn {{
    text-align: left;
    background: transparent;
    color: {c["text_primary"]};
    font-size: 12px;
    font-weight: 600;
    border: none;
    padding: 4px;
}}
QPushButton#extListSelectBtn:hover {{
    background: transparent;
    color: {c["accent"]};
}}
QPushButton#compactPrimaryBtn {{
    background-color: {c["primary"]};
    color: {c["on_primary"]};
    border: none;
    border-radius: 5px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#compactPrimaryBtn:hover {{
    background-color: {c["primary_hover"]};
}}
QPushButton#compactSecondaryBtn {{
    background-color: {c["bg_elevated"]};
    color: {c["text_primary"]};
    border: 1px solid {c["border"]};
    border-radius: 5px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#compactSecondaryBtn:hover {{
    background-color: {c["bg_hover"]};
    color: {c["text_primary"]};
}}
QPushButton#compactDangerBtn {{
    background-color: {c["error_bg"]};
    color: {c["error"]};
    border: 1px solid {c["error_border"]};
    border-radius: 5px;
    padding: 2px 10px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#compactDangerBtn:hover {{
    background-color: {c["error_fill"]};
    color: {c["on_error"]};
}}
"""
        self.setStyleSheet(build_base_qss(colors=c, extra_qss=extra_qss))
        self._apply_searxng_status_style(c)
        for combo_attr in (
            "combo_log_level",
            "combo_notif_style",
            "combo_main_model",
            "combo_slm_model",
            "combo_tool_filter_model",
            "combo_vlm_model",
            "combo_dr_model_mode",
            "combo_ext_cat_assign",
        ):
            combo = getattr(self, combo_attr, None)
            if combo is not None:
                style_combobox_popup(combo)
        for sw in self.findChildren(ModernToggleSwitch):
            sw.update()
        if hasattr(self, "theme_manager_tab"):
            self.theme_manager_tab.refresh_themes(rescan=False)

    def _init_ui(self) -> None:
        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(12)

        header_row: QHBoxLayout = QHBoxLayout()
        self.title_label: QLabel = QLabel("Ethorax Configuration")
        self.title_label.setObjectName("settingsDialogTitle")
        header_row.addWidget(self.title_label)
        header_row.addStretch()
        root_layout.addLayout(header_row)

        self.tabs: QTabWidget = QTabWidget()
        root_layout.addWidget(self.tabs, 1)

        self.tab_general: QWidget = build_general_tab(self)
        self.tabs.addTab(self.tab_general, "General")

        self.tab_theme: QWidget = build_theme_tab(self)
        self.tabs.addTab(self.tab_theme, "Themes")

        self.tab_models: QWidget = build_models_tab(self)
        self.tabs.addTab(self.tab_models, "AI && Ollama")

        self.tab_quick_launch: QWidget = build_prompt_overlay_tab(self)
        self.tabs.addTab(self.tab_quick_launch, "Prompt Overlay")

        self.tab_extensions: QWidget = build_extensions_tab(self)
        self.tabs.addTab(self.tab_extensions, "Extensions")

        self.tab_mesh: QWidget = build_mesh_tab(self)
        self.tabs.addTab(self.tab_mesh, "Mesh && Peers")

        self.tab_tasks: QWidget = build_tasks_tab(self)
        self.tabs.addTab(self.tab_tasks, "Tasks")

        self.tab_memory: QWidget = build_memory_tab(self)
        self.tabs.addTab(self.tab_memory, "Memory")

        self.tab_about: QWidget = build_about_tab(self)
        self.tabs.addTab(self.tab_about, "About")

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

        self._apply_theme_styles()

    def _fetch_ollama_models_async(self) -> None:
        from core.llm.ollama_workers import OllamaHealthCheckWorker

        host: str = self.edit_host.text().strip() or "127.0.0.1"
        port: int = self.spin_port.value() or 11434
        self.btn_refresh_models.setEnabled(False)
        self.btn_refresh_models.setText("Loading...")
        worker = OllamaHealthCheckWorker(host, port, parent=self)
        self._models_fetch_worker = worker
        worker.health_checked.connect(self._on_ollama_models_fetched)
        worker.start()

    def _on_ollama_models_fetched(self, is_healthy: bool, models: List[str], error: str) -> None:
        self.btn_refresh_models.setEnabled(True)
        self.btn_refresh_models.setText("Refresh Models")
        if not is_healthy or not models:
            logger.debug(f"Settings Ollama model fetch skipped/empty: healthy={is_healthy}, error={error}")
            return

        def _populate_combo(combo: QComboBox, include_blank: bool = True) -> None:
            current_val: str = combo.currentText().strip()
            combo.blockSignals(True)
            combo.clear()
            if include_blank:
                combo.addItem("")
            for model_name in models:
                if model_name and combo.findText(model_name) == -1:
                    combo.addItem(model_name)
            if current_val and combo.findText(current_val) == -1:
                combo.addItem(current_val)
            combo.setCurrentText(current_val)
            combo.blockSignals(False)

        _populate_combo(self.combo_main_model, include_blank=True)
        _populate_combo(self.combo_slm_model, include_blank=True)
        _populate_combo(self.combo_tool_filter_model, include_blank=True)
        _populate_combo(self.combo_vlm_model, include_blank=True)

    def _ping_searxng_now(self) -> None:
        from core.searxng import SearxngPingWorker, searxng_manager

        raw_url: str = self.edit_searxng_url.text().strip() or searxng_manager.get_active_url()
        if not raw_url:
            notification_manager.notify(
                title="SearXNG URL Required",
                message="Enter a SearXNG URL (e.g. http://127.0.0.1:8080) or click Scan Localhost & LAN first.",
                level="warning",
            )
            return

        if hasattr(self, "btn_ping_searxng"):
            self.btn_ping_searxng.setEnabled(False)
            self.btn_ping_searxng.setText("Pinging...")
        self._set_searxng_status(f"● Pinging {raw_url}...", "warning")

        worker = SearxngPingWorker(searxng_manager, raw_url=raw_url, parent=self)
        self._searxng_ping_worker = worker
        worker.ping_completed.connect(self._on_searxng_ping_completed)
        worker.start()

    def _on_searxng_ping_completed(
        self,
        is_online: bool,
        latency_ms: float,
        status_msg: str,
        candidate: Any,
    ) -> None:
        from core.searxng import searxng_manager

        if hasattr(self, "btn_ping_searxng"):
            self.btn_ping_searxng.setEnabled(True)
            self.btn_ping_searxng.setText("Ping / Test")

        if is_online and candidate is not None:
            self.edit_searxng_url.setText(candidate.base_url)
            if self.toggle_searxng_enabled.isChecked():
                searxng_manager._activate_candidate(candidate, persist=True)
            self._set_searxng_status(f"● Active: {candidate.base_url} ({latency_ms:.0f}ms)", "success")
            notification_manager.notify(
                title="SearXNG Online",
                message=status_msg,
                level="notify",
            )
        else:
            self._set_searxng_status(f"✕ Offline ({latency_ms:.0f}ms)", "error")
            notification_manager.notify(
                title="SearXNG Ping Failed",
                message=status_msg,
                level="warning",
            )

    def _scan_searxng_now(self) -> None:
        from core.searxng import searxng_manager

        self._set_searxng_status("Status: Scanning localhost & LAN...", "warning")
        searxng_manager.start_background_scan(force_prompt=True)
        notification_manager.notify(
            title="SearXNG Scan Started",
            message="Scanning localhost and LAN for SearXNG instances...",
            level="notify",
        )

    def _test_quick_launch_dialog(self) -> None:
        from core.prompt_overlay import prompt_overlay

        prompt_overlay.enqueue_dialog(
            question="Confirm sample action?",
            options=["yes", "no", "abort", "cancel"],
            callback=lambda ans: notification_manager.notify(
                "Prompt Overlay Dialog Answered",
                f"You selected: {ans}",
                level="notify",
            ),
        )

    def _populate_extensions_list(self) -> None:
        from core.extension_manager import extension_manager, get_allowed_categories

        clear_layout(self.ext_list_layout)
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
            row_frame.setObjectName("settingsListRow")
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
            btn_select.setObjectName("extListSelectBtn")
            btn_select.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_select.clicked.connect(lambda checked=False, eid=ext_id: self._inspect_extension(eid))
            r_layout.addWidget(btn_select, 1)
            self.ext_list_layout.addWidget(row_frame)

        self.ext_list_layout.addStretch()
        if first_id is not None:
            self._inspect_extension(first_id)

    def _on_ext_toggled_live(self, ext_id: str, enabled: bool) -> None:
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
        self.lbl_ext_meta.setText(f"ID: {ext_id}  ·  Author: {author}  ·  Persist Chat: {persist}\n{desc}")

        self.combo_ext_cat_assign.blockSignals(True)
        self.combo_ext_cat_assign.setCurrentText(str(manifest.get("type", "utility")))
        self.combo_ext_cat_assign.blockSignals(False)

        self.list_ext_tools.clear()
        for t_def in manifest.get("tools", []):
            func = t_def.get("function", {})
            t_name = func.get("name", "unnamed")
            t_desc = func.get("description", "")
            params = list(func.get("parameters", {}).get("properties", {}).keys())
            item_text = f"• {t_name}({', '.join(params)})\n{t_desc}"
            item = QListWidgetItem(item_text)
            item.setToolTip(item_text)
            self.list_ext_tools.addItem(item)
        self.list_ext_tools.doItemsLayout()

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
        from core.mesh import MeshScanWorker, mesh_manager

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

        clear_layout(self.mesh_disc_layout)
        discovered: List[Dict[str, Any]] = mesh_manager.get_discovered_nodes()
        if not discovered:
            empty_d: QLabel = QLabel("No LAN devices discovered yet.\nClick 'Scan LAN' to probe local peers.")
            empty_d.setObjectName("emptyItalicLabel")
            empty_d.setWordWrap(True)
            self.mesh_disc_layout.addWidget(empty_d)
        else:
            for node in discovered:
                card: QFrame = QFrame()
                card.setObjectName("settingsListRow")
                row: QHBoxLayout = QHBoxLayout(card)
                row.setContentsMargins(8, 6, 8, 6)
                row.setSpacing(6)

                col: QVBoxLayout = QVBoxLayout()
                col.setSpacing(1)
                n_lbl: QLabel = QLabel(str(node.get("hostname", "Ethorax-Peer")))
                n_lbl.setObjectName("listItemTitle")
                col.addWidget(n_lbl)
                sub_lbl: QLabel = QLabel(f"{node.get('ip')}:{node.get('port')} · {str(node.get('node_id', ''))[:8]}")
                sub_lbl.setObjectName("listItemMonoMeta")
                col.addWidget(sub_lbl)
                row.addLayout(col, 1)

                if node.get("paired"):
                    tag: QLabel = QLabel("Paired")
                    tag.setObjectName("statusSuccessLabel")
                    row.addWidget(tag)
                else:
                    btn_pair: QPushButton = QPushButton("Pair")
                    btn_pair.setObjectName("compactPrimaryBtn")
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

        clear_layout(self.mesh_paired_layout)
        paired_peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()
        if not paired_peers:
            empty_p: QLabel = QLabel("No paired peers yet.\nClick 'Pair New Device' to establish an encrypted link.")
            empty_p.setObjectName("emptyItalicLabel")
            empty_p.setWordWrap(True)
            self.mesh_paired_layout.addWidget(empty_p)
        else:
            for peer in paired_peers:
                nid: str = str(peer["node_id"])
                dname: str = str(peer["display_name"])
                is_online: bool = bool(peer["online"])
                status_text: str = f"Online ({peer['ip']}:{peer['port']})" if is_online else "Offline"

                p_card: QFrame = QFrame()
                p_card.setObjectName("settingsListRow")
                p_vbox: QVBoxLayout = QVBoxLayout(p_card)
                p_vbox.setContentsMargins(8, 6, 8, 6)
                p_vbox.setSpacing(4)

                top_r: QHBoxLayout = QHBoxLayout()
                name_lbl: QLabel = QLabel(dname)
                name_lbl.setObjectName("listItemTitleBold")
                top_r.addWidget(name_lbl, 1)
                st_lbl: QLabel = QLabel(f"● {status_text}")
                st_lbl.setObjectName("statusSuccessLabel" if is_online else "statusMutedLabel")
                top_r.addWidget(st_lbl)
                p_vbox.addLayout(top_r)

                id_lbl: QLabel = QLabel(f"Node ID: {nid}")
                id_lbl.setObjectName("listItemMonoSmall")
                p_vbox.addWidget(id_lbl)

                btns_r: QHBoxLayout = QHBoxLayout()
                btns_r.setSpacing(6)

                btn_ren: QPushButton = QPushButton("Rename")
                btn_ren.setObjectName("compactSecondaryBtn")
                btn_ren.setFixedHeight(26)
                btn_ren.clicked.connect(lambda checked=False, p_id=nid, cur=dname: self._rename_mesh_peer(p_id, cur))
                btns_r.addWidget(btn_ren)

                btn_ping: QPushButton = QPushButton("Test Ping")
                btn_ping.setObjectName("compactSecondaryBtn")
                btn_ping.setFixedHeight(26)
                btn_ping.clicked.connect(lambda checked=False, p_id=nid, cur=dname: self._ping_mesh_peer(p_id, cur))
                btns_r.addWidget(btn_ping)

                btn_rm: QPushButton = QPushButton("Remove")
                btn_rm.setObjectName("compactDangerBtn")
                btn_rm.setFixedHeight(26)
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
        from core.mesh.workers import MeshPingWorker

        if hasattr(self, "lbl_mesh_scan_status"):
            self.lbl_mesh_scan_status.setText(f"Pinging {display_name}...")

        worker = MeshPingWorker(mesh_manager, node_id=node_id, display_name=display_name, parent=self)
        self._mesh_ping_workers.append(worker)
        worker.ping_finished.connect(self._on_mesh_ping_finished)
        worker.finished.connect(lambda w=worker: self._cleanup_mesh_ping_worker(w))
        worker.start()

    def _cleanup_mesh_ping_worker(self, worker: Any) -> None:
        if worker in self._mesh_ping_workers:
            self._mesh_ping_workers.remove(worker)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _on_mesh_ping_finished(self, _node_id: str, display_name: str, ok: bool, msg: str) -> None:
        if hasattr(self, "lbl_mesh_scan_status"):
            self.lbl_mesh_scan_status.setText(f"Ping {display_name}: {'Online' if ok else 'Failed'}")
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

    def _get_selected_task_id(self) -> str:
        row: int = self.tasks_table.currentRow()
        if row < 0:
            return ""
        item = self.tasks_table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def _refresh_tasks_list(self) -> None:
        if not hasattr(self, "tasks_table"):
            return
        from core.tasks import describe_condition, describe_schedule, task_engine

        tasks: List[Dict[str, Any]] = task_engine.list_tasks()
        self.tasks_table.setRowCount(0)
        for row_idx, task in enumerate(tasks):
            self.tasks_table.insertRow(row_idx)
            tid: str = str(task.get("id", ""))
            name_item: QTableWidgetItem = QTableWidgetItem(str(task.get("name", tid)))
            name_item.setData(Qt.ItemDataRole.UserRole, tid)
            self.tasks_table.setItem(row_idx, 0, name_item)
            self.tasks_table.setItem(row_idx, 1, QTableWidgetItem(describe_schedule(task.get("schedule", {}))))
            self.tasks_table.setItem(row_idx, 2, QTableWidgetItem(describe_condition(task.get("condition"))))
            self.tasks_table.setItem(
                row_idx, 3, QTableWidgetItem(str(task.get("process", {}).get("mode", "direct")).upper())
            )
            is_watch_active: bool = (
                bool(task.get("enabled", True))
                and str(task.get("schedule", {}).get("type", "")).lower() == "watch"
            )
            next_run_lbl: str = "Watching" if is_watch_active else str(task.get("next_run", "") or "—")
            self.tasks_table.setItem(row_idx, 4, QTableWidgetItem(next_run_lbl))

            toggle_wrap: QWidget = QWidget()
            toggle_wrap.setObjectName("settingsTransparentBody")
            tw_lay: QHBoxLayout = QHBoxLayout(toggle_wrap)
            tw_lay.setContentsMargins(6, 2, 6, 2)
            tw_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sw: ModernToggleSwitch = ModernToggleSwitch("")
            sw.setChecked(bool(task.get("enabled", True)))
            sw.toggled.connect(lambda checked, task_id=tid: task_engine.toggle_task(task_id, checked))
            tw_lay.addWidget(sw)
            self.tasks_table.setCellWidget(row_idx, 5, toggle_wrap)
            self.tasks_table.setRowHeight(row_idx, 36)

    def _on_create_task(self) -> None:
        from core.tasks import task_engine

        dlg: TaskEditorDialog = TaskEditorDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload is not None:
            p = dlg.result_payload
            task_engine.create_task(
                name=p["name"],
                schedule=p["schedule"],
                process=p["process"],
                condition=p["condition"],
                fire_policy=p["fire_policy"],
                auto_disable_on_fire=p["auto_disable_on_fire"],
                enabled=p["enabled"],
            )
            self._refresh_tasks_list()

    def _on_edit_task_row(self, row: int) -> None:
        # Opens TaskEditorDialog directly when user double-clicks a table row
        if row < 0 or row >= self.tasks_table.rowCount():
            return
        self.tasks_table.selectRow(row)
        self._on_edit_selected_task()

    def _on_edit_selected_task(self) -> None:
        from core.tasks import task_engine

        tid: str = self._get_selected_task_id()
        if not tid:
            notification_manager.notify("Select a Task", "Click a task row first to edit it.", level="warning")
            return
        existing = task_engine.get_task(tid)
        if existing is None:
            return
        dlg: TaskEditorDialog = TaskEditorDialog(existing_task=existing, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload is not None:
            task_engine.update_task(tid, dlg.result_payload)
            self._refresh_tasks_list()

    def _on_run_selected_task_now(self) -> None:
        from core.tasks import task_engine

        tid: str = self._get_selected_task_id()
        if not tid:
            notification_manager.notify("Select a Task", "Click a task row first to test-run it.", level="warning")
            return
        res = task_engine.run_task_now(tid)
        notification_manager.notify(
            title="Task Triggered",
            message=str(res.get("message", "Running task in background...")),
            level="notify" if res.get("status") == "success" else "warning",
        )

    def _on_delete_selected_task(self) -> None:
        from core.tasks import task_engine

        tid: str = self._get_selected_task_id()
        if not tid:
            return
        task_engine.delete_task(tid)
        self._refresh_tasks_list()

    def _get_selected_memory_id(self) -> str:
        row: int = self.memory_table.currentRow()
        if row < 0:
            return ""
        item = self.memory_table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    @staticmethod
    def _parse_memory_timestamp(raw_iso: str) -> float:
        clean: str = str(raw_iso or "").strip()
        if not clean:
            return 0.0
        try:
            return datetime.fromisoformat(clean).timestamp()
        except Exception:
            return 0.0

    @staticmethod
    def _format_relative_duration(raw_iso: str) -> str:
        clean: str = str(raw_iso or "").strip()
        if not clean:
            return "Never"
        try:
            dt: datetime = datetime.fromisoformat(clean)
        except Exception:
            return "Never"
        delta_sec: int = max(0, int((datetime.now() - dt).total_seconds()))
        if delta_sec < 60:
            return "just now"
        mins: int = delta_sec // 60
        if mins < 60:
            return f"{mins} min ago" if mins == 1 else f"{mins} mins ago"
        hours: int = mins // 60
        if hours < 24:
            return f"{hours} hour ago" if hours == 1 else f"{hours} hours ago"
        days: int = hours // 24
        if days < 30:
            return f"{days} day ago" if days == 1 else f"{days} days ago"
        months: int = days // 30
        if months < 12:
            return f"{months} month ago" if months == 1 else f"{months} months ago"
        years: int = days // 365
        return f"{years} year ago" if years == 1 else f"{years} years ago"

    def _on_memory_header_clicked(self, col_idx: int) -> None:
        if self._memory_sort_col == col_idx:
            self._memory_sort_desc = not self._memory_sort_desc
        else:
            self._memory_sort_col = col_idx
            # Default descending for Last Access / Access Count, ascending for text columns
            self._memory_sort_desc = col_idx in (2, 3)
        self._refresh_memories_list()

    def _refresh_memories_list(self) -> None:
        if not hasattr(self, "memory_table"):
            return
        from core.memory import memory_engine

        query: str = self.edit_memory_search.text().strip() if hasattr(self, "edit_memory_search") else ""
        records: List[Dict[str, Any]] = (
            memory_engine.search_memory(query, limit=50)
            if query
            else memory_engine.list_all_memories()
        )

        def _sort_key(rec: Dict[str, Any]) -> Any:
            col = self._memory_sort_col
            if col == 0:
                return str(rec.get("summary", "")).lower()
            if col == 1:
                return ", ".join(rec.get("tags", [])).lower()
            if col == 3:
                return int(rec.get("access_count", 0) or 0)
            raw_ts = str(rec.get("last_accessed") or rec.get("updated_at") or "")
            return self._parse_memory_timestamp(raw_ts)

        records.sort(key=_sort_key, reverse=self._memory_sort_desc)
        self.memory_table.horizontalHeader().setSortIndicator(
            self._memory_sort_col,
            Qt.SortOrder.DescendingOrder if self._memory_sort_desc else Qt.SortOrder.AscendingOrder,
        )

        total_indexed: int = len(memory_engine.list_index())
        self.lbl_memory_stats.setText(
            f"Showing {len(records)} of {total_indexed} saved long-term memory item(s)"
            + (f" matching '{query}'" if query else "")
        )
        self.memory_table.setRowCount(0)
        for row_idx, rec in enumerate(records):
            self.memory_table.insertRow(row_idx)
            mid: str = str(rec.get("id", ""))
            sum_item: QTableWidgetItem = QTableWidgetItem(str(rec.get("summary", "")))
            sum_item.setData(Qt.ItemDataRole.UserRole, mid)
            sum_item.setToolTip(str(rec.get("content", "")))
            self.memory_table.setItem(row_idx, 0, sum_item)
            self.memory_table.setItem(row_idx, 1, QTableWidgetItem(", ".join(rec.get("tags", [])) or "—"))
            raw_access: str = str(rec.get("last_accessed") or rec.get("updated_at") or "")
            access_item: QTableWidgetItem = QTableWidgetItem(self._format_relative_duration(raw_access))
            if raw_access:
                access_item.setToolTip(raw_access)
            self.memory_table.setItem(row_idx, 2, access_item)
            self.memory_table.setItem(row_idx, 3, QTableWidgetItem(str(int(rec.get("access_count", 0) or 0))))
            self.memory_table.setRowHeight(row_idx, 34)

    def _on_add_memory(self) -> None:
        from core.memory import memory_engine

        dlg: MemoryEditorDialog = MemoryEditorDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload is not None:
            p = dlg.result_payload
            memory_engine.save_memory(
                summary=p["summary"],
                content=p["content"],
                tags=p["tags"],
                allow_auto_merge=False,
            )
            self._refresh_memories_list()

    def _on_edit_selected_memory(self) -> None:
        from core.memory import memory_engine

        mid: str = self._get_selected_memory_id()
        if not mid:
            notification_manager.notify("Select a Memory", "Click a memory row first to edit it.", level="warning")
            return
        rec = memory_engine.get_memory(mid)
        if rec is None:
            return
        dlg: MemoryEditorDialog = MemoryEditorDialog(existing_memory=rec, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload is not None:
            p = dlg.result_payload
            memory_engine.update_memory(
                memory_id=mid,
                summary=p["summary"],
                content=p["content"],
                tags=p["tags"],
            )
            self._refresh_memories_list()

    def _on_delete_selected_memory(self) -> None:
        from core.memory import memory_engine

        mid: str = self._get_selected_memory_id()
        if not mid:
            return
        memory_engine.delete_memory(mid)
        self._refresh_memories_list()

    def _on_optimize_memories(self) -> None:
        from core.memory import memory_engine

        started: bool = memory_engine.optimize_memories_async()
        if started:
            self.btn_opt_mem.setEnabled(False)
            self.btn_opt_mem.setText("Optimizing...")
            self.lbl_memory_stats.setText("Running background SLM deduplication & consolidation...")
        else:
            notification_manager.notify(
                "Optimization Busy",
                "Memory optimization is already running in the background.",
                level="warning",
            )

    def _on_memory_optimization_finished(self, result: Dict[str, Any]) -> None:
        if hasattr(self, "btn_opt_mem"):
            self.btn_opt_mem.setEnabled(True)
            self.btn_opt_mem.setText("Optimize && Deduplicate Now")
        self._refresh_memories_list()
        notification_manager.notify(
            title="Memory Optimization",
            message=str(result.get("message", "Optimization completed.")),
            level="notify" if result.get("status") == "success" else "warning",
        )

    def _load_current_values(self) -> None:
        settings: Dict[str, Any] = load_settings()

        self.edit_username.setText(str(settings.get("username", get_os_username())))
        self.edit_address.setText(get_configured_address(settings))
        self.edit_hotkey.setText(str(settings.get("global_hotkey", "Alt+Space")))
        self.edit_shortcut_new_session.setText(str(settings.get("shortcut_new_session", "Ctrl+N")))
        self.edit_shortcut_next_session.setText(str(settings.get("shortcut_next_session", "Ctrl+Tab")))
        self.edit_shortcut_prev_session.setText(str(settings.get("shortcut_prev_session", "Ctrl+Shift+Tab")))

        log_lvl: str = str(settings.get("log_level", "DEBUG")).upper()
        self.combo_log_level.setCurrentText(log_lvl)

        if hasattr(self, "theme_manager_tab"):
            self.theme_manager_tab.refresh_themes(rescan=False)

        notif_style: str = str(settings.get("notification_style", "ethorax")).lower()
        for idx in range(self.combo_notif_style.count()):
            if self.combo_notif_style.itemData(idx) == notif_style:
                self.combo_notif_style.setCurrentIndex(idx)
                break

        self.toggle_start_with_os.setChecked(bool(settings.get("start_with_os", False)))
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

        tool_filter_model: str = get_configured_tool_filter_model(settings)
        if tool_filter_model and self.combo_tool_filter_model.findText(tool_filter_model) == -1:
            self.combo_tool_filter_model.addItem(tool_filter_model)
        self.combo_tool_filter_model.setCurrentText(tool_filter_model)

        vlm_model: str = get_configured_vlm_model(settings)
        if self.combo_vlm_model.findText("") == -1:
            self.combo_vlm_model.insertItem(0, "")
        if vlm_model and self.combo_vlm_model.findText(vlm_model) == -1:
            self.combo_vlm_model.addItem(vlm_model)
        self.combo_vlm_model.setCurrentText(vlm_model)

        self.spin_debounce.setValue(int(settings.get("slm_debounce_ms", 150)))
        self.spin_tool_prune_interval.setValue(int(settings.get("tool_prune_interval", 3)))
        self.spin_react_max_steps.setValue(int(settings.get("react_max_steps", 6)))
        self.spin_ql_max.setValue(int(settings.get("prompt_overlay_max_suggestions", 5)))
        self.spin_splash_duration.setValue(int(settings.get("startup_splash_duration_ms", 1000)))

        self.toggle_searxng_enabled.setChecked(bool(settings.get("searxng_enabled", False)))
        self.edit_searxng_url.setText(str(settings.get("searxng_url", "")).strip())
        try:
            from core.searxng import searxng_manager

            if searxng_manager.is_available():
                self._set_searxng_status(f"● Active: {searxng_manager.get_active_url()}", "success")
            else:
                self._set_searxng_status("○ Inactive", "muted")
        except Exception:
            self._set_searxng_status("○ Inactive", "muted")

        self.spin_dr_max_iterations.setValue(int(settings.get("deep_research_max_iterations", 3)))
        self.spin_dr_queries_per_round.setValue(int(settings.get("deep_research_queries_per_round", 3)))
        self.spin_dr_search_results.setValue(int(settings.get("deep_research_search_results_per_query", 5)))
        self.spin_dr_urls_per_round.setValue(int(settings.get("deep_research_urls_per_round", 3)))
        self.spin_dr_max_page_chars.setValue(int(settings.get("deep_research_max_page_chars", 7500)))
        self.spin_dr_page_timeout.setValue(int(settings.get("deep_research_page_timeout_sec", 15)))
        self.spin_dr_num_ctx.setValue(int(settings.get("deep_research_num_ctx", 8192)))
        self.spin_dr_planner_temp.setValue(float(settings.get("deep_research_planner_temp", 0.1)))
        self.spin_dr_report_temp.setValue(float(settings.get("deep_research_report_temp", 0.25)))
        dr_mode_val: str = str(settings.get("deep_research_model_mode", "main_llm")).strip().lower()
        dr_mode_idx: int = self.combo_dr_model_mode.findData(dr_mode_val)
        self.combo_dr_model_mode.setCurrentIndex(dr_mode_idx if dr_mode_idx >= 0 else 0)

        self.toggle_mesh_enabled.setChecked(bool(settings.get("mesh_enabled", True)))
        self.toggle_mesh_discovery.setChecked(bool(settings.get("mesh_discovery_enabled", True)))
        self.edit_mesh_node_name.setText(str(settings.get("mesh_node_name", "") or socket.gethostname()))

        enabled_list: List[str] = list(settings.get("enabled_extensions", []))
        for ext_id, toggle in self.ext_toggles.items():
            toggle.blockSignals(True)
            toggle.setChecked(ext_id in enabled_list)
            toggle.blockSignals(False)

    def _save_and_close(self) -> None:
        current: Dict[str, Any] = load_settings()

        current["username"] = self.edit_username.text().strip() or get_os_username()
        current["address"] = self.edit_address.text().strip()
        current["global_hotkey"] = self.edit_hotkey.text().strip() or "Alt+Space"
        current["shortcut_new_session"] = self.edit_shortcut_new_session.text().strip() or "Ctrl+N"
        current["shortcut_next_session"] = self.edit_shortcut_next_session.text().strip() or "Ctrl+Tab"
        current["shortcut_prev_session"] = self.edit_shortcut_prev_session.text().strip() or "Ctrl+Shift+Tab"
        current["start_with_os"] = self.toggle_start_with_os.isChecked()
        current["log_level"] = self.combo_log_level.currentText().upper()
        current["notification_style"] = str(self.combo_notif_style.currentData() or "ethorax")
        current["new_chat_on_open"] = self.toggle_new_chat.isChecked()
        current["notification_sound_enabled"] = self.toggle_notif_sound.isChecked()
        current["startup_splash_duration_ms"] = self.spin_splash_duration.value()

        current["ollama_host"] = self.edit_host.text().strip() or "127.0.0.1"
        current["ollama_port"] = self.spin_port.value()
        current["main_model"] = self.combo_main_model.currentText().strip()
        current["slm_model"] = self.combo_slm_model.currentText().strip()
        current["tool_filter_model"] = self.combo_tool_filter_model.currentText().strip()
        current["vlm_model"] = self.combo_vlm_model.currentText().strip()
        current["slm_debounce_ms"] = self.spin_debounce.value()
        current["tool_prune_interval"] = self.spin_tool_prune_interval.value()
        current["react_max_steps"] = self.spin_react_max_steps.value()
        current["prompt_overlay_max_suggestions"] = self.spin_ql_max.value()

        searx_enabled: bool = self.toggle_searxng_enabled.isChecked()
        searx_url: str = self.edit_searxng_url.text().strip().rstrip("/")
        current["searxng_enabled"] = searx_enabled
        current["searxng_url"] = searx_url

        current["deep_research_max_iterations"] = self.spin_dr_max_iterations.value()
        current["deep_research_queries_per_round"] = self.spin_dr_queries_per_round.value()
        current["deep_research_search_results_per_query"] = self.spin_dr_search_results.value()
        current["deep_research_urls_per_round"] = self.spin_dr_urls_per_round.value()
        current["deep_research_max_page_chars"] = self.spin_dr_max_page_chars.value()
        current["deep_research_page_timeout_sec"] = self.spin_dr_page_timeout.value()
        current["deep_research_num_ctx"] = self.spin_dr_num_ctx.value()
        current["deep_research_planner_temp"] = round(self.spin_dr_planner_temp.value(), 2)
        current["deep_research_report_temp"] = round(self.spin_dr_report_temp.value(), 2)
        current["deep_research_model_mode"] = str(self.combo_dr_model_mode.currentData() or "main_llm")

        current["mesh_enabled"] = self.toggle_mesh_enabled.isChecked()
        current["mesh_discovery_enabled"] = self.toggle_mesh_discovery.isChecked()
        current["mesh_node_name"] = self.edit_mesh_node_name.text().strip() or socket.gethostname()

        active_exts: List[str] = [ext_id for ext_id, toggle in self.ext_toggles.items() if toggle.isChecked()]
        current["enabled_extensions"] = active_exts

        save_settings(current)
        refresh_logger_level(current["log_level"])

        ok_os, msg_os = sync_start_with_os(bool(current["start_with_os"]))
        if not ok_os:
            notification_manager.notify(title="Start with OS Warning", message=msg_os, level="warning")

        try:
            from core.searxng import searxng_manager

            ok_sx, msg_sx = searxng_manager.configure_manual_url(searx_url, enabled=searx_enabled)
            if searx_enabled and searx_url and not ok_sx:
                notification_manager.notify(title="SearXNG Validation Failed", message=msg_sx, level="warning")
        except Exception as exc:
            logger.warning(f"Failed to sync SearXNG settings: {exc}")

        from core.mesh import mesh_manager

        mesh_manager.invalidate_identity_cache()
        if current["mesh_enabled"] and not mesh_manager.is_running():
            mesh_manager.start()
        elif not current["mesh_enabled"] and mesh_manager.is_running():
            mesh_manager.stop()

        theme_manager.notify_theme_changed()
        settings_notifier.all_settings_reloaded.emit()
        self.settings_saved.emit()
        self.accept()