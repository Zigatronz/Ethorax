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
from core.ui.settings.controller import SettingsDialogControllerMixin
from core.ui.settings.styles import build_settings_dialog_qss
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


class SettingsDialog(SettingsDialogControllerMixin, QDialog):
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
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowModality(Qt.WindowModality.NonModal)
        self._has_centered_once: bool = False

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
            "prompt_overlay": 3,
            "promptoverlay": 3,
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
        if not self._has_centered_once:
            self._has_centered_once = True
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
        extra_qss: str = build_settings_dialog_qss(c)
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

        self.tab_prompt_overlay: QWidget = build_prompt_overlay_tab(self)
        self.tabs.addTab(self.tab_prompt_overlay, "Prompt Overlay")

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