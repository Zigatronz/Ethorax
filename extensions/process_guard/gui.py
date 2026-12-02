from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.notification import center_widget_on_cursor_screen, load_ethorax_icon
from core.prompt_overlay import prompt_overlay
from core.theme import apply_theme, build_base_qss, color_with_alpha, get_colors, theme_manager
from extensions.process_guard.internal.actions import (
    clear_all_history,
    delete_rule,
    resume_processes,
    save_or_update_rule,
    toggle_rule,
)
from extensions.process_guard.internal.constants import EXT_NAME
from extensions.process_guard.internal.storage import load_history, load_rules
from extensions.process_guard.internal.watchdog import (
    get_watchdog_status,
    is_watchdog_running,
    start_watchdog,
    stop_watchdog,
)


class RuleEditorDialog(QDialog):
    def __init__(
        self,
        rule: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._rule: Dict[str, Any] = dict(rule or {})
        self._is_edit: bool = bool(self._rule.get("id"))
        self.setWindowTitle(
            f"{EXT_NAME} — {'Edit Rule' if self._is_edit else 'Add Rule'}"
        )
        self.setWindowIcon(load_ethorax_icon())
        self.setMinimumWidth(460)
        apply_theme(self)
        self._init_ui()
        self._populate()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def _init_ui(self) -> None:
        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        form_card: QFrame = QFrame(self)
        form_card.setProperty("ethoraxCard", True)
        form_layout: QFormLayout = QFormLayout(form_card)
        form_layout.setContentsMargins(14, 14, 14, 14)
        form_layout.setSpacing(10)

        self.edit_name: QLineEdit = QLineEdit()
        self.edit_name.setPlaceholderText("e.g. Kill Idle File Centipede")
        form_layout.addRow("Rule Name:", self.edit_name)

        self.edit_proc: QLineEdit = QLineEdit()
        self.edit_proc.setPlaceholderText("e.g. fileu.exe")
        form_layout.addRow("Process Name:", self.edit_proc)

        self.edit_exe_contains: QLineEdit = QLineEdit()
        self.edit_exe_contains.setPlaceholderText("Optional exe path substring")
        form_layout.addRow("Exe Contains:", self.edit_exe_contains)

        self.edit_folder: QLineEdit = QLineEdit()
        self.edit_folder.setPlaceholderText("Optional install folder prefix")
        form_layout.addRow("Folder Path:", self.edit_folder)

        self.combo_action: QComboBox = QComboBox()
        self.combo_action.addItems(["suspend", "kill"])
        form_layout.addRow("Action:", self.combo_action)

        self.spin_no_net: QSpinBox = QSpinBox()
        self.spin_no_net.setRange(0, 86400)
        self.spin_no_net.setSuffix(" s")
        form_layout.addRow("No-Net Window:", self.spin_no_net)

        self.spin_idle: QSpinBox = QSpinBox()
        self.spin_idle.setRange(0, 86400)
        self.spin_idle.setSuffix(" s")
        form_layout.addRow("User Idle Window:", self.spin_idle)

        self.spin_cpu: QDoubleSpinBox = QDoubleSpinBox()
        self.spin_cpu.setRange(0.0, 100.0)
        self.spin_cpu.setDecimals(1)
        self.spin_cpu.setSuffix(" %")
        form_layout.addRow("Min CPU %:", self.spin_cpu)

        self.spin_grace: QSpinBox = QSpinBox()
        self.spin_grace.setRange(1, 600)
        self.spin_grace.setSuffix(" s")
        form_layout.addRow("Kill Grace:", self.spin_grace)

        self.chk_auto_resume: QCheckBox = QCheckBox("Auto-resume on user activity (suspend rules)")
        form_layout.addRow("", self.chk_auto_resume)

        self.chk_enabled: QCheckBox = QCheckBox("Rule Enabled")
        form_layout.addRow("", self.chk_enabled)

        root_layout.addWidget(form_card)

        btn_row: QHBoxLayout = QHBoxLayout()
        btn_row.addStretch(1)

        btn_cancel: QPushButton = QPushButton("Cancel")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        btn_save: QPushButton = QPushButton("Save Rule")
        btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(btn_save)

        root_layout.addLayout(btn_row)

    def _populate(self) -> None:
        self.edit_name.setText(str(self._rule.get("name", "")))
        self.edit_proc.setText(str(self._rule.get("process_name", "")))
        self.edit_exe_contains.setText(str(self._rule.get("exe_contains", "")))
        self.edit_folder.setText(str(self._rule.get("folder_path", "")))
        action_val: str = str(self._rule.get("action", "suspend")).strip().lower()
        idx: int = self.combo_action.findText(action_val)
        self.combo_action.setCurrentIndex(idx if idx >= 0 else 0)
        self.spin_no_net.setValue(int(self._rule.get("no_net_seconds", 300)))
        self.spin_idle.setValue(int(self._rule.get("idle_seconds", 0)))
        self.spin_cpu.setValue(float(self._rule.get("min_cpu_pct", 0.0)))
        self.spin_grace.setValue(int(self._rule.get("grace_seconds", 30)))
        self.chk_auto_resume.setChecked(bool(self._rule.get("auto_resume", False)))
        self.chk_enabled.setChecked(bool(self._rule.get("enabled", True)))

    def _on_save(self) -> None:
        name_val: str = self.edit_name.text().strip()
        proc_val: str = self.edit_proc.text().strip()
        if not proc_val:
            self.edit_proc.setFocus()
            return
        result: Dict[str, Any] = save_or_update_rule(
            rule_id=str(self._rule.get("id", "")),
            name=name_val or proc_val,
            process_name=proc_val,
            exe_contains=self.edit_exe_contains.text().strip(),
            folder_path=self.edit_folder.text().strip(),
            action=self.combo_action.currentText(),
            no_net_seconds=self.spin_no_net.value(),
            idle_seconds=self.spin_idle.value(),
            min_cpu_pct=self.spin_cpu.value(),
            auto_resume=self.chk_auto_resume.isChecked(),
            grace_seconds=self.spin_grace.value(),
            enabled=self.chk_enabled.isChecked(),
        )
        if str(result.get("status", "")).lower() == "success":
            self.accept()


class ProcessGuardDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{EXT_NAME} — Watchdog & Rules")
        self.setWindowIcon(load_ethorax_icon())
        self.resize(860, 560)
        self._rules_cache: List[Dict[str, Any]] = []
        self._suspended_cache: List[Dict[str, Any]] = []

        apply_theme(self)
        self._init_ui()
        self._apply_dialog_theme()
        theme_manager.theme_changed.connect(self._on_theme_changed)

        self._refresh_timer: QTimer = QTimer(self)
        self._refresh_timer.setInterval(3000)
        self._refresh_timer.timeout.connect(self.refresh_all)
        self._refresh_timer.start()

        self.refresh_all()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()
        self.refresh_all()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._refresh_timer.stop()
        super().closeEvent(event)

    def _apply_dialog_theme(self) -> None:
        colors: Dict[str, str] = get_colors()
        table_qss: str = f"""
QTableWidget {{
    background-color: {colors["bg_input"]};
    alternate-background-color: {colors["bg_surface"]};
    color: {colors["text_primary"]};
    gridline-color: {colors["border_subtle"]};
    border: 1px solid {colors["border"]};
    border-radius: 6px;
    selection-background-color: {colors["accent_muted"]};
    selection-color: {colors["text_primary"]};
}}
QTableWidget::item {{
    background-color: {colors["bg_input"]};
    color: {colors["text_primary"]};
    padding: 4px 8px;
}}
QTableWidget::item:alternate {{
    background-color: {colors["bg_surface"]};
    color: {colors["text_primary"]};
}}
QTableWidget::item:selected {{
    background-color: {colors["accent_muted"]};
    color: {colors["text_primary"]};
}}
QHeaderView::section {{
    background-color: {colors["bg_elevated"]};
    color: {colors["text_secondary"]};
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid {colors["border_subtle"]};
    font-weight: 600;
}}
"""
        self.setStyleSheet(build_base_qss(colors=colors, extra_qss=table_qss))

    def _on_theme_changed(self, _payload: Optional[Dict[str, Any]] = None) -> None:
        self._apply_dialog_theme()
        self._refresh_status_badge()
        self.refresh_all()

    def _init_ui(self) -> None:
        main_layout: QVBoxLayout = QVBoxLayout(self)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(12)

        # Header summary bar
        header_card: QFrame = QFrame(self)
        header_card.setProperty("ethoraxCard", True)
        header_layout: QHBoxLayout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(14, 10, 14, 10)
        header_layout.setSpacing(12)

        self.lbl_badge: QLabel = QLabel("RUNNING")
        self.lbl_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_layout.addWidget(self.lbl_badge)

        self.lbl_summary: QLabel = QLabel("Loading watchdog status...")
        header_layout.addWidget(self.lbl_summary, 1)

        self.btn_toggle_watchdog: QPushButton = QPushButton("Stop Watchdog")
        self.btn_toggle_watchdog.setObjectName("secondaryBtn")
        self.btn_toggle_watchdog.clicked.connect(self._on_toggle_watchdog)
        header_layout.addWidget(self.btn_toggle_watchdog)

        btn_refresh: QPushButton = QPushButton("Refresh")
        btn_refresh.setObjectName("secondaryBtn")
        btn_refresh.clicked.connect(self.refresh_all)
        header_layout.addWidget(btn_refresh)

        main_layout.addWidget(header_card)

        # Tabs: Status & Suspended, Rules, Action History
        self.tabs: QTabWidget = QTabWidget(self)
        self.tabs.addTab(self._build_status_tab(), "Status & Suspended")
        self.tabs.addTab(self._build_rules_tab(), "Rules")
        self.tabs.addTab(self._build_history_tab(), "Action History")
        main_layout.addWidget(self.tabs, 1)

        footer: QHBoxLayout = QHBoxLayout()
        footer.addStretch(1)
        btn_close: QPushButton = QPushButton("Close")
        btn_close.setObjectName("secondaryBtn")
        btn_close.clicked.connect(self.close)
        footer.addWidget(btn_close)
        main_layout.addLayout(footer)

    def _configure_table(self, table: QTableWidget, headers: List[str]) -> None:
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setStretchLastSection(True)

    def _build_status_tab(self) -> QWidget:
        tab: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        self.table_suspended: QTableWidget = QTableWidget()
        self._configure_table(
            self.table_suspended,
            ["PID", "Process", "Rule ID", "Auto-Resume", "Suspended At"],
        )
        layout.addWidget(self.table_suspended, 1)

        btn_bar: QHBoxLayout = QHBoxLayout()
        btn_resume_sel: QPushButton = QPushButton("Resume Selected")
        btn_resume_sel.clicked.connect(self._on_resume_selected)
        btn_bar.addWidget(btn_resume_sel)

        btn_resume_all: QPushButton = QPushButton("Resume All")
        btn_resume_all.setObjectName("successBtn")
        btn_resume_all.clicked.connect(self._on_resume_all)
        btn_bar.addWidget(btn_resume_all)
        btn_bar.addStretch(1)
        layout.addLayout(btn_bar)
        return tab

    def _build_rules_tab(self) -> QWidget:
        tab: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        self.table_rules: QTableWidget = QTableWidget()
        self._configure_table(
            self.table_rules,
            [
                "Enabled",
                "Name",
                "Process",
                "Action",
                "No-Net (s)",
                "Idle (s)",
                "Min CPU %",
                "Auto-Resume",
                "Grace (s)",
            ],
        )
        self.table_rules.doubleClicked.connect(self._on_edit_rule)
        layout.addWidget(self.table_rules, 1)

        btn_bar: QHBoxLayout = QHBoxLayout()
        btn_add: QPushButton = QPushButton("Add Rule")
        btn_add.clicked.connect(self._on_add_rule)
        btn_bar.addWidget(btn_add)

        btn_edit: QPushButton = QPushButton("Edit Selected")
        btn_edit.setObjectName("secondaryBtn")
        btn_edit.clicked.connect(self._on_edit_rule)
        btn_bar.addWidget(btn_edit)

        btn_toggle: QPushButton = QPushButton("Enable / Disable")
        btn_toggle.setObjectName("secondaryBtn")
        btn_toggle.clicked.connect(self._on_toggle_rule)
        btn_bar.addWidget(btn_toggle)

        btn_delete: QPushButton = QPushButton("Delete Rule")
        btn_delete.setObjectName("dangerBtn")
        btn_delete.clicked.connect(self._on_delete_rule)
        btn_bar.addWidget(btn_delete)

        btn_bar.addStretch(1)
        layout.addLayout(btn_bar)
        return tab

    def _build_history_tab(self) -> QWidget:
        tab: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        self.table_history: QTableWidget = QTableWidget()
        self._configure_table(
            self.table_history,
            ["Time", "Action", "Target", "Level", "Details"],
        )
        layout.addWidget(self.table_history, 1)

        btn_bar: QHBoxLayout = QHBoxLayout()
        btn_clear: QPushButton = QPushButton("Clear History")
        btn_clear.setObjectName("dangerBtn")
        btn_clear.clicked.connect(self._on_clear_history)
        btn_bar.addWidget(btn_clear)
        btn_bar.addStretch(1)
        layout.addLayout(btn_bar)
        return tab

    def _refresh_status_badge(self) -> None:
        colors: Dict[str, str] = get_colors()
        running: bool = is_watchdog_running()
        if running:
            fg: str = colors["success"]
            bg: str = color_with_alpha(fg, 0.16)
            self.lbl_badge.setText("RUNNING")
            self.btn_toggle_watchdog.setText("Stop Watchdog")
        else:
            fg = colors["warning"]
            bg = color_with_alpha(fg, 0.16)
            self.lbl_badge.setText("STOPPED")
            self.btn_toggle_watchdog.setText("Start Watchdog")

        self.lbl_badge.setStyleSheet(
            f"QLabel {{ color: {fg}; background-color: {bg}; border: 1px solid {fg}; "
            "border-radius: 6px; padding: 3px 10px; font-weight: 700; font-size: 11px; }"
        )

    def refresh_all(self) -> None:
        status: Dict[str, Any] = get_watchdog_status()
        self._refresh_status_badge()
        self.lbl_summary.setText(str(status.get("message", "")))

        # Populate suspended processes
        self._suspended_cache = list(status.get("suspended_processes", []))
        self.table_suspended.setRowCount(len(self._suspended_cache))
        for row_idx, item in enumerate(self._suspended_cache):
            ts_val: float = float(item.get("suspended_at", 0.0) or 0.0)
            ts_str: str = (
                datetime.fromtimestamp(ts_val).strftime("%d/%m/%Y %H:%M:%S")
                if ts_val > 0
                else "-"
            )
            vals: List[str] = [
                str(item.get("pid", "")),
                str(item.get("name", "")),
                str(item.get("rule_id", "")),
                "Yes" if bool(item.get("auto_resume", False)) else "No",
                ts_str,
            ]
            for col_idx, text in enumerate(vals):
                self.table_suspended.setItem(row_idx, col_idx, QTableWidgetItem(text))
        self.table_suspended.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table_suspended.horizontalHeader().setStretchLastSection(True)

        # Populate rules
        self._rules_cache = load_rules()
        self.table_rules.setRowCount(len(self._rules_cache))
        for row_idx, rule in enumerate(self._rules_cache):
            vals = [
                "Yes" if bool(rule.get("enabled", True)) else "No",
                str(rule.get("name", "")),
                str(rule.get("process_name", "")),
                str(rule.get("action", "")),
                str(rule.get("no_net_seconds", 0)),
                str(rule.get("idle_seconds", 0)),
                str(rule.get("min_cpu_pct", 0.0)),
                "Yes" if bool(rule.get("auto_resume", False)) else "No",
                str(rule.get("grace_seconds", 30)),
            ]
            for col_idx, text in enumerate(vals):
                self.table_rules.setItem(row_idx, col_idx, QTableWidgetItem(text))
        self.table_rules.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table_rules.horizontalHeader().setStretchLastSection(True)

        # Populate history with explicit theme brushes so unstyled rows never default to white
        colors: Dict[str, str] = get_colors()
        row_bg_even: QBrush = QBrush(QColor(colors["bg_input"]))
        row_bg_odd: QBrush = QBrush(QColor(colors["bg_surface"]))
        text_fg: QBrush = QBrush(QColor(colors["text_primary"]))

        history_entries: List[Dict[str, Any]] = load_history(limit=150)
        self.table_history.setRowCount(len(history_entries))
        for row_idx, entry in enumerate(history_entries):
            vals = [
                str(entry.get("timestamp", "")),
                str(entry.get("action", "")),
                str(entry.get("target", "")),
                str(entry.get("level", "")).upper(),
                str(entry.get("details", "")),
            ]
            row_brush: QBrush = row_bg_even if (row_idx % 2 == 0) else row_bg_odd
            for col_idx, text in enumerate(vals):
                cell_item: QTableWidgetItem = QTableWidgetItem(text)
                cell_item.setBackground(row_brush)
                cell_item.setForeground(text_fg)
                self.table_history.setItem(row_idx, col_idx, cell_item)
        self.table_history.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table_history.horizontalHeader().setStretchLastSection(True)

    def _on_toggle_watchdog(self) -> None:
        if is_watchdog_running():
            stop_watchdog(notify=True)
        else:
            start_watchdog(notify=True)
        self.refresh_all()

    def _on_resume_selected(self) -> None:
        row: int = self.table_suspended.currentRow()
        if row < 0 or row >= len(self._suspended_cache):
            return
        pid_val: int = int(self._suspended_cache[row].get("pid", 0))
        if pid_val > 0:
            resume_processes(pid=pid_val, reason="manual")
            self.refresh_all()

    def _on_resume_all(self) -> None:
        resume_processes(reason="manual")
        self.refresh_all()

    def _on_add_rule(self) -> None:
        dlg: RuleEditorDialog = RuleEditorDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_all()

    def _on_edit_rule(self) -> None:
        row: int = self.table_rules.currentRow()
        if row < 0 or row >= len(self._rules_cache):
            return
        dlg: RuleEditorDialog = RuleEditorDialog(rule=self._rules_cache[row], parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_all()

    def _on_toggle_rule(self) -> None:
        row: int = self.table_rules.currentRow()
        if row < 0 or row >= len(self._rules_cache):
            return
        rule: Dict[str, Any] = self._rules_cache[row]
        toggle_rule(
            rule_id=str(rule.get("id", "")),
            enabled=not bool(rule.get("enabled", True)),
        )
        self.refresh_all()

    def _on_delete_rule(self) -> None:
        row: int = self.table_rules.currentRow()
        if row < 0 or row >= len(self._rules_cache):
            return
        rule: Dict[str, Any] = self._rules_cache[row]
        rule_id: str = str(rule.get("id", ""))
        rule_name: str = str(rule.get("name", rule_id))

        def _confirm(choice: str) -> None:
            if str(choice or "").strip().lower() == "yes":
                delete_rule(rule_id)
                self.refresh_all()

        prompt_overlay.enqueue_dialog(
            question=f"Delete Process Guard rule '{rule_name}'?",
            options=["Yes", "No"],
            callback=_confirm,
            show_all_on_empty=True,
            placeholder="Select Yes to delete or No to cancel...",
        )

    def _on_clear_history(self) -> None:
        def _confirm(choice: str) -> None:
            if str(choice or "").strip().lower() == "yes":
                clear_all_history()
                self.refresh_all()

        prompt_overlay.enqueue_dialog(
            question="Clear all Process Guard action history?",
            options=["Yes", "No"],
            callback=_confirm,
            show_all_on_empty=True,
            placeholder="Select Yes to clear or No to cancel...",
        )
