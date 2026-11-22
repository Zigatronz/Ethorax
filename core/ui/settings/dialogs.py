from __future__ import annotations
import json
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from core.notification import (
    MODERN_SCROLLBAR_QSS,
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    notification_manager,
)
from core.ui.widgets import ModernToggleSwitch, style_combobox_popup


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
            QWidget {
                background-color: transparent;
                color: #e2e8f0;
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

        footer_row: QHBoxLayout = QHBoxLayout()
        footer_row.addStretch()
        btn_close: QPushButton = QPushButton("Close")
        btn_close.setObjectName("secondaryBtn")
        btn_close.clicked.connect(self.reject)
        footer_row.addWidget(btn_close)
        layout.addLayout(footer_row)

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
        from core.mesh import MeshPairWorker, mesh_manager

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


class TaskEditorDialog(QDialog):
    # Progressive-disclosure dark-themed dialog for creating or editing scheduled Ethorax Tasks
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

        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: #10131c;
                color: #e2e8f0;
                font-family: 'Segoe UI', system-ui, sans-serif;
            }}
            QWidget#taskScrollBody {{
                background-color: #10131c;
                color: #e2e8f0;
            }}
            QScrollArea {{
                background-color: #10131c;
                border: none;
            }}
            QScrollArea > QWidget > QWidget {{
                background-color: #10131c;
                color: #e2e8f0;
            }}
            QWidget {{
                background-color: transparent;
                color: #e2e8f0;
            }}
            QLabel {{
                color: #cbd5e1;
                background-color: transparent;
                font-size: 12px;
            }}
            QLineEdit, QComboBox, QSpinBox, QTextEdit {{
                background-color: #0b0d13;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 6px;
                color: #f8fafc;
                padding: 6px 9px;
                font-size: 12px;
            }}
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTextEdit:focus {{
                border: 1px solid #38bdf8;
            }}
            QComboBox QAbstractItemView {{
                background-color: #0b0d13;
                color: #f8fafc;
                selection-background-color: #0284c7;
                selection-color: #ffffff;
                border: 1px solid rgba(56, 189, 248, 0.35);
                outline: none;
            }}
            QPushButton {{
                background-color: #0284c7;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 7px 14px;
                font-weight: 600;
                font-size: 12px;
            }}
            QPushButton:hover {{
                background-color: #0369a1;
            }}
            QPushButton#secondaryBtn {{
                background-color: #1e293b;
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.12);
            }}
            QPushButton#secondaryBtn:hover {{
                background-color: #334155;
                color: #ffffff;
            }}
            {MODERN_SCROLLBAR_QSS}
            """
        )

        root: QVBoxLayout = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        scroll: QScrollArea = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background-color: #10131c; border: none; }")
        scroll.viewport().setStyleSheet("background-color: #10131c; border: none;")

        body: QWidget = QWidget()
        body.setObjectName("taskScrollBody")
        body.setStyleSheet("QWidget#taskScrollBody { background-color: #10131c; color: #e2e8f0; }")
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
        sched_frame.setStyleSheet(
            "QFrame#taskSectionFrame { background-color: #151926; border: 1px solid rgba(56,189,248,0.22); border-radius: 8px; padding: 8px; }"
        )
        sched_lay: QVBoxLayout = QVBoxLayout(sched_frame)
        sched_lay.setSpacing(8)
        sched_hdr: QLabel = QLabel("1. When (Schedule)")
        sched_hdr.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 13px; border: none;")
        sched_lay.addWidget(sched_hdr)

        self.combo_sched_type: QComboBox = QComboBox()
        self.combo_sched_type.addItem("Once (Specific Date & Time)", "once")
        self.combo_sched_type.addItem("Interval (Every X Seconds/Minutes)", "interval")
        self.combo_sched_type.addItem("Calendar (Daily / Weekly / Monthly / Annually)", "calendar")
        self.combo_sched_type.currentIndexChanged.connect(self._sync_visibility)
        sched_lay.addWidget(self.combo_sched_type)

        self.once_box: QWidget = QWidget()
        self.once_box.setStyleSheet("background: transparent;")
        once_lay: QHBoxLayout = QHBoxLayout(self.once_box)
        once_lay.setContentsMargins(0, 0, 0, 0)
        once_lay.addWidget(QLabel("Run At (YYYY-MM-DDTHH:MM:SS):"))
        self.edit_run_at: QLineEdit = QLineEdit()
        self.edit_run_at.setPlaceholderText("2026-12-01T09:00:00")
        once_lay.addWidget(self.edit_run_at, 1)
        sched_lay.addWidget(self.once_box)

        self.interval_box: QWidget = QWidget()
        self.interval_box.setStyleSheet("background: transparent;")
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
        self.calendar_box.setStyleSheet("background: transparent;")
        cal_lay: QVBoxLayout = QVBoxLayout(self.calendar_box)
        cal_lay.setContentsMargins(0, 0, 0, 0)
        cal_row1: QHBoxLayout = QHBoxLayout()
        cal_row1.addWidget(QLabel("Frequency:"))
        self.combo_cal_freq: QComboBox = QComboBox()
        self.combo_cal_freq.addItem("Daily", "daily")
        self.combo_cal_freq.addItem("Weekly", "weekly")
        self.combo_cal_freq.addItem("Monthly", "monthly")
        self.combo_cal_freq.addItem("Annually", "annually")
        self.combo_cal_freq.currentIndexChanged.connect(self._sync_visibility)
        cal_row1.addWidget(self.combo_cal_freq)
        cal_row1.addWidget(QLabel("Time (HH:MM):"))
        self.edit_cal_time: QLineEdit = QLineEdit("09:00")
        self.edit_cal_time.setFixedWidth(86)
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
        layout.addWidget(sched_frame)

        # Section 2: If (Optional Guard Condition & Fire Policy)
        cond_frame: QFrame = QFrame()
        cond_frame.setObjectName("taskSectionFrame")
        cond_frame.setStyleSheet(
            "QFrame#taskSectionFrame { background-color: #151926; border: 1px solid rgba(56,189,248,0.22); border-radius: 8px; padding: 8px; }"
        )
        cond_lay: QVBoxLayout = QVBoxLayout(cond_frame)
        cond_lay.setSpacing(8)
        self.toggle_use_condition: ModernToggleSwitch = ModernToggleSwitch("2. If — Enable Optional Guard Condition")
        self.toggle_use_condition.toggled.connect(self._sync_visibility)
        cond_lay.addWidget(self.toggle_use_condition)

        self.cond_body: QWidget = QWidget()
        self.cond_body.setStyleSheet("background: transparent;")
        cb_lay: QVBoxLayout = QVBoxLayout(self.cond_body)
        cb_lay.setContentsMargins(0, 0, 0, 0)
        cb_lay.setSpacing(6)
        c_row1: QHBoxLayout = QHBoxLayout()
        c_row1.addWidget(QLabel("Getter Tool:"))
        self.edit_cond_tool: QLineEdit = QLineEdit()
        self.edit_cond_tool.setPlaceholderText("e.g., get_current_weather or get_setting")
        c_row1.addWidget(self.edit_cond_tool, 1)
        c_row1.addWidget(QLabel("Extract Path:"))
        self.edit_cond_path: QLineEdit = QLineEdit()
        self.edit_cond_path.setPlaceholderText("optional e.g. current.temperature_c")
        c_row1.addWidget(self.edit_cond_path, 1)
        cb_lay.addLayout(c_row1)

        c_row2: QHBoxLayout = QHBoxLayout()
        c_row2.addWidget(QLabel("Operator:"))
        self.combo_cond_op: QComboBox = QComboBox()
        self.combo_cond_op.addItems(["==", "!=", ">", "<", ">=", "<=", "contains", "regex"])
        c_row2.addWidget(self.combo_cond_op)
        c_row2.addWidget(QLabel("Target Value:"))
        self.edit_cond_target: QLineEdit = QLineEdit()
        self.edit_cond_target.setPlaceholderText("e.g., 85 or done")
        c_row2.addWidget(self.edit_cond_target, 1)
        cb_lay.addLayout(c_row2)

        cb_lay.addWidget(QLabel("Condition Tool Args (JSON object):"))
        self.edit_cond_args: QLineEdit = QLineEdit("{}")
        cb_lay.addWidget(self.edit_cond_args)

        fp_row: QHBoxLayout = QHBoxLayout()
        fp_row.addWidget(QLabel("Fire Policy:"))
        self.combo_fire_policy: QComboBox = QComboBox()
        self.combo_fire_policy.addItem("Always (fire every match)", "always")
        self.combo_fire_policy.addItem("On Change (rising-edge once until reset)", "on_change")
        self.combo_fire_policy.addItem("Cooldown (minimum seconds between fires)", "cooldown")
        self.combo_fire_policy.currentIndexChanged.connect(self._sync_visibility)
        fp_row.addWidget(self.combo_fire_policy, 1)
        self.lbl_cooldown: QLabel = QLabel("Cooldown (s):")
        self.spin_cooldown: QSpinBox = QSpinBox()
        self.spin_cooldown.setRange(5, 86400)
        self.spin_cooldown.setValue(1800)
        fp_row.addWidget(self.lbl_cooldown)
        fp_row.addWidget(self.spin_cooldown)
        cb_lay.addLayout(fp_row)
        cond_lay.addWidget(self.cond_body)
        layout.addWidget(cond_frame)

        # Section 3: Then (Action)
        proc_frame: QFrame = QFrame()
        proc_frame.setObjectName("taskSectionFrame")
        proc_frame.setStyleSheet(
            "QFrame#taskSectionFrame { background-color: #151926; border: 1px solid rgba(56,189,248,0.22); border-radius: 8px; padding: 8px; }"
        )
        proc_lay: QVBoxLayout = QVBoxLayout(proc_frame)
        proc_lay.setSpacing(8)
        proc_hdr: QLabel = QLabel("3. Then (Action)")
        proc_hdr.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 13px; border: none;")
        proc_lay.addWidget(proc_hdr)

        self.combo_proc_mode: QComboBox = QComboBox()
        self.combo_proc_mode.addItem("Direct Tool Call(s) — Zero AI / Zero Token Overhead", "direct")
        self.combo_proc_mode.addItem("AI Agent Prompt (SLM) — Restricted Tool Loop", "slm")
        self.combo_proc_mode.currentIndexChanged.connect(self._sync_visibility)
        proc_lay.addWidget(self.combo_proc_mode)

        self.direct_box: QWidget = QWidget()
        self.direct_box.setStyleSheet("background: transparent;")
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

        self.slm_box: QWidget = QWidget()
        self.slm_box.setStyleSheet("background: transparent;")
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

        for combo in (
            self.combo_sched_type,
            self.combo_interval_unit,
            self.combo_cal_freq,
            self.combo_dow,
            self.combo_cond_op,
            self.combo_fire_policy,
            self.combo_proc_mode,
        ):
            style_combobox_popup(combo)

        if existing_task:
            self._populate(existing_task)
        self._sync_visibility()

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

        cond = task.get("condition")
        if isinstance(cond, dict) and str(cond.get("tool_name", "")).strip():
            self.toggle_use_condition.setChecked(True)
            self.edit_cond_tool.setText(str(cond.get("tool_name", "")))
            self.edit_cond_path.setText(str(cond.get("extract_path", "")))
            self.combo_cond_op.setCurrentText(str(cond.get("operator", "==")))
            self.edit_cond_target.setText(str(cond.get("target_value", "")))
            self.edit_cond_args.setText(json.dumps(cond.get("tool_args", {})))
        else:
            self.toggle_use_condition.setChecked(False)

        fp: Dict[str, Any] = task.get("fire_policy", {}) or {}
        idx_fp: int = self.combo_fire_policy.findData(str(fp.get("mode", "always")).lower())
        self.combo_fire_policy.setCurrentIndex(idx_fp if idx_fp >= 0 else 0)
        self.spin_cooldown.setValue(max(5, int(fp.get("cooldown_sec", 1800) or 1800)))

        proc: Dict[str, Any] = task.get("process", {}) or {}
        idx_pm: int = self.combo_proc_mode.findData(str(proc.get("mode", "direct")).lower())
        self.combo_proc_mode.setCurrentIndex(idx_pm if idx_pm >= 0 else 0)
        self.edit_direct_actions.setPlainText(json.dumps(proc.get("direct_actions", []), indent=4))
        self.edit_slm_prompt.setPlainText(str(proc.get("slm_prompt", "")))
        self.edit_allowed_tools.setText(", ".join(proc.get("allowed_tools", [])))

    def _sync_visibility(self) -> None:
        st: str = str(self.combo_sched_type.currentData() or "once")
        self.once_box.setVisible(st == "once")
        self.interval_box.setVisible(st == "interval")
        self.calendar_box.setVisible(st == "calendar")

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
        self.lbl_cooldown.setVisible(fp_mode == "cooldown")
        self.spin_cooldown.setVisible(fp_mode == "cooldown")

        pm: str = str(self.combo_proc_mode.currentData() or "direct")
        self.direct_box.setVisible(pm == "direct")
        self.slm_box.setVisible(pm == "slm")

    def _on_accept(self) -> None:
        name: str = self.edit_name.text().strip()
        if not name:
            notification_manager.notify("Invalid Task", "Please provide a task name.", level="warning")
            return

        sched_type: str = str(self.combo_sched_type.currentData() or "once")
        unit_mult: int = int(self.combo_interval_unit.currentData() or 1)
        schedule: Dict[str, Any] = {
            "type": sched_type,
            "run_at": self.edit_run_at.text().strip(),
            "interval_sec": max(5, self.spin_interval_val.value() * unit_mult),
            "calendar": {
                "frequency": str(self.combo_cal_freq.currentData() or "daily"),
                "time": self.edit_cal_time.text().strip() or "09:00",
                "day_of_week": int(self.combo_dow.currentData() or 0),
                "day_of_month": self.spin_dom.value(),
                "month": self.spin_month.value(),
            },
        }

        condition: Optional[Dict[str, Any]] = None
        if self.toggle_use_condition.isChecked() and self.edit_cond_tool.text().strip():
            try:
                parsed_cargs = json.loads(self.edit_cond_args.text().strip() or "{}")
                if not isinstance(parsed_cargs, dict):
                    parsed_cargs = {}
            except Exception as exc:
                notification_manager.notify(
                    "Invalid Condition JSON", f"Condition args must be valid JSON: {exc}", level="error"
                )
                return
            condition = {
                "tool_name": self.edit_cond_tool.text().strip(),
                "tool_args": parsed_cargs,
                "extract_path": self.edit_cond_path.text().strip(),
                "operator": self.combo_cond_op.currentText().strip(),
                "target_value": self.edit_cond_target.text().strip(),
            }

        fire_policy: Dict[str, Any] = {
            "mode": str(self.combo_fire_policy.currentData() or "always"),
            "cooldown_sec": self.spin_cooldown.value(),
        }

        proc_mode: str = str(self.combo_proc_mode.currentData() or "direct")
        direct_actions: List[Dict[str, Any]] = []
        if proc_mode == "direct":
            try:
                parsed_acts = json.loads(self.edit_direct_actions.toPlainText().strip() or "[]")
                if not isinstance(parsed_acts, list):
                    raise ValueError("Direct actions must be a JSON list.")
                direct_actions = parsed_acts
            except Exception as exc:
                notification_manager.notify("Invalid Direct Actions JSON", str(exc), level="error")
                return

        allowed_tools: List[str] = [t.strip() for t in self.edit_allowed_tools.text().split(",") if t.strip()]
        process: Dict[str, Any] = {
            "mode": proc_mode,
            "direct_actions": direct_actions,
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

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)


class MemoryEditorDialog(QDialog):
    # Clean dark-themed modal form for adding or editing a two-tier Long-Term Memory entry
    def __init__(
        self,
        existing_memory: Optional[Dict[str, Any]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Edit Memory" if existing_memory else "Add Long-Term Memory")
        self.resize(520, 400)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.result_payload: Optional[Dict[str, Any]] = None

        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: #10131c;
                color: #e2e8f0;
                font-family: 'Segoe UI', system-ui, sans-serif;
            }}
            QWidget {{
                background-color: transparent;
                color: #e2e8f0;
            }}
            QLabel {{
                color: #cbd5e1;
                background-color: transparent;
                font-size: 12px;
            }}
            QLineEdit, QTextEdit {{
                background-color: #0b0d13;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 6px;
                color: #f8fafc;
                padding: 7px 10px;
                font-size: 12px;
            }}
            QLineEdit:focus, QTextEdit:focus {{
                border: 1px solid #38bdf8;
            }}
            QPushButton {{
                background-color: #0284c7;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 7px 14px;
                font-weight: 600;
                font-size: 12px;
            }}
            QPushButton#secondaryBtn {{
                background-color: #1e293b;
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.12);
            }}
            {MODERN_SCROLLBAR_QSS}
            """
        )

        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        sum_hdr_row: QHBoxLayout = QHBoxLayout()
        sum_hdr_row.addWidget(QLabel("Short Summary (Tier-1 Index, max 100 chars):"))
        sum_hdr_row.addStretch()
        self.lbl_sum_count: QLabel = QLabel("0/100")
        self.lbl_sum_count.setStyleSheet("color: #94a3b8; font-size: 11px; font-family: monospace;")
        sum_hdr_row.addWidget(self.lbl_sum_count)
        layout.addLayout(sum_hdr_row)

        self.edit_summary: QLineEdit = QLineEdit()
        self.edit_summary.setMaxLength(100)
        self.edit_summary.setPlaceholderText("e.g., Zigatronz has 2 cats (one black, one white)")
        self.edit_summary.textChanged.connect(lambda txt: self.lbl_sum_count.setText(f"{len(txt)}/100"))
        layout.addWidget(self.edit_summary)

        layout.addWidget(QLabel("Full Details (Tier-2 Body, injected on recall):"))
        self.edit_content: QTextEdit = QTextEdit()
        self.edit_content.setPlaceholderText(
            "Detailed third-person fact sheet loaded only when this memory matches a conversation..."
        )
        layout.addWidget(self.edit_content, 1)

        layout.addWidget(QLabel("Tags (comma-separated):"))
        self.edit_tags: QLineEdit = QLineEdit()
        self.edit_tags.setPlaceholderText("e.g., pets, personal, preferences")
        layout.addWidget(self.edit_tags)

        btn_row: QHBoxLayout = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel: QPushButton = QPushButton("Cancel")
        btn_cancel.setObjectName("secondaryBtn")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_save: QPushButton = QPushButton("Save Memory")
        btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

        if existing_memory:
            self.edit_summary.setText(str(existing_memory.get("summary", "")))
            self.edit_content.setPlainText(str(existing_memory.get("content", "")))
            self.edit_tags.setText(", ".join(existing_memory.get("tags", [])))

    def _on_save(self) -> None:
        summary: str = self.edit_summary.text().strip()
        content: str = self.edit_content.toPlainText().strip()
        tags: List[str] = [t.strip() for t in self.edit_tags.text().split(",") if t.strip()]
        if not summary:
            notification_manager.notify("Invalid Memory", "Short Summary is required.", level="warning")
            return
        self.result_payload = {
            "summary": summary,
            "content": content or summary,
            "tags": tags,
        }
        self.accept()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)
