from __future__ import annotations
from datetime import datetime
import socket
from typing import Any, Dict, List, Optional, Union
from PySide6.QtCore import QEvent, QTimer, Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QHeaderView,
    QTableWidget,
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
    get_cursor_screen,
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
from core.ui.widgets.controls import ModernToggleSwitch, clear_layout, style_combobox_popup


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
        self._has_restored_geometry_once: bool = False
        self._is_restoring_geometry: bool = False

        # Debounces Settings window geometry persistence.
        self._geom_save_timer: QTimer = QTimer(self)
        self._geom_save_timer.setSingleShot(True)
        self._geom_save_timer.setInterval(250)
        self._geom_save_timer.timeout.connect(self._persist_window_geometry)

        self.ext_toggles: Dict[str, ModernToggleSwitch] = {}
        self._selected_ext_id: Optional[str] = None
        self._models_fetch_worker: Optional[Any] = None
        self._mesh_ping_workers: List[Any] = []
        self._memory_sort_col: int = 3
        self._memory_sort_desc: bool = True
        self._searxng_status_state: str = "muted"

        self._init_ui()
        self._initialize_table_column_widths()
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
        if not self._has_restored_geometry_once:
            self._has_restored_geometry_once = True
            theme_manager.play_sound("ui_pop")
            self._restore_window_geometry()

        # Apply column proportions after the dialog is visible and its
        # restored geometry has been processed by Qt's layout system.
        self._table_width_apply_timer.start()

    def _restore_window_geometry(self) -> None:
        # Restores saved Settings size and offset onto the monitor containing the cursor.
        settings: Dict[str, Any] = load_settings()
        saved_w: int = int(settings.get("settings_win_width", 960) or 960)
        saved_h: int = int(settings.get("settings_win_height", 660) or 660)
        saved_dx: int = int(settings.get("settings_win_offset_x", -1))
        saved_dy: int = int(settings.get("settings_win_offset_y", -1))

        screen = get_cursor_screen()
        self._is_restoring_geometry = True
        try:
            if screen is not None:
                avail = screen.availableGeometry()
                target_w: int = min(
                    max(self.minimumWidth(), saved_w),
                    max(self.minimumWidth(), avail.width()),
                )
                target_h: int = min(
                    max(self.minimumHeight(), saved_h),
                    max(self.minimumHeight(), avail.height()),
                )

                if saved_dx >= 0 and saved_dy >= 0:
                    max_dx: int = max(0, avail.width() - target_w)
                    max_dy: int = max(0, avail.height() - target_h)
                    target_x: int = avail.x() + min(saved_dx, max_dx)
                    target_y: int = avail.y() + min(saved_dy, max_dy)
                else:
                    target_x = avail.x() + max(0, (avail.width() - target_w) // 2)
                    target_y = avail.y() + max(0, (avail.height() - target_h) // 2)

                self.resize(target_w, target_h)
                self.move(target_x, target_y)
            else:
                self.resize(
                    max(self.minimumWidth(), saved_w),
                    max(self.minimumHeight(), saved_h),
                )
        finally:
            self._is_restoring_geometry = False

    def _persist_window_geometry(self) -> None:
        # Saves Settings size and screen-relative offset without tying it to a monitor.
        if self._is_restoring_geometry:
            return
        if self.isMinimized() or self.isMaximized():
            return

        width: int = max(self.minimumWidth(), int(self.width()))
        height: int = max(self.minimumHeight(), int(self.height()))

        screen = self.screen() or get_cursor_screen()
        offset_x: int = -1
        offset_y: int = -1
        if screen is not None:
            avail = screen.availableGeometry()
            pos = self.pos()
            offset_x = max(0, int(pos.x() - avail.x()))
            offset_y = max(0, int(pos.y() - avail.y()))

        settings: Dict[str, Any] = load_settings()
        if (
            int(settings.get("settings_win_width", 0)) == width
            and int(settings.get("settings_win_height", 0)) == height
            and int(settings.get("settings_win_offset_x", -1)) == offset_x
            and int(settings.get("settings_win_offset_y", -1)) == offset_y
        ):
            return

        settings["settings_win_width"] = width
        settings["settings_win_height"] = height
        settings["settings_win_offset_x"] = offset_x
        settings["settings_win_offset_y"] = offset_y
        save_settings(settings)

    def moveEvent(self, event: Any) -> None:
        super().moveEvent(event)
        if self.isVisible() and not self._is_restoring_geometry:
            self._geom_save_timer.start()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self.isVisible() and not self._is_restoring_geometry:
            self._geom_save_timer.start()

            # Recalculate against the latest table viewport dimensions.
            self._table_width_apply_timer.start()

    def hideEvent(self, event: Any) -> None:
        self._geom_save_timer.stop()
        self._table_width_save_timer.stop()
        self._table_width_apply_timer.stop()
        self._persist_table_column_widths()
        self._persist_window_geometry()
        super().hideEvent(event)



    def _get_settings_width_tables(self):
        """Return the Tasks and Memory tables with their percentage defaults."""
        tasks_table = getattr(self, "tasks_table", None)
        memory_table = getattr(self, "memory_table", None)

        if not isinstance(tasks_table, QTableWidget):
            raise RuntimeError(
                "Tasks table was not initialized as a QTableWidget."
            )

        if not isinstance(memory_table, QTableWidget):
            raise RuntimeError(
                "Memory table was not initialized as a QTableWidget."
            )

        return (
            (
                tasks_table,
                "settings_tasks_table_column_widths",
                [150, 130, 190, 85, 145, 90],
            ),
            (
                memory_table,
                "settings_memory_table_column_widths",
                [100, 300, 145, 150, 120],
            ),
        )

    @staticmethod
    def _widths_to_percentages(widths: List[int]) -> List[float]:
        """Convert absolute widths into normalized percentages."""
        total = sum(max(1, width) for width in widths)
        if total <= 0:
            raise ValueError("Cannot normalize an empty column-width set.")

        percentages = [
            round(max(1, width) * 100.0 / total, 6)
            for width in widths
        ]

        if percentages:
            percentages[-1] = round(
                100.0 - sum(percentages[:-1]),
                6,
            )

        return percentages

    def _normalize_saved_table_percentages(
        self,
        raw_widths: Any,
        default_widths: List[int],
        column_count: int,
    ) -> List[float]:
        """Load percentages or migrate previously persisted pixel widths."""
        defaults = self._widths_to_percentages(default_widths)

        if not isinstance(raw_widths, list):
            return defaults

        if len(raw_widths) != column_count:
            return defaults

        if not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value > 0
            for value in raw_widths
        ):
            return defaults

        # Previous versions stored integer pixel widths.
        # The new implementation always stores floating-point percentages.
        if all(isinstance(value, int) for value in raw_widths):
            return self._widths_to_percentages(
                [int(value) for value in raw_widths]
            )

        percentages = [float(value) for value in raw_widths]

        if any(value > 100 for value in percentages):
            return defaults

        total = sum(percentages)
        if total <= 0:
            return defaults

        normalized = [
            round(value * 100.0 / total, 6)
            for value in percentages
        ]

        normalized[-1] = round(
            100.0 - sum(normalized[:-1]),
            6,
        )

        return normalized

    def _initialize_table_column_widths(self) -> None:
        """Initialize responsive percentage-based table column widths."""
        self._is_restoring_table_widths: bool = True
        self._is_applying_table_widths: bool = False
        self._settings_table_width_ratios: Dict[str, List[float]] = {}

        self._table_width_save_timer: QTimer = QTimer(self)
        self._table_width_save_timer.setSingleShot(True)
        self._table_width_save_timer.setInterval(300)
        self._table_width_save_timer.timeout.connect(
            self._persist_table_column_widths
        )

        self._table_width_apply_timer: QTimer = QTimer(self)
        self._table_width_apply_timer.setSingleShot(True)
        self._table_width_apply_timer.setInterval(30)
        self._table_width_apply_timer.timeout.connect(
            self._apply_all_table_column_widths
        )

        settings = load_settings()

        for table, key, default_widths in self._get_settings_width_tables():
            header = table.horizontalHeader()

            header.setSectionResizeMode(
                QHeaderView.ResizeMode.Interactive
            )
            header.setStretchLastSection(False)
            header.setMinimumSectionSize(1)

            table.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )
            table.setTextElideMode(Qt.TextElideMode.ElideRight)
            table.setWordWrap(False)

            percentages = self._normalize_saved_table_percentages(
                settings.get(key),
                default_widths,
                table.columnCount(),
            )

            self._settings_table_width_ratios[key] = percentages

            table.viewport().installEventFilter(self)

            header.sectionResized.connect(
                lambda logical_index, old_size, new_size,
                current_table=table, current_key=key:
                self._on_settings_table_section_resized(
                    current_table,
                    current_key,
                    logical_index,
                    old_size,
                    new_size,
                )
            )

        self._is_restoring_table_widths = False

        # Wait until Qt has completed the initial layout.
        QTimer.singleShot(
            0,
            self._apply_all_table_column_widths,
        )

    def _apply_table_column_widths(
        self,
        table: QTableWidget,
        key: str,
    ) -> None:
        """Apply saved proportions against the current viewport width."""
        percentages = self._settings_table_width_ratios.get(key)

        if not percentages or table.columnCount() != len(percentages):
            return

        column_count = table.columnCount()
        viewport_width = table.viewport().width()

        # Every column needs at least one pixel.
        if viewport_width < column_count:
            return

        total_percentage = sum(percentages)
        if total_percentage <= 0:
            return

        # Reserve one pixel per column, then distribute the remainder.
        distributable_width = viewport_width - column_count

        exact_widths = [
            distributable_width * (percentage / total_percentage)
            for percentage in percentages
        ]

        allocated_widths = [
            int(width)
            for width in exact_widths
        ]

        remaining_pixels = (
            distributable_width - sum(allocated_widths)
        )

        # Largest-remainder allocation guarantees an exact total.
        remainder_order = sorted(
            range(column_count),
            key=lambda index: (
                exact_widths[index] - allocated_widths[index]
            ),
            reverse=True,
        )

        for index in remainder_order[:remaining_pixels]:
            allocated_widths[index] += 1

        widths = [
            width + 1
            for width in allocated_widths
        ]

        self._is_applying_table_widths = True
        try:
            for index, width in enumerate(widths):
                table.setColumnWidth(index, width)
        finally:
            self._is_applying_table_widths = False


    def _apply_all_table_column_widths(self) -> None:
        """Recalculate all managed table widths from their viewport sizes."""
        if self._is_restoring_table_widths:
            return

        for table, key, _default_widths in self._get_settings_width_tables():
            self._apply_table_column_widths(table, key)

    def eventFilter(self, watched: Any, event: QEvent) -> bool:
        """Schedule responsive column sizing when a table viewport changes."""
        if (
            event.type() == QEvent.Type.Resize
            and not self._is_restoring_table_widths
            and not self._is_applying_table_widths
        ):
            for table, _key, _defaults in self._get_settings_width_tables():
                if watched is table.viewport():
                    self._table_width_apply_timer.start()
                    break

        return super().eventFilter(watched, event)

    def _on_settings_table_section_resized(
        self,
        table: QTableWidget,
        key: str,
        logical_index: int,
        old_size: int,
        new_size: int,
    ) -> None:
        """Update proportions and redistribute columns after manual resizing."""
        if (
            self._is_restoring_table_widths
            or self._is_applying_table_widths
        ):
            return

        column_count = table.columnCount()
        if column_count <= 0:
            return

        current_widths = [
            max(1, table.columnWidth(index))
            for index in range(column_count)
        ]

        # Capture the user's manual adjustment as the new proportions.
        self._settings_table_width_ratios[key] = (
            self._widths_to_percentages(current_widths)
        )

        # Apply the updated proportions as soon as the current event finishes.
        self._table_width_apply_timer.start(0)

        # Keep the existing debounced persistence behavior.
        self._table_width_save_timer.start()


    def _persist_table_column_widths(self) -> None:
        """Persist normalized column proportions under existing settings keys."""
        if self._is_restoring_table_widths:
            return

        settings = load_settings()

        for table, key, _default_widths in self._get_settings_width_tables():
            current_widths = [
                max(1, table.columnWidth(index))
                for index in range(table.columnCount())
            ]

            percentages = self._widths_to_percentages(current_widths)

            self._settings_table_width_ratios[key] = percentages
            settings[key] = percentages

        save_settings(settings)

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
            "combo_thinking_effort",
            "combo_dr_model_mode",
            "combo_ext_cat_assign",
        ):
            combo = getattr(self, combo_attr, None)
            if combo is not None:
                style_combobox_popup(combo)
        for sw in self.findChildren(ModernToggleSwitch):
            sw.update()
            
        from core.ui.widgets.controls import ThreeWayMemoryStatusSwitch
        for mem_sw in self.findChildren(ThreeWayMemoryStatusSwitch):
            mem_sw.update()
            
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
        vol_pct: int = max(0, min(100, int(settings.get("notification_sound_volume", 80))))
        self.slider_notif_volume.setValue(vol_pct)
        self.lbl_notif_volume.setText(f"{vol_pct}%")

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
        eff_val: str = str(settings.get("thinking_effort_default", "low")).strip().lower()
        eff_idx: int = self.combo_thinking_effort.findData(eff_val)
        self.combo_thinking_effort.setCurrentIndex(eff_idx if eff_idx >= 0 else 1)
        self.spin_thinking_num_ctx.setValue(int(settings.get("thinking_num_ctx", 4096)))
        self.spin_thinking_searxng_queries.setValue(int(settings.get("thinking_searxng_max_queries", 3)))
        self.spin_thinking_high_iters.setValue(int(settings.get("thinking_high_max_iterations", 4)))
        self.spin_thinking_xhigh_loops.setValue(int(settings.get("thinking_xhigh_max_search_loops", 4)))
        self.spin_thinking_xhigh_cycles.setValue(int(settings.get("thinking_xhigh_max_cycles", 10)))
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
        current["notification_sound_volume"] = int(self.slider_notif_volume.value())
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
        current["thinking_effort_default"] = str(self.combo_thinking_effort.currentData() or "low")
        current["thinking_num_ctx"] = int(self.spin_thinking_num_ctx.value())
        current["thinking_searxng_max_queries"] = int(self.spin_thinking_searxng_queries.value())
        current["thinking_high_max_iterations"] = int(self.spin_thinking_high_iters.value())
        current["thinking_xhigh_max_search_loops"] = int(self.spin_thinking_xhigh_loops.value())
        current["thinking_xhigh_max_cycles"] = int(self.spin_thinking_xhigh_cycles.value())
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

        from core.mesh.manager import mesh_manager

        mesh_manager.invalidate_identity_cache()
        if current["mesh_enabled"] and not mesh_manager.is_running():
            mesh_manager.start()
        elif not current["mesh_enabled"] and mesh_manager.is_running():
            mesh_manager.stop()

        theme_manager.notify_theme_changed()
        settings_notifier.all_settings_reloaded.emit()
        self.settings_saved.emit()
        self.accept()