from __future__ import annotations
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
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
from core.ui.widgets import render_qr_pixmap


class WhatsAppAssistWizardDialog(QDialog):
    # Dark-themed Setup Wizard UI for pairing Personal WhatsApp Assistant via scannable QR code
    def __init__(
        self,
        assist_service: Any,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.assist_service = assist_service
        self._last_rendered_qr: str = ""
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Ethorax — WhatsApp Assistant (Neonize QR Setup)")
        self.setMinimumSize(640, 560)
        self.resize(680, 590)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self._apply_styles()
        self._init_ui()
        self._load_values()
        self._refresh_status()

        self._status_timer: QTimer = QTimer(self)
        self._status_timer.setInterval(1500)
        self._status_timer.timeout.connect(self._refresh_status)
        self._status_timer.start()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def closeEvent(self, event: Any) -> None:
        self._status_timer.stop()
        super().closeEvent(event)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background-color: #0f131d;
                color: #e2e8f0;
                font-family: 'Segoe UI', system-ui, sans-serif;
                font-size: 13px;
            }
            QWidget {
                background-color: transparent;
                color: #e2e8f0;
            }
            QLabel {
                background-color: transparent;
                color: #e2e8f0;
            }
            QSpinBox, QTextEdit {
                background-color: #0b0d14;
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 7px;
                padding: 6px 10px;
            }
            QSpinBox:focus, QTextEdit:focus {
                border-color: #38bdf8;
            }
            QPushButton {
                background-color: #1e293b;
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 7px;
                padding: 7px 14px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #334155;
            }
            QPushButton#primaryBtn {
                background-color: #0284c7;
                border-color: #38bdf8;
                color: #ffffff;
            }
            QPushButton#primaryBtn:hover {
                background-color: #0369a1;
            }
            QPushButton#dangerBtn {
                background-color: rgba(239, 68, 68, 0.18);
                border-color: rgba(239, 68, 68, 0.45);
                color: #fca5a5;
            }
            QPushButton#dangerBtn:hover {
                background-color: rgba(239, 68, 68, 0.32);
                color: #ffffff;
            }
            QCheckBox {
                spacing: 8px;
                color: #e2e8f0;
                background: transparent;
            }
            """
            + MODERN_SCROLLBAR_QSS
        )

    def _init_ui(self) -> None:
        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(12)

        header_lbl: QLabel = QLabel("Personal WhatsApp Assistant (Neonize QR Login)")
        header_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #f8fafc; background: transparent;")
        root_layout.addWidget(header_lbl)

        sub_lbl: QLabel = QLabel(
            "Link your personal WhatsApp via QR code so you can ask Ethorax to read chats, "
            "summarize conversations, search messages, and send replies on command (no auto-replies)."
        )
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; background: transparent;")
        root_layout.addWidget(sub_lbl)

        # QR pairing + live telemetry row
        qr_row: QHBoxLayout = QHBoxLayout()
        qr_row.setSpacing(14)

        qr_frame: QFrame = QFrame()
        qr_frame.setFixedSize(236, 236)
        qr_frame.setStyleSheet(
            "QFrame { background-color: #0b0d14; border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 10px; }"
        )
        qr_frame_lay: QVBoxLayout = QVBoxLayout(qr_frame)
        qr_frame_lay.setContentsMargins(8, 8, 8, 8)
        qr_frame_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_qr_image: QLabel = QLabel("Start Assistant to\ngenerate QR")
        self.lbl_qr_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_qr_image.setWordWrap(True)
        self.lbl_qr_image.setFixedSize(220, 220)
        self.lbl_qr_image.setStyleSheet(
            "color: #94a3b8; font-size: 12px; font-weight: 600; background: transparent; border: none;"
        )
        qr_frame_lay.addWidget(self.lbl_qr_image)
        qr_row.addWidget(qr_frame, 0, Qt.AlignmentFlag.AlignTop)

        right_col: QVBoxLayout = QVBoxLayout()
        right_col.setSpacing(8)

        self.lbl_qr_status: QLabel = QLabel("QR Login Status: Idle")
        self.lbl_qr_status.setWordWrap(True)
        self.lbl_qr_status.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 13px; background: transparent;")
        right_col.addWidget(self.lbl_qr_status)

        status_card: QFrame = QFrame()
        status_card.setStyleSheet(
            "QFrame { background-color: #0b0d14; border: 1px solid rgba(255, 255, 255, 0.10); "
            "border-radius: 8px; padding: 8px; }"
        )
        status_card_lay: QVBoxLayout = QVBoxLayout(status_card)
        status_card_lay.setContentsMargins(6, 6, 6, 6)
        self.lbl_status_summary: QLabel = QLabel("State: Offline")
        self.lbl_status_summary.setWordWrap(True)
        self.lbl_status_summary.setStyleSheet("color: #e2e8f0; font-size: 12px; background: transparent; border: none;")
        status_card_lay.addWidget(self.lbl_status_summary)
        right_col.addWidget(status_card)

        ctrl_row: QHBoxLayout = QHBoxLayout()
        ctrl_row.setSpacing(8)

        btn_start: QPushButton = QPushButton("Start / Show QR")
        btn_start.setObjectName("primaryBtn")
        btn_start.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_start.clicked.connect(self._on_start)
        ctrl_row.addWidget(btn_start)

        btn_stop: QPushButton = QPushButton("Stop")
        btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_stop.clicked.connect(self._on_stop)
        ctrl_row.addWidget(btn_stop)

        btn_reset: QPushButton = QPushButton("Reset QR")
        btn_reset.setObjectName("dangerBtn")
        btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset.clicked.connect(self._on_reset_qr)
        ctrl_row.addWidget(btn_reset)
        right_col.addLayout(ctrl_row)

        self.txt_qr_preview: QTextEdit = QTextEdit()
        self.txt_qr_preview.setReadOnly(True)
        self.txt_qr_preview.setFixedHeight(60)
        self.txt_qr_preview.setPlaceholderText("Raw QR payload appears here while awaiting scan...")
        self.txt_qr_preview.setStyleSheet(
            "font-family: monospace; font-size: 10px; background-color: #0b0d14; color: #cbd5e1;"
        )
        right_col.addWidget(self.txt_qr_preview)
        right_col.addStretch()

        qr_row.addLayout(right_col, 1)
        root_layout.addLayout(qr_row)

        # Settings row
        opts_card: QFrame = QFrame()
        opts_card.setStyleSheet(
            "QFrame { background-color: #131926; border: 1px solid rgba(255, 255, 255, 0.08); "
            "border-radius: 10px; padding: 10px; }"
        )
        opts_lay: QVBoxLayout = QVBoxLayout(opts_card)
        opts_lay.setSpacing(8)

        spin_row: QHBoxLayout = QHBoxLayout()
        spin_row.setSpacing(10)
        lbl_max_msgs: QLabel = QLabel("Max Cached Messages per Chat:")
        lbl_max_msgs.setStyleSheet("color: #e2e8f0; background: transparent; border: none;")
        spin_row.addWidget(lbl_max_msgs)

        self.spin_max_msgs: QSpinBox = QSpinBox()
        self.spin_max_msgs.setRange(20, 500)
        self.spin_max_msgs.setValue(150)
        spin_row.addWidget(self.spin_max_msgs)
        spin_row.addStretch()
        opts_lay.addLayout(spin_row)

        self.chk_auto_start: QCheckBox = QCheckBox(
            "Auto-start WhatsApp Assistant on Ethorax startup when paired"
        )
        opts_lay.addWidget(self.chk_auto_start)
        root_layout.addWidget(opts_card)

        footer_row: QHBoxLayout = QHBoxLayout()
        footer_row.setSpacing(8)

        btn_save: QPushButton = QPushButton("Save Settings")
        btn_save.setObjectName("primaryBtn")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.clicked.connect(self._on_save)
        footer_row.addWidget(btn_save)

        footer_row.addStretch()

        btn_close: QPushButton = QPushButton("Close")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.close)
        footer_row.addWidget(btn_close)
        root_layout.addLayout(footer_row)

    def _load_values(self) -> None:
        from extensions.whatsapp_assist.main import load_assist_config

        cfg: Dict[str, Any] = load_assist_config()
        self.spin_max_msgs.setValue(int(cfg.get("max_messages_per_chat", 150)))
        self.chk_auto_start.setChecked(bool(cfg.get("auto_start_on_active", True)))

    def _on_save(self) -> None:
        from extensions.whatsapp_assist.main import save_assist_config

        ok: bool = save_assist_config(
            {
                "max_messages_per_chat": self.spin_max_msgs.value(),
                "auto_start_on_active": self.chk_auto_start.isChecked(),
            }
        )
        notification_manager.notify(
            "WhatsApp Assistant",
            "Configuration saved." if ok else "Failed to save configuration.",
            level="notify" if ok else "error",
        )

    def _on_start(self) -> None:
        ok, msg = self.assist_service.start()
        notification_manager.notify("WhatsApp Assistant", msg, level="notify" if ok else "error")
        self._refresh_status()

    def _on_stop(self) -> None:
        ok, msg = self.assist_service.stop()
        notification_manager.notify("WhatsApp Assistant", msg, level="notify" if ok else "warning")
        self._refresh_status()

    def _on_reset_qr(self) -> None:
        self._last_rendered_qr = ""
        ok, msg = self.assist_service.reset_session_for_qr()
        notification_manager.notify("WhatsApp Assistant QR Reset", msg, level="notify" if ok else "error")
        self._refresh_status()

    def _refresh_status(self) -> None:
        st: Dict[str, Any] = self.assist_service.get_status()
        connected: bool = bool(st.get("connected", False))
        running: bool = bool(st.get("running", False))
        paired_jid: str = str(st.get("paired_jid", "") or "Unpaired")
        err: str = str(st.get("last_error", "") or "")

        state_txt: str = "Connected" if connected else ("Connecting / Awaiting QR Scan" if running else "Offline")
        lines: List[str] = [
            f"State: {state_txt}",
            f"Paired Account: {paired_jid}",
            f"Cached Chats: {st.get('cached_chats', 0)}   |   Messages: {st.get('cached_messages', 0)}",
        ]
        if err:
            lines.append(f"Last Error: {err}")
        self.lbl_status_summary.setText("\n".join(lines))

        qr_str: str = str(st.get("latest_qr", "") or "")
        if connected:
            self._last_rendered_qr = ""
            self.lbl_qr_status.setText(f"Connected as {paired_jid}")
            self.lbl_qr_status.setStyleSheet(
                "color: #34d399; font-weight: 700; font-size: 13px; background: transparent;"
            )
            self.lbl_qr_image.setPixmap(QPixmap())
            self.lbl_qr_image.setText(f"Paired & Ready\n\n{paired_jid}")
            self.lbl_qr_image.setStyleSheet(
                "color: #34d399; font-size: 12px; font-weight: 700; background: transparent; border: none;"
            )
            self.txt_qr_preview.setPlainText("Personal WhatsApp account is paired and connected.")
        elif qr_str:
            self.lbl_qr_status.setText("QR Code Ready — Scan in WhatsApp -> Linked Devices")
            self.lbl_qr_status.setStyleSheet(
                "color: #38bdf8; font-weight: 700; font-size: 13px; background: transparent;"
            )
            self.txt_qr_preview.setPlainText(qr_str)
            if qr_str != self._last_rendered_qr:
                self._last_rendered_qr = qr_str
                pix: Optional[QPixmap] = render_qr_pixmap(qr_str, size=220)
                if pix is not None and not pix.isNull():
                    self.lbl_qr_image.setText("")
                    self.lbl_qr_image.setStyleSheet("background-color: #ffffff; border-radius: 6px; padding: 0px;")
                    self.lbl_qr_image.setPixmap(pix)
                else:
                    self.lbl_qr_image.setPixmap(QPixmap())
                    self.lbl_qr_image.setText(
                        "Install 'qrcode' to render\nscannable QR image:\npip install qrcode"
                    )
                    self.lbl_qr_image.setStyleSheet(
                        "color: #fbbf24; font-size: 11px; font-weight: 600; background: transparent; border: none;"
                    )
        else:
            self._last_rendered_qr = ""
            self.lbl_qr_image.setPixmap(QPixmap())
            if running:
                self.lbl_qr_status.setText("Waiting for Neonize QR event...")
                self.lbl_qr_image.setText("Connecting to WhatsApp...\nWaiting for QR code")
            else:
                self.lbl_qr_status.setText("Offline — Click 'Start / Show QR' to pair")
                self.lbl_qr_image.setText("Start Assistant to\ngenerate QR")
            self.lbl_qr_status.setStyleSheet(
                "color: #94a3b8; font-weight: 700; font-size: 13px; background: transparent;"
            )
            self.lbl_qr_image.setStyleSheet(
                "color: #94a3b8; font-size: 12px; font-weight: 600; background: transparent; border: none;"
            )
