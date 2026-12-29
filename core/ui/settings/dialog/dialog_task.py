from __future__ import annotations
import json
from typing import Any, Dict, List, Optional
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from core.logger import logger
from core.notification import (
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    notification_manager,
)
from core.theme import build_base_qss, color_with_alpha, get_colors, theme_manager
from core.ui.widgets.controls import ModernToggleSwitch, style_combobox_popup


class TaskEditorDialog(QDialog):
    # Progressive-disclosure themed dialog for creating or editing scheduled Ethorax Tasks
    def __init__(
        self,
        existing_task: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Edit Task" if existing_task else "Create New Task")
        self.resize(640, 650)
        self.setMinimumSize(540, 520)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._existing: Optional[Dict[str, Any]] = existing_task
        self.result_payload: Optional[Dict[str, Any]] = None
        self._runtime_layout_diagnostic_scheduled: bool = False

        root: QVBoxLayout = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        scroll: QScrollArea = QScrollArea()
        scroll.setObjectName("taskEditorScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setObjectName("taskEditorViewport")

        body: QWidget = QWidget()
        body.setObjectName("taskScrollBody")
        layout: QVBoxLayout = QVBoxLayout(body)
        layout.setContentsMargins(4, 4, 20, 8)
        layout.setSpacing(10)

        # Basic Metadata
        layout.addWidget(QLabel("Task Name:"))
        self.edit_name: QLineEdit = QLineEdit()
        self.edit_name.setPlaceholderText("e.g., Daily Morning Briefing or High CPU Alert")
        layout.addWidget(self.edit_name)

        flags_row: QHBoxLayout = QHBoxLayout()
        self.toggle_enabled: ModernToggleSwitch = ModernToggleSwitch("Task Enabled")
        self.toggle_enabled.setChecked(True)
        self.toggle_auto_disable: ModernToggleSwitch = ModernToggleSwitch("Auto-Disable After Firing Once")
        flags_row.addWidget(self.toggle_enabled)
        flags_row.addWidget(self.toggle_auto_disable)
        flags_row.addStretch()
        layout.addLayout(flags_row)

        # Section 1: When (Schedule)
        sched_frame: QFrame = QFrame()
        sched_frame.setObjectName("taskSectionFrame")
        sched_lay: QVBoxLayout = QVBoxLayout(sched_frame)
        sched_lay.setContentsMargins(12, 10, 12, 12)
        sched_lay.setSpacing(8)
        sched_hdr: QLabel = QLabel("1. When (Schedule)")
        sched_hdr.setObjectName("taskSectionHeader")
        sched_lay.addWidget(sched_hdr)

        self.combo_sched_type: QComboBox = QComboBox()
        self.combo_sched_type.addItem("Once (Specific Date & Time)", "once")
        self.combo_sched_type.addItem("Interval (Every X Seconds/Minutes)", "interval")
        self.combo_sched_type.addItem("Calendar (Daily / Weekly / Monthly / Annually)", "calendar")
        self.combo_sched_type.addItem("Folder Watchdog (OS Event — Zero Idle CPU)", "watch")
        self.combo_sched_type.addItem("File Watchdog (Single File)", "file")
        self.combo_sched_type.addItem("Process Trigger (Process Starts / Existing Processes)", "process")
        self.combo_sched_type.currentIndexChanged.connect(self._sync_visibility)
        sched_lay.addWidget(self.combo_sched_type)

        self.once_box: QWidget = QWidget()
        self.once_box.setObjectName("taskSubContainer")
        once_lay: QHBoxLayout = QHBoxLayout(self.once_box)
        once_lay.setContentsMargins(0, 0, 0, 0)
        once_lay.addWidget(QLabel("Run At (YYYY-MM-DDTHH:MM:SS):"))
        self.edit_run_at: QLineEdit = QLineEdit()
        self.edit_run_at.setPlaceholderText("2026-12-01T09:00:00")
        once_lay.addWidget(self.edit_run_at, 1)
        sched_lay.addWidget(self.once_box)

        self.interval_box: QWidget = QWidget()
        self.interval_box.setObjectName("taskSubContainer")
        int_lay: QHBoxLayout = QHBoxLayout(self.interval_box)
        int_lay.setContentsMargins(0, 0, 0, 0)
        int_lay.addWidget(QLabel("Repeat Every:"))
        self.spin_interval_val: QSpinBox = QSpinBox()
        self.spin_interval_val.setRange(5, 86400 * 7)
        self.spin_interval_val.setValue(300)
        int_lay.addWidget(self.spin_interval_val)
        self.combo_interval_unit: QComboBox = QComboBox()
        self.combo_interval_unit.addItem("Seconds", 1)
        self.combo_interval_unit.addItem("Minutes", 60)
        self.combo_interval_unit.addItem("Hours", 3600)
        int_lay.addWidget(self.combo_interval_unit)
        int_lay.addStretch()
        sched_lay.addWidget(self.interval_box)

        self.calendar_box: QWidget = QWidget()
        self.calendar_box.setObjectName("taskSubContainer")
        cal_lay: QVBoxLayout = QVBoxLayout(self.calendar_box)
        cal_lay.setContentsMargins(0, 0, 0, 0)
        cal_lay.setSpacing(8)
        cal_row1: QHBoxLayout = QHBoxLayout()
        cal_row1.addWidget(QLabel("Frequency:"))
        self.combo_cal_freq: QComboBox = QComboBox()
        self.combo_cal_freq.addItem("Daily", "daily")
        self.combo_cal_freq.addItem("Weekly", "weekly")
        self.combo_cal_freq.addItem("Monthly", "monthly")
        self.combo_cal_freq.addItem("Annually", "annually")
        self.combo_cal_freq.currentIndexChanged.connect(self._sync_visibility)
        cal_row1.addWidget(self.combo_cal_freq, 1)
        cal_row1.addWidget(QLabel("Time (HH:MM):"))
        self.edit_cal_time: QLineEdit = QLineEdit("09:00")
        self.edit_cal_time.setFixedWidth(96)
        cal_row1.addWidget(self.edit_cal_time)
        cal_lay.addLayout(cal_row1)

        cal_row2: QHBoxLayout = QHBoxLayout()
        self.lbl_dow: QLabel = QLabel("Weekday:")
        self.combo_dow: QComboBox = QComboBox()
        for idx_d, d_name in enumerate(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]):
            self.combo_dow.addItem(d_name, idx_d)
        self.lbl_month: QLabel = QLabel("Month (1-12):")
        self.spin_month: QSpinBox = QSpinBox()
        self.spin_month.setRange(1, 12)
        self.spin_month.setValue(1)
        self.lbl_dom: QLabel = QLabel("Day (1-31):")
        self.spin_dom: QSpinBox = QSpinBox()
        self.spin_dom.setRange(1, 31)
        self.spin_dom.setValue(1)
        cal_row2.addWidget(self.lbl_dow)
        cal_row2.addWidget(self.combo_dow)
        cal_row2.addWidget(self.lbl_month)
        cal_row2.addWidget(self.spin_month)
        cal_row2.addWidget(self.lbl_dom)
        cal_row2.addWidget(self.spin_dom)
        cal_row2.addStretch()
        cal_lay.addLayout(cal_row2)
        sched_lay.addWidget(self.calendar_box)

        self.watch_box: QWidget = QWidget()
        self.watch_box.setObjectName("taskSubContainer")
        w_lay: QVBoxLayout = QVBoxLayout(self.watch_box)
        w_lay.setContentsMargins(0, 0, 0, 0)
        w_lay.setSpacing(8)

        w_row1: QHBoxLayout = QHBoxLayout()
        w_row1.addWidget(QLabel("Watch Folder:"))
        self.edit_watch_path: QLineEdit = QLineEdit()
        self.edit_watch_path.setPlaceholderText("e.g., ~/Downloads or D:/Inbox")
        w_row1.addWidget(self.edit_watch_path, 1)
        w_lay.addLayout(w_row1)

        w_row2: QHBoxLayout = QHBoxLayout()
        w_row2.addWidget(QLabel("Extensions:"))
        self.edit_watch_exts: QLineEdit = QLineEdit()
        self.edit_watch_exts.setPlaceholderText("e.g., .pdf, .png (blank = all files)")
        w_row2.addWidget(self.edit_watch_exts, 1)
        w_row2.addWidget(QLabel("Pattern:"))
        self.edit_watch_pattern: QLineEdit = QLineEdit()
        self.edit_watch_pattern.setPlaceholderText("optional glob e.g. invoice_*")
        w_row2.addWidget(self.edit_watch_pattern, 1)
        w_lay.addLayout(w_row2)

        w_row_mode: QHBoxLayout = QHBoxLayout()
        w_row_mode.addWidget(QLabel("Trigger On:"))
        self.combo_watch_mode: QComboBox = QComboBox()
        self.combo_watch_mode.addItem("New Files Only (ignore existing & edits)", "new_only")
        self.combo_watch_mode.addItem("Existing + New Files", "existing_and_new")
        self.combo_watch_mode.addItem("New & Modified Files", "created_and_modified")
        self.combo_watch_mode.addItem("Existing, New & Modified Files", "all")
        w_row_mode.addWidget(self.combo_watch_mode, 1)
        w_lay.addLayout(w_row_mode)

        w_row3: QHBoxLayout = QHBoxLayout()
        self.toggle_watch_recursive: ModernToggleSwitch = ModernToggleSwitch("Recursive")
        w_row3.addWidget(self.toggle_watch_recursive)
        w_row3.addStretch()
        w_row3.addWidget(QLabel("Debounce (ms):"))
        self.spin_watch_debounce: QSpinBox = QSpinBox()
        self.spin_watch_debounce.setRange(100, 30000)
        self.spin_watch_debounce.setValue(600)
        w_row3.addWidget(self.spin_watch_debounce)
        w_lay.addLayout(w_row3)

        watch_hint: QLabel = QLabel(
            "Placeholders for Direct Actions: {file_path}, {file_name}, {file_stem}, {file_ext}, {watch_dir}"
        )
        watch_hint.setWordWrap(True)
        w_lay.addWidget(watch_hint)
        sched_lay.addWidget(self.watch_box)

        self.file_watch_box: QWidget = QWidget()
        self.file_watch_box.setObjectName("taskSubContainer")
        file_watch_lay: QVBoxLayout = QVBoxLayout(self.file_watch_box)
        file_watch_lay.setContentsMargins(0, 0, 0, 0)
        file_watch_lay.setSpacing(8)

        file_path_row: QHBoxLayout = QHBoxLayout()
        file_path_row.addWidget(QLabel("File Path:"))
        self.edit_file_watch_path: QLineEdit = QLineEdit()
        self.edit_file_watch_path.setPlaceholderText(
            "Absolute path to the file (it may not exist yet)"
        )
        file_path_row.addWidget(self.edit_file_watch_path, 1)
        self.btn_file_watch_browse: QPushButton = QPushButton("Browse")
        self.btn_file_watch_browse.clicked.connect(
            self._browse_file_watch_path
        )
        file_path_row.addWidget(self.btn_file_watch_browse)
        file_watch_lay.addLayout(file_path_row)

        file_events_row: QHBoxLayout = QHBoxLayout()
        file_events_row.addWidget(QLabel("Trigger On:"))
        self.check_file_created: QCheckBox = QCheckBox("Created")
        self.check_file_modified: QCheckBox = QCheckBox("Modified")
        self.check_file_deleted: QCheckBox = QCheckBox("Deleted")
        self.check_file_created.setChecked(True)
        self.check_file_modified.setChecked(True)
        file_events_row.addWidget(self.check_file_created)
        file_events_row.addWidget(self.check_file_modified)
        file_events_row.addWidget(self.check_file_deleted)
        file_events_row.addStretch()
        file_watch_lay.addLayout(file_events_row)

        file_options_row: QHBoxLayout = QHBoxLayout()
        self.toggle_file_process_existing: ModernToggleSwitch = (
            ModernToggleSwitch("Process Existing File Once")
        )
        file_options_row.addWidget(self.toggle_file_process_existing)
        file_options_row.addStretch()
        file_options_row.addWidget(QLabel("Debounce (ms):"))
        self.spin_file_watch_debounce: QSpinBox = QSpinBox()
        self.spin_file_watch_debounce.setRange(100, 30000)
        self.spin_file_watch_debounce.setValue(600)
        file_options_row.addWidget(self.spin_file_watch_debounce)
        file_watch_lay.addLayout(file_options_row)

        file_watch_hint: QLabel = QLabel(
            "Placeholders: {file_path}, {file_name}, {file_stem}, "
            "{file_ext}, {file_exists}, {watch_dir}"
        )
        file_watch_hint.setWordWrap(True)
        file_watch_lay.addWidget(file_watch_hint)
        sched_lay.addWidget(self.file_watch_box)

        self.process_box: QWidget = QWidget()
        self.process_box.setObjectName("taskSubContainer")
        process_lay: QVBoxLayout = QVBoxLayout(self.process_box)
        process_lay.setContentsMargins(0, 0, 0, 0)
        process_lay.setSpacing(8)

        process_row1: QHBoxLayout = QHBoxLayout()
        process_row1.addWidget(QLabel("Process Name:"))
        self.edit_process_name: QLineEdit = QLineEdit()
        self.edit_process_name.setPlaceholderText("e.g., chrome.exe")
        process_row1.addWidget(self.edit_process_name, 1)
        process_lay.addLayout(process_row1)

        process_row2: QHBoxLayout = QHBoxLayout()
        process_row2.addWidget(QLabel("Executable Contains:"))
        self.edit_process_exe: QLineEdit = QLineEdit()
        self.edit_process_exe.setPlaceholderText("optional executable path filter")
        process_row2.addWidget(self.edit_process_exe, 1)
        process_row2.addWidget(QLabel("Folder Prefix:"))
        self.edit_process_folder: QLineEdit = QLineEdit()
        self.edit_process_folder.setPlaceholderText("optional process folder")
        process_row2.addWidget(self.edit_process_folder, 1)
        process_lay.addLayout(process_row2)

        self.toggle_process_existing: ModernToggleSwitch = ModernToggleSwitch(
            "Include processes already running when monitoring starts"
        )
        process_lay.addWidget(self.toggle_process_existing)

        process_hint: QLabel = QLabel(
            "At least one process filter is required. Event context: "
            "{process.pid}, {process.create_time}, {process.name}, {process.exe}."
        )
        process_hint.setWordWrap(True)
        process_lay.addWidget(process_hint)
        sched_lay.addWidget(self.process_box)

        layout.addWidget(sched_frame)

        # Section 2: If (Optional Guard Condition & Fire Policy)
        self.cond_frame: QFrame = QFrame()
        cond_frame: QFrame = self.cond_frame
        cond_frame.setObjectName("taskSectionFrame")
        cond_lay: QVBoxLayout = QVBoxLayout(cond_frame)
        cond_lay.setContentsMargins(12, 10, 12, 12)
        cond_lay.setSpacing(8)

        cond_hdr_row: QHBoxLayout = QHBoxLayout()
        cond_hdr_row.setContentsMargins(0, 0, 0, 0)
        cond_hdr: QLabel = QLabel("2. If (Optional Guard Condition)")
        cond_hdr.setObjectName("taskSectionHeader")
        cond_hdr_row.addWidget(cond_hdr)
        cond_hdr_row.addStretch()
        self.toggle_use_condition: ModernToggleSwitch = ModernToggleSwitch("Enable Guard")
        self.toggle_use_condition.toggled.connect(self._sync_visibility)
        self.toggle_use_condition.toggled.connect(
            self._schedule_guard_layout_diagnostic
        )
        cond_hdr_row.addWidget(self.toggle_use_condition)
        cond_lay.addLayout(cond_hdr_row)

        self.cond_body: QWidget = QWidget()
        self.cond_body.setObjectName("taskSubContainer")
        cb_lay: QVBoxLayout = QVBoxLayout(self.cond_body)
        cb_lay.setContentsMargins(0, 0, 0, 0)
        cb_lay.setSpacing(8)

        condition_operator_row: QHBoxLayout = QHBoxLayout()
        condition_operator_row.addWidget(QLabel("Combine conditions using:"))
        self.combo_condition_operator: QComboBox = QComboBox()
        self.combo_condition_operator.addItem("AND (all must match)", "AND")
        self.combo_condition_operator.addItem("OR (any may match)", "OR")
        condition_operator_row.addWidget(self.combo_condition_operator, 1)

        self.btn_add_condition: QPushButton = QPushButton("Add Condition")
        self.btn_add_condition.clicked.connect(self._add_condition_row)
        condition_operator_row.addWidget(self.btn_add_condition)
        cb_lay.addLayout(condition_operator_row)

        self.condition_rows_layout: QVBoxLayout = QVBoxLayout()
        self.condition_rows_layout.setSpacing(6)
        cb_lay.addLayout(self.condition_rows_layout)

        self.condition_rows: List[Dict[str, Any]] = []
        self._add_condition_row()

        fp_row: QHBoxLayout = QHBoxLayout()
        fp_row.addWidget(QLabel("Fire Policy:"))
        self.combo_fire_policy: QComboBox = QComboBox()
        self.combo_fire_policy.addItem("Always (fire every match)", "always")
        self.combo_fire_policy.addItem("On Change (rising-edge once until reset)", "on_change")
        self.combo_fire_policy.addItem("Cooldown (minimum seconds between fires)", "cooldown")
        self.combo_fire_policy.currentIndexChanged.connect(self._sync_visibility)
        fp_row.addWidget(self.combo_fire_policy, 1)
        cb_lay.addLayout(fp_row)

        self.cooldown_row: QWidget = QWidget()
        cooldown_lay: QHBoxLayout = QHBoxLayout(self.cooldown_row)
        cooldown_lay.setContentsMargins(0, 0, 0, 0)
        self.lbl_cooldown: QLabel = QLabel("Cooldown (s):")
        self.spin_cooldown: QSpinBox = QSpinBox()
        self.spin_cooldown.setRange(5, 86400)
        self.spin_cooldown.setValue(1800)
        cooldown_lay.addWidget(self.lbl_cooldown)
        cooldown_lay.addWidget(self.spin_cooldown)
        cooldown_lay.addStretch()
        cb_lay.addWidget(self.cooldown_row)
        cond_lay.addWidget(self.cond_body)

        layout.addWidget(cond_frame)

        # Section 3: Then (Action)
        self.proc_frame: QFrame = QFrame()
        proc_frame: QFrame = self.proc_frame
        proc_frame.setObjectName("taskSectionFrame")
        proc_lay: QVBoxLayout = QVBoxLayout(proc_frame)
        proc_lay.setContentsMargins(12, 10, 12, 12)
        proc_lay.setSpacing(8)
        proc_hdr: QLabel = QLabel("3. Then (Action)")
        proc_hdr.setObjectName("taskSectionHeader")
        proc_lay.addWidget(proc_hdr)

        self.combo_proc_mode: QComboBox = QComboBox()
        self.combo_proc_mode.addItem("Direct Tool Call(s) — Zero AI / Zero Token Overhead", "direct")
        self.combo_proc_mode.addItem("Flow / Logic Steps — Interactive Prompts, Notifications & Branching", "flow")
        self.combo_proc_mode.addItem("AI Agent Prompt (SLM) — Restricted Tool Loop", "slm")
        self.combo_proc_mode.currentIndexChanged.connect(self._sync_visibility)
        proc_lay.addWidget(self.combo_proc_mode)

        self.direct_box: QWidget = QWidget()
        self.direct_box.setObjectName("taskSubContainer")
        dir_lay: QVBoxLayout = QVBoxLayout(self.direct_box)
        dir_lay.setContentsMargins(0, 0, 0, 0)
        dir_lay.addWidget(QLabel("Direct Actions JSON List ([{\"tool_name\": \"send_notification\", \"tool_args\": {...}}]):"))
        self.edit_direct_actions: QTextEdit = QTextEdit()
        self.edit_direct_actions.setMinimumHeight(105)
        self.edit_direct_actions.setPlainText(
            json.dumps(
                [
                    {
                        "tool_name": "send_notification",
                        "tool_args": {
                            "title": "Ethorax Reminder",
                            "message": "Scheduled task triggered!",
                        },
                    }
                ],
                indent=4,
            )
        )
        dir_lay.addWidget(self.edit_direct_actions)
        proc_lay.addWidget(self.direct_box)

        self.flow_box: QWidget = QWidget()
        self.flow_box.setObjectName("taskSubContainer")
        flow_lay: QVBoxLayout = QVBoxLayout(self.flow_box)
        flow_lay.setContentsMargins(0, 0, 0, 0)
        flow_lay.addWidget(
            QLabel("Flow Steps JSON List (notify, prompt, tool, if, switch, set_var — Zero AI Overhead):")
        )
        self.edit_flow_steps: QTextEdit = QTextEdit()
        self.edit_flow_steps.setMinimumHeight(135)
        self.edit_flow_steps.setPlainText(
            json.dumps(
                [
                    {
                        "type": "notify",
                        "title": "File Detected",
                        "message": "Found {file_name}. Click me to choose an action.",
                        "duration_ms": 12000,
                        "on_click": [
                            {
                                "type": "prompt",
                                "question": "Move {file_name}?",
                                "options": ["yes", "no"],
                                "placeholder": "Type yes, no, or a custom folder (Enter=yes, Esc=cancel)",
                                "var_name": "custom_var",
                                "cases": {
                                    "yes": [
                                        {
                                            "type": "tool",
                                            "tool_name": "send_notification",
                                            "tool_args": {
                                                "title": "Confirmed",
                                                "message": "Handled {file_name}",
                                            },
                                        }
                                    ],
                                    "no": [],
                                },
                                "on_custom": [
                                    {
                                        "type": "tool",
                                        "tool_name": "move_path",
                                        "tool_args": {
                                            "source": "{file_path}",
                                            "destination": "{custom_var}",
                                            "conflict_policy": "rename",
                                            "into_directory": True,
                                        },
                                    }
                                ],
                                "on_blank": "yes",
                                "on_dismiss": [],
                            }
                        ],
                    }
                ],
                indent=4,
            )
        )
        flow_lay.addWidget(self.edit_flow_steps)
        proc_lay.addWidget(self.flow_box)

        self.slm_box: QWidget = QWidget()
        self.slm_box.setObjectName("taskSubContainer")
        slm_lay: QVBoxLayout = QVBoxLayout(self.slm_box)
        slm_lay.setContentsMargins(0, 0, 0, 0)
        slm_lay.addWidget(QLabel("SLM Agent Prompt:"))
        self.edit_slm_prompt: QTextEdit = QTextEdit()
        self.edit_slm_prompt.setMinimumHeight(80)
        self.edit_slm_prompt.setPlaceholderText("Check current conditions and send a concise notification.")
        slm_lay.addWidget(self.edit_slm_prompt)
        slm_lay.addWidget(QLabel("Allowed Tool Names (comma-separated):"))
        self.edit_allowed_tools: QLineEdit = QLineEdit("send_notification")
        slm_lay.addWidget(self.edit_allowed_tools)
        proc_lay.addWidget(self.slm_box)
        layout.addWidget(proc_frame)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        btn_row: QHBoxLayout = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel: QPushButton = QPushButton("Cancel")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_ok: QPushButton = QPushButton("Save Task")
        btn_ok.clicked.connect(self._on_accept)
        btn_row.addWidget(btn_ok)
        root.addLayout(btn_row)

        self._apply_theme_styles()
        theme_manager.theme_changed.connect(self._apply_theme_styles)

        if existing_task:
            self._populate(existing_task)
        self._sync_visibility()

    def _apply_theme_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        c: Dict[str, str] = get_colors()
        extra_qss: str = f"""
QScrollArea#taskEditorScroll {{
    background-color: {c["bg_surface"]};
    border: none;
}}
QWidget#taskEditorViewport,
QWidget#taskScrollBody {{
    background-color: {c["bg_surface"]};
    color: {c["text_primary"]};
}}
QWidget#taskSubContainer {{
    background: transparent;
}}
QFrame#taskSectionFrame {{
    background-color: {c["bg_card"]};
    border: 1px solid {color_with_alpha(c["accent"], 0.28)};
    border-radius: 8px;
}}
QLabel {{
    font-size: 12px;
    border: none;
}}
QLabel#taskSectionHeader {{
    color: {c["accent"]};
    background: transparent;
    border: none;
    font-weight: 700;
    font-size: 13px;
}}
QLineEdit, QComboBox, QSpinBox, QTextEdit {{
    padding: 6px 9px;
    font-size: 12px;
}}
QLineEdit, QComboBox, QSpinBox {{
    min-height: 22px;
}}
QPushButton {{
    padding: 7px 14px;
}}
"""
        self.setStyleSheet(build_base_qss(colors=c, extra_qss=extra_qss))
        for combo in (
            self.combo_sched_type,
            self.combo_interval_unit,
            self.combo_cal_freq,
            self.combo_dow,
            self.combo_fire_policy,
            self.combo_proc_mode,
            self.combo_watch_mode,
            self.combo_condition_operator,
        ):
            style_combobox_popup(combo)
        for sw in self.findChildren(ModernToggleSwitch):
            sw.update()

    def _add_condition_row(
        self,
        initial: Optional[Dict[str, Any]] = None,
    ) -> None:
        item: Dict[str, Any] = initial if isinstance(initial, dict) else {}

        row_widget: QWidget = QWidget()
        row_layout: QVBoxLayout = QVBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 4, 0, 4)
        row_layout.setSpacing(4)

        first_row: QHBoxLayout = QHBoxLayout()
        type_combo: QComboBox = QComboBox()
        type_combo.addItem("Tool Result", "tool")
        type_combo.addItem("User Idle", "user_idle")
        type_combo.addItem("Process CPU", "process_cpu")
        type_combo.addItem("Process No Network", "process_no_network")

        initial_type: str = str(item.get("type", "tool"))
        type_index: int = type_combo.findData(initial_type)
        type_combo.setCurrentIndex(type_index if type_index >= 0 else 0)
        first_row.addWidget(type_combo)

        tool_name: QLineEdit = QLineEdit(str(item.get("tool_name", "")))
        tool_name.setPlaceholderText("Tool name")
        first_row.addWidget(tool_name, 2)

        extract_path: QLineEdit = QLineEdit(str(item.get("extract_path", "")))
        extract_path.setPlaceholderText("Extract path (optional)")
        first_row.addWidget(extract_path, 2)
        row_layout.addLayout(first_row)

        second_row: QHBoxLayout = QHBoxLayout()
        tool_args: QLineEdit = QLineEdit(
            json.dumps(item.get("tool_args", {}))
            if isinstance(item.get("tool_args", {}), dict)
            else "{}"
        )
        tool_args.setPlaceholderText("Tool arguments JSON")
        second_row.addWidget(tool_args, 2)

        operator_combo: QComboBox = QComboBox()
        operator_combo.addItems(
            ["==", "!=", ">", "<", ">=", "<=", "contains", "regex"]
        )
        operator_value: str = str(item.get("operator", ">="))
        operator_index: int = operator_combo.findText(operator_value)
        operator_combo.setCurrentIndex(
            operator_index if operator_index >= 0 else 4
        )
        second_row.addWidget(operator_combo)

        target_value: QLineEdit = QLineEdit(str(item.get("target_value", "")))
        target_value.setPlaceholderText("Target value")
        second_row.addWidget(target_value, 1)

        sample_count: QSpinBox = QSpinBox()
        sample_count.setRange(1, 10)
        sample_count.setValue(
            max(1, min(10, int(item.get("sample_count", 3) or 3)))
        )
        second_row.addWidget(sample_count)

        remove_button: QPushButton = QPushButton("Remove")
        second_row.addWidget(remove_button)
        row_layout.addLayout(second_row)

        row: Dict[str, Any] = {
            "widget": row_widget,
            "type": type_combo,
            "tool_name": tool_name,
            "extract_path": extract_path,
            "tool_args": tool_args,
            "operator": operator_combo,
            "target_value": target_value,
            "sample_count": sample_count,
        }

        self.condition_rows.append(row)
        self.condition_rows_layout.addWidget(row_widget)

        type_combo.currentIndexChanged.connect(
            lambda _index, current_row=row:
                self._sync_condition_row_visibility(current_row)
        )
        remove_button.clicked.connect(
            lambda _checked=False, current_row=row:
                self._remove_condition_row(current_row)
        )

        self._sync_condition_row_visibility(row)

    def _remove_condition_row(self, row: Dict[str, Any]) -> None:
        if row not in self.condition_rows:
            return

        self.condition_rows.remove(row)
        widget = row.get("widget")
        if isinstance(widget, QWidget):
            self.condition_rows_layout.removeWidget(widget)
            widget.hide()
            widget.deleteLater()

    def _clear_condition_rows(self) -> None:
        for row in list(self.condition_rows):
            self._remove_condition_row(row)

    def _sync_condition_row_visibility(
        self,
        row: Dict[str, Any],
    ) -> None:
        type_combo = row.get("type")
        if not isinstance(type_combo, QComboBox):
            return

        condition_type: str = str(type_combo.currentData() or "tool")
        is_tool: bool = condition_type == "tool"
        uses_samples: bool = condition_type in (
            "process_cpu",
            "process_no_network",
        )

        for key in ("tool_name", "extract_path", "tool_args"):
            widget = row.get(key)
            if isinstance(widget, QWidget):
                widget.setVisible(is_tool)

        sample_widget = row.get("sample_count")
        if isinstance(sample_widget, QWidget):
            sample_widget.setVisible(uses_samples)

    def _serialize_condition_rows(
        self,
        sched_type: str,
    ) -> Optional[Dict[str, Any]]:
        if not self.toggle_use_condition.isChecked():
            return None

        if not self.condition_rows:
            notification_manager.notify(
                "Invalid Condition",
                "Add at least one condition or disable the guard.",
                level="warning",
            )
            return None

        items: List[Dict[str, Any]] = []

        for index, row in enumerate(self.condition_rows, start=1):
            type_combo = row["type"]
            operator_combo = row["operator"]
            target_widget = row["target_value"]

            condition_type: str = str(type_combo.currentData() or "tool")
            operator: str = operator_combo.currentText().strip()
            target: str = target_widget.text().strip()

            item: Dict[str, Any] = {
                "type": condition_type,
                "enabled": True,
                "operator": operator,
                "target_value": target,
            }

            if condition_type == "tool":
                tool_name: str = row["tool_name"].text().strip()
                if not tool_name:
                    notification_manager.notify(
                        "Invalid Condition",
                        f"Condition {index}: provide a tool name.",
                        level="warning",
                    )
                    return None

                try:
                    parsed_args = json.loads(
                        row["tool_args"].text().strip() or "{}"
                    )
                    if not isinstance(parsed_args, dict):
                        raise ValueError("Tool arguments must be a JSON object.")
                except Exception as exc:
                    notification_manager.notify(
                        "Invalid Condition JSON",
                        f"Condition {index}: {exc}",
                        level="error",
                    )
                    return None

                item.update({
                    "tool_name": tool_name,
                    "tool_args": parsed_args,
                    "extract_path": row["extract_path"].text().strip(),
                })

            if condition_type in ("process_cpu", "process_no_network"):
                item["sample_count"] = row["sample_count"].value()

            items.append(item)

        return {
            "operator": str(
                self.combo_condition_operator.currentData() or "AND"
            ),
            "items": items,
        }

    def _browse_file_watch_path(self) -> None:
        current_path: str = self.edit_file_watch_path.text().strip()
        selected_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select File to Watch",
            current_path,
        )
        if selected_path:
            self.edit_file_watch_path.setText(selected_path)

    def _populate(self, task: Dict[str, Any]) -> None:
        self.edit_name.setText(str(task.get("name", "")))
        self.toggle_enabled.setChecked(bool(task.get("enabled", True)))
        self.toggle_auto_disable.setChecked(bool(task.get("auto_disable_on_fire", False)))

        sched: Dict[str, Any] = task.get("schedule", {}) or {}
        st: str = str(sched.get("type", "once")).lower()
        idx_st: int = self.combo_sched_type.findData(st)
        self.combo_sched_type.setCurrentIndex(idx_st if idx_st >= 0 else 0)
        self.edit_run_at.setText(str(sched.get("run_at", "")))
        sec_val: int = max(5, int(sched.get("interval_sec", 300) or 300))
        if sec_val % 3600 == 0:
            self.spin_interval_val.setValue(sec_val // 3600)
            self.combo_interval_unit.setCurrentIndex(2)
        elif sec_val % 60 == 0:
            self.spin_interval_val.setValue(sec_val // 60)
            self.combo_interval_unit.setCurrentIndex(1)
        else:
            self.spin_interval_val.setValue(sec_val)
            self.combo_interval_unit.setCurrentIndex(0)

        cal: Dict[str, Any] = sched.get("calendar", {}) or {}
        idx_cf: int = self.combo_cal_freq.findData(str(cal.get("frequency", "daily")).lower())
        self.combo_cal_freq.setCurrentIndex(idx_cf if idx_cf >= 0 else 0)
        self.edit_cal_time.setText(str(cal.get("time", "09:00")))
        dow_val: int = int(cal.get("day_of_week", 0) or 0)
        self.combo_dow.setCurrentIndex(max(0, min(6, dow_val)))
        self.spin_dom.setValue(max(1, min(31, int(cal.get("day_of_month", 1) or 1))))
        self.spin_month.setValue(max(1, min(12, int(cal.get("month", 1) or 1))))

        watch_cfg: Dict[str, Any] = sched.get("watch", {}) or {}
        self.edit_watch_path.setText(str(watch_cfg.get("path", "")))
        self.edit_watch_exts.setText(", ".join(list(watch_cfg.get("extensions") or [])))
        self.edit_watch_pattern.setText(str(watch_cfg.get("pattern", "")))
        w_events: List[str] = list(watch_cfg.get("events") or ["created"])
        w_has_mod: bool = "modified" in w_events and not bool(watch_cfg.get("new_only", False))
        w_proc_ex: bool = bool(watch_cfg.get("process_existing", False)) and not bool(watch_cfg.get("new_only", False))
        if not w_has_mod and not w_proc_ex:
            w_mode_key: str = "new_only"
        elif not w_has_mod and w_proc_ex:
            w_mode_key = "existing_and_new"
        elif w_has_mod and not w_proc_ex:
            w_mode_key = "created_and_modified"
        else:
            w_mode_key = "all"
        idx_wm: int = self.combo_watch_mode.findData(w_mode_key)
        self.combo_watch_mode.setCurrentIndex(idx_wm if idx_wm >= 0 else 0)
        self.toggle_watch_recursive.setChecked(bool(watch_cfg.get("recursive", False)))
        self.spin_watch_debounce.setValue(max(100, min(30000, int(watch_cfg.get("debounce_ms", 600) or 600))))

        raw_file_watch_cfg = sched.get("file_watch", {})
        file_watch_cfg: Dict[str, Any] = (
            raw_file_watch_cfg
            if isinstance(raw_file_watch_cfg, dict)
            else {}
        )
        self.edit_file_watch_path.setText(
            str(file_watch_cfg.get("path", ""))
        )
        file_events: List[str] = list(
            file_watch_cfg.get("events") or ["created", "modified"]
        )
        self.check_file_created.setChecked("created" in file_events)
        self.check_file_modified.setChecked("modified" in file_events)
        self.check_file_deleted.setChecked("deleted" in file_events)
        self.toggle_file_process_existing.setChecked(
            bool(file_watch_cfg.get("process_existing", False))
        )
        self.spin_file_watch_debounce.setValue(
            max(
                100,
                min(30000, int(file_watch_cfg.get("debounce_ms", 600) or 600)),
            )
        )

        raw_process_cfg = sched.get("process", {})
        process_cfg: Dict[str, Any] = (
            raw_process_cfg if isinstance(raw_process_cfg, dict) else {}
        )

        self.edit_process_name.setText(
            str(process_cfg.get("process_name", ""))
        )
        self.edit_process_exe.setText(
            str(process_cfg.get("exe_contains", ""))
        )
        self.edit_process_folder.setText(
            str(process_cfg.get("folder_path", ""))
        )
        self.toggle_process_existing.setChecked(
            bool(process_cfg.get("process_existing", False))
        )

        cond = task.get("condition")
        condition_data: Dict[str, Any] = (
            cond if isinstance(cond, dict) else {}
        )

        self._clear_condition_rows()
        condition_items = condition_data.get("items")

        if isinstance(condition_items, list):
            self.toggle_use_condition.setChecked(bool(condition_items))

            condition_operator: str = str(
                condition_data.get("operator", "AND")
            ).upper()
            condition_operator_index: int = (
                self.combo_condition_operator.findData(condition_operator)
            )
            self.combo_condition_operator.setCurrentIndex(
                condition_operator_index
                if condition_operator_index >= 0
                else 0
            )

            for condition_item in condition_items:
                if isinstance(condition_item, dict):
                    self._add_condition_row(condition_item)

        else:
            self.toggle_use_condition.setChecked(False)
            self._add_condition_row()

        fp: Dict[str, Any] = task.get("fire_policy", {}) or {}
        idx_fp: int = self.combo_fire_policy.findData(str(fp.get("mode", "always")).lower())
        self.combo_fire_policy.setCurrentIndex(idx_fp if idx_fp >= 0 else 0)
        self.spin_cooldown.setValue(max(5, int(fp.get("cooldown_sec", 1800) or 1800)))

        proc: Dict[str, Any] = task.get("process", {}) or {}
        idx_pm: int = self.combo_proc_mode.findData(str(proc.get("mode", "direct")).lower())
        self.combo_proc_mode.setCurrentIndex(idx_pm if idx_pm >= 0 else 0)
        self.edit_direct_actions.setPlainText(json.dumps(proc.get("direct_actions", []), indent=4))
        if proc.get("steps"):
            self.edit_flow_steps.setPlainText(json.dumps(proc.get("steps", []), indent=4))
        self.edit_slm_prompt.setPlainText(str(proc.get("slm_prompt", "")))
        self.edit_allowed_tools.setText(", ".join(proc.get("allowed_tools", [])))

    def _sync_visibility(self) -> None:
        st: str = str(self.combo_sched_type.currentData() or "once")
        self.once_box.setVisible(st == "once")
        self.interval_box.setVisible(st == "interval")
        self.calendar_box.setVisible(st == "calendar")
        self.watch_box.setVisible(st == "watch")
        self.file_watch_box.setVisible(st == "file")
        self.process_box.setVisible(st == "process")

        self.cond_frame.setVisible(True)
        self.proc_frame.setVisible(True)

        cf: str = str(self.combo_cal_freq.currentData() or "daily")
        self.lbl_dow.setVisible(cf == "weekly")
        self.combo_dow.setVisible(cf == "weekly")
        self.lbl_month.setVisible(cf == "annually")
        self.spin_month.setVisible(cf == "annually")
        self.lbl_dom.setVisible(cf in ("monthly", "annually"))
        self.spin_dom.setVisible(cf in ("monthly", "annually"))

        use_cond: bool = self.toggle_use_condition.isChecked()
        self.cond_body.setVisible(use_cond)
        fp_mode: str = str(self.combo_fire_policy.currentData() or "always")
        self.cooldown_row.setVisible(fp_mode == "cooldown")

        pm: str = str(self.combo_proc_mode.currentData() or "direct")
        self.direct_box.setVisible(pm == "direct")
        self.flow_box.setVisible(pm == "flow")
        self.slm_box.setVisible(pm == "slm")

    def _on_accept(self) -> None:
        name: str = self.edit_name.text().strip()
        if not name:
            notification_manager.notify(
                "Invalid Task",
                "Please provide a task name.",
                level="warning",
            )
            return

        sched_type: str = str(
            self.combo_sched_type.currentData() or "once"
        )

        if sched_type == "watch" and not self.edit_watch_path.text().strip():
            notification_manager.notify(
                "Invalid Watch Task",
                "Please provide a Watch Folder path.",
                level="warning",
            )
            return

        file_watch_path: str = self.edit_file_watch_path.text().strip()
        file_watch_events: List[str] = [
            event_name
            for event_name, checked in (
                ("created", self.check_file_created.isChecked()),
                ("modified", self.check_file_modified.isChecked()),
                ("deleted", self.check_file_deleted.isChecked()),
            )
            if checked
        ]

        if sched_type == "file" and not file_watch_path:
            notification_manager.notify(
                "Invalid File Watch Task",
                "Please provide the exact file path to watch.",
                level="warning",
            )
            return

        if sched_type == "file" and not file_watch_events:
            notification_manager.notify(
                "Invalid File Watch Task",
                "Select at least one file event: Created, Modified, or Deleted.",
                level="warning",
            )
            return

        process_name: str = self.edit_process_name.text().strip()
        process_exe: str = self.edit_process_exe.text().strip()
        process_folder: str = self.edit_process_folder.text().strip()

        if sched_type == "process" and not any(
            (process_name, process_exe, process_folder)
        ):
            notification_manager.notify(
                "Invalid Process Trigger",
                "Provide at least one process filter: name, executable "
                "path, or folder prefix.",
                level="warning",
            )
            return

        unit_mult: int = int(self.combo_interval_unit.currentData() or 1)
        schedule: Dict[str, Any] = {
            "type": sched_type,
            "run_at": self.edit_run_at.text().strip(),
            "interval_sec": max(
                5,
                self.spin_interval_val.value() * unit_mult,
            ),
            "calendar": {
                "frequency": str(
                    self.combo_cal_freq.currentData() or "daily"
                ),
                "time": self.edit_cal_time.text().strip() or "09:00",
                "day_of_week": int(self.combo_dow.currentData() or 0),
                "day_of_month": self.spin_dom.value(),
                "month": self.spin_month.value(),
            },
            "watch": {
                "path": self.edit_watch_path.text().strip(),
                "extensions": [
                    extension.strip()
                    for extension in self.edit_watch_exts.text().split(",")
                    if extension.strip()
                ],
                "pattern": self.edit_watch_pattern.text().strip(),
                "events": (
                    ["created", "modified"]
                    if str(
                        self.combo_watch_mode.currentData() or "new_only"
                    ) in ("created_and_modified", "all")
                    else ["created"]
                ),
                "new_only": str(
                    self.combo_watch_mode.currentData() or "new_only"
                ) == "new_only",
                "recursive": self.toggle_watch_recursive.isChecked(),
                "process_existing": str(
                    self.combo_watch_mode.currentData() or "new_only"
                ) in ("existing_and_new", "all"),
                "debounce_ms": self.spin_watch_debounce.value(),
                "ignore_temp": True,
            },
            "file_watch": {
                "path": file_watch_path,
                "events": file_watch_events,
                "process_existing": (
                    self.toggle_file_process_existing.isChecked()
                ),
                "debounce_ms": self.spin_file_watch_debounce.value(),
            },
        }

        if sched_type == "process":
            schedule["process"] = {
                "process_name": process_name,
                "exe_contains": process_exe,
                "folder_path": process_folder,
                "process_existing": self.toggle_process_existing.isChecked(),
            }

        condition: Optional[Dict[str, Any]] = None
        if self.toggle_use_condition.isChecked():
            condition = self._serialize_condition_rows(sched_type)
            if condition is None:
                return

        fire_policy: Dict[str, Any] = {
            "mode": str(
                self.combo_fire_policy.currentData() or "always"
            ),
            "cooldown_sec": self.spin_cooldown.value(),
        }

        proc_mode: str = str(
            self.combo_proc_mode.currentData() or "direct"
        )
        direct_actions: List[Dict[str, Any]] = []
        flow_steps: List[Dict[str, Any]] = []

        if proc_mode == "direct":
            try:
                parsed_actions = json.loads(
                    self.edit_direct_actions.toPlainText().strip() or "[]"
                )
                if not isinstance(parsed_actions, list):
                    raise ValueError("Direct actions must be a JSON list.")
                direct_actions = parsed_actions
            except Exception as exc:
                notification_manager.notify(
                    "Invalid Direct Actions JSON",
                    str(exc),
                    level="error",
                )
                return

        elif proc_mode == "flow":
            try:
                parsed_steps = json.loads(
                    self.edit_flow_steps.toPlainText().strip() or "[]"
                )
                if not isinstance(parsed_steps, list):
                    raise ValueError("Flow steps must be a JSON list.")
                flow_steps = parsed_steps
            except Exception as exc:
                notification_manager.notify(
                    "Invalid Flow Steps JSON",
                    str(exc),
                    level="error",
                )
                return

        allowed_tools: List[str] = [
            tool.strip()
            for tool in self.edit_allowed_tools.text().split(",")
            if tool.strip()
        ]
        process: Dict[str, Any] = {
            "mode": proc_mode,
            "direct_actions": direct_actions,
            "steps": flow_steps,
            "slm_prompt": self.edit_slm_prompt.toPlainText().strip(),
            "allowed_tools": allowed_tools,
        }

        self.result_payload = {
            "name": name,
            "enabled": self.toggle_enabled.isChecked(),
            "auto_disable_on_fire": self.toggle_auto_disable.isChecked(),
            "schedule": schedule,
            "condition": condition,
            "fire_policy": fire_policy,
            "process": process,
        }
        self.accept()

    def _schedule_guard_layout_diagnostic(
        self, checked: bool
    ) -> None:
        """Capture the condition layout after a guard toggle."""
        logger.info(
            "[TaskEditorRuntimeUI] Guard toggle changed: "
            f"checked={checked}; scheduling layout capture."
        )
        QTimer.singleShot(300, self._log_runtime_layout_diagnostic)

    def _schedule_runtime_layout_diagnostic(self) -> None:
        """Schedule one post-layout diagnostic for this dialog."""
        if self._runtime_layout_diagnostic_scheduled:
            return

        self._runtime_layout_diagnostic_scheduled = True
        QTimer.singleShot(150, self._log_runtime_layout_diagnostic)

    def _log_runtime_layout_diagnostic(self) -> None:
        """Log widget geometry without logging user-entered content."""
        prefix = "[TaskEditorRuntimeUI]"

        logger.info(
            f"{prefix} ===== Task Editor widget diagnostic ====="
        )
        logger.info(
            f"{prefix} Dialog geometry={self.geometry().getRect()}, "
            f"size={self.width()}x{self.height()}"
        )
        logger.info(
            f"{prefix} Guard state: "
            f"checked={self.toggle_use_condition.isChecked()}, "
            f"cond_body_visible={self.cond_body.isVisible()}, "
            f"cond_body_visible_to_dialog="
            f"{self.cond_body.isVisibleTo(self)}, "
            f"cond_body_geometry={self.cond_body.geometry().getRect()}, "
            f"cond_body_size={self.cond_body.width()}x"
            f"{self.cond_body.height()}"
        )

        widgets: List[QWidget] = [self]
        widgets.extend(self.findChildren(QWidget))

        for index, widget in enumerate(widgets):
            class_name = widget.metaObject().className()
            object_name = widget.objectName() or "<unnamed>"
            parent = widget.parentWidget()

            if parent is None:
                parent_name = "<none>"
            else:
                parent_name = (
                    parent.objectName()
                    or parent.metaObject().className()
                )

            details = ""

            if isinstance(widget, QLabel):
                details = f", label={widget.text()!r}"
            elif isinstance(widget, QComboBox):
                details = (
                    f", current_index={widget.currentIndex()}, "
                    f"current_text={widget.currentText()!r}, "
                    f"items={widget.count()}"
                )
            elif isinstance(widget, QSpinBox):
                details = (
                    f", value={widget.value()}, "
                    f"range={widget.minimum()}..{widget.maximum()}"
                )
            elif isinstance(widget, QPushButton):
                details = f", button_text={widget.text()!r}"

            hint = widget.sizeHint()

            logger.info(
                f"{prefix} WIDGET[{index}] "
                f"class={class_name}, object={object_name!r}, "
                f"parent={parent_name!r}, "
                f"visible={widget.isVisible()}, "
                f"geometry={widget.geometry().getRect()}, "
                f"minimum_width={widget.minimumWidth()}, "
                f"size_hint={hint.width()}x{hint.height()}"
                f"{details}"
            )

        def log_layout_tree(layout: QLayout, depth: int = 0) -> None:
            indent = "  " * depth

            logger.info(
                f"{prefix} {indent}LAYOUT "
                f"class={layout.metaObject().className()}, "
                f"items={layout.count()}, "
                f"geometry={layout.geometry().getRect()}, "
                f"spacing={layout.spacing()}"
            )

            for item_index in range(layout.count()):
                item = layout.itemAt(item_index)
                if item is None:
                    continue

                child_layout = item.layout()
                child_widget = item.widget()

                if child_layout is not None:
                    log_layout_tree(child_layout, depth + 1)
                elif child_widget is not None:
                    logger.info(
                        f"{prefix} {indent}ITEM[{item_index}] "
                        f"class={child_widget.metaObject().className()}, "
                        f"object={child_widget.objectName() or '<unnamed>'!r}, "
                        f"geometry={child_widget.geometry().getRect()}, "
                        f"visible={child_widget.isVisible()}"
                    )

        root_layout = self.layout()
        if root_layout is not None:
            logger.info(f"{prefix} ===== Root layout tree =====")
            log_layout_tree(root_layout)

        logger.info(
            f"{prefix} ===== End Task Editor widget diagnostic ====="
        )

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)
        self._schedule_runtime_layout_diagnostic()