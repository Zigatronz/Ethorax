from __future__ import annotations
from typing import Any, Dict, Optional
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from core.notification import (
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    notification_manager,
)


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
            QWidget#meshTabPage {
                background: transparent;
            }
            QLabel {
                color: #cbd5e1;
                background: transparent;
                border: none;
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
        recv_tab.setObjectName("meshTabPage")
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
        conn_tab.setObjectName("meshTabPage")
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