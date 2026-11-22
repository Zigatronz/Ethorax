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
    QLineEdit,
    QListWidget,
    QPushButton,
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
from core.ui.widgets import render_qr_pixmap


class WhatsAppBotWizardDialog(QDialog):
    # 3-tab dark-themed Setup Wizard UI for QR-code pairing, RBAC management, and live Neonize controls
    def __init__(
        self,
        bot_service: Any,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.bot_service = bot_service
        self._last_rendered_qr: str = ""
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Ethorax — WhatsApp Bot (Neonize) Setup Wizard")
        self.setMinimumSize(660, 620)
        self.resize(700, 650)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self._apply_styles()
        self._init_ui()
        self._load_values()
        self._refresh_status()

        # Lightweight UI-only status timer active strictly while this dialog is open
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
            QTabWidget::pane {
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 10px;
                background-color: #131926;
                padding: 8px;
            }
            QTabWidget QWidget {
                background-color: transparent;
                color: #e2e8f0;
            }
            QTabBar::tab {
                background: rgba(30, 41, 59, 0.65);
                color: #94a3b8;
                padding: 8px 14px;
                border-top-left-radius: 8px;
                border-top-right-radius: 8px;
                margin-right: 4px;
                font-weight: 600;
            }
            QTabBar::tab:selected {
                background: #0284c7;
                color: #ffffff;
            }
            QLineEdit, QSpinBox, QListWidget, QTextEdit {
                background-color: #0b0d14;
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 7px;
                padding: 6px 10px;
            }
            QLineEdit:focus, QSpinBox:focus, QListWidget:focus, QTextEdit:focus {
                border-color: #38bdf8;
            }
            QListWidget::item {
                color: #f8fafc;
                padding: 4px 6px;
            }
            QListWidget::item:selected {
                background-color: #0284c7;
                color: #ffffff;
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
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        header_lbl: QLabel = QLabel("WhatsApp Bot Setup Wizard (Neonize QR Login)")
        header_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #f8fafc; background: transparent;")
        root_layout.addWidget(header_lbl)

        sub_lbl: QLabel = QLabel(
            "Link your WhatsApp Bot via scannable QR code (WhatsApp -> Linked Devices -> Link a Device), "
            "manage Admin/Member RBAC access, and control the live Neonize client."
        )
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; background: transparent;")
        root_layout.addWidget(sub_lbl)

        self.tabs: QTabWidget = QTabWidget()
        self.tabs.addTab(self._build_step1_qr_login(), "1. QR Login & Behavior")
        self.tabs.addTab(self._build_step2_rbac(), "2. Access Control (RBAC)")
        self.tabs.addTab(self._build_step3_status(), "3. Status & Controls")
        root_layout.addWidget(self.tabs, 1)

        footer_row: QHBoxLayout = QHBoxLayout()
        footer_row.setSpacing(8)
        btn_save_only: QPushButton = QPushButton("Save Config")
        btn_save_only.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save_only.clicked.connect(self._on_save_only)
        footer_row.addWidget(btn_save_only)
        footer_row.addStretch()

        btn_save_restart: QPushButton = QPushButton("Save & Start / Restart Bot")
        btn_save_restart.setObjectName("primaryBtn")
        btn_save_restart.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save_restart.clicked.connect(self._on_save_and_restart)
        footer_row.addWidget(btn_save_restart)

        btn_close: QPushButton = QPushButton("Close")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.close)
        footer_row.addWidget(btn_close)
        root_layout.addLayout(footer_row)

    def _build_step1_qr_login(self) -> QWidget:
        page: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        qr_row: QHBoxLayout = QHBoxLayout()
        qr_row.setSpacing(14)

        # Crisp QR image canvas container
        qr_frame: QFrame = QFrame()
        qr_frame.setFixedSize(236, 236)
        qr_frame.setStyleSheet(
            "QFrame { background-color: #0b0d14; border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 10px; }"
        )
        qr_frame_lay: QVBoxLayout = QVBoxLayout(qr_frame)
        qr_frame_lay.setContentsMargins(8, 8, 8, 8)
        qr_frame_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_qr_image: QLabel = QLabel("Start Bot to\ngenerate QR")
        self.lbl_qr_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_qr_image.setWordWrap(True)
        self.lbl_qr_image.setFixedSize(220, 220)
        self.lbl_qr_image.setStyleSheet(
            "color: #94a3b8; font-size: 12px; font-weight: 600; background: transparent; border: none;"
        )
        qr_frame_lay.addWidget(self.lbl_qr_image)
        qr_row.addWidget(qr_frame, 0, Qt.AlignmentFlag.AlignTop)

        # Right side of QR section: status, instructions, actions, raw payload fallback
        info_col: QVBoxLayout = QVBoxLayout()
        info_col.setSpacing(8)

        self.lbl_qr_status: QLabel = QLabel("QR Login Status: Idle")
        self.lbl_qr_status.setWordWrap(True)
        self.lbl_qr_status.setStyleSheet("color: #38bdf8; font-weight: 700; font-size: 13px; background: transparent;")
        info_col.addWidget(self.lbl_qr_status)

        steps_lbl: QLabel = QLabel(
            "1. Click 'Start Bot / Generate QR' below.\n"
            "2. Open WhatsApp on your phone.\n"
            "3. Go to Settings -> Linked Devices -> Link a Device.\n"
            "4. Point your camera at the QR code on the left."
        )
        steps_lbl.setWordWrap(True)
        steps_lbl.setStyleSheet("color: #cbd5e1; font-size: 12px; background: transparent;")
        info_col.addWidget(steps_lbl)

        qr_btn_row: QHBoxLayout = QHBoxLayout()
        qr_btn_row.setSpacing(8)

        btn_gen_qr: QPushButton = QPushButton("Start Bot / Generate QR")
        btn_gen_qr.setObjectName("primaryBtn")
        btn_gen_qr.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_gen_qr.clicked.connect(self._on_start_bot)
        qr_btn_row.addWidget(btn_gen_qr)

        btn_reset_qr: QPushButton = QPushButton("Reset Session & New QR")
        btn_reset_qr.setObjectName("dangerBtn")
        btn_reset_qr.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset_qr.clicked.connect(self._on_reset_qr_session)
        qr_btn_row.addWidget(btn_reset_qr)
        info_col.addLayout(qr_btn_row)

        raw_lbl: QLabel = QLabel("Raw QR Payload (selectable):")
        raw_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
        info_col.addWidget(raw_lbl)

        self.txt_qr_preview: QTextEdit = QTextEdit()
        self.txt_qr_preview.setReadOnly(True)
        self.txt_qr_preview.setFixedHeight(64)
        self.txt_qr_preview.setPlaceholderText("QR string will appear here while awaiting scan...")
        self.txt_qr_preview.setStyleSheet(
            "font-family: monospace; font-size: 10px; background-color: #0b0d14; color: #cbd5e1;"
        )
        info_col.addWidget(self.txt_qr_preview)
        info_col.addStretch()

        qr_row.addLayout(info_col, 1)
        layout.addLayout(qr_row)

        opts_row: QHBoxLayout = QHBoxLayout()
        opts_row.setSpacing(10)
        lbl_prefix: QLabel = QLabel("Command Prefix:")
        lbl_prefix.setStyleSheet("color: #e2e8f0; background: transparent;")
        opts_row.addWidget(lbl_prefix)

        self.edit_prefix: QLineEdit = QLineEdit("!")
        self.edit_prefix.setFixedWidth(70)
        opts_row.addWidget(self.edit_prefix)

        lbl_hist: QLabel = QLabel("Max History Turns:")
        lbl_hist.setStyleSheet("color: #e2e8f0; background: transparent;")
        opts_row.addWidget(lbl_hist)

        self.spin_history: QSpinBox = QSpinBox()
        self.spin_history.setRange(1, 40)
        self.spin_history.setValue(10)
        opts_row.addWidget(self.spin_history)
        opts_row.addStretch()
        layout.addLayout(opts_row)

        self.chk_allow_dm: QCheckBox = QCheckBox("Allow Direct Messages (1-on-1 chats)")
        self.chk_allow_groups: QCheckBox = QCheckBox("Allow WhatsApp Group Chats (filtered by Allowed Groups)")
        self.chk_auto_start: QCheckBox = QCheckBox("Auto-start WhatsApp Bot on Ethorax startup when paired")
        layout.addWidget(self.chk_allow_dm)
        layout.addWidget(self.chk_allow_groups)
        layout.addWidget(self.chk_auto_start)
        layout.addStretch()
        return page

    def _build_step2_rbac(self) -> QWidget:
        page: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        hint: QLabel = QLabel(
            "Add phone numbers (with country code, e.g. 60123456789) or full JIDs. "
            "Admins can run Ethorax tools; Members can chat & inspect media; everyone else is denied."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
        layout.addWidget(hint)

        cols: QHBoxLayout = QHBoxLayout()
        cols.setSpacing(10)

        admin_col: QVBoxLayout = QVBoxLayout()
        lbl_admin: QLabel = QLabel("Admins (Full LLM + Tools):")
        lbl_admin.setStyleSheet("color: #e2e8f0; font-weight: 600; background: transparent;")
        admin_col.addWidget(lbl_admin)
        self.list_admins: QListWidget = QListWidget()
        admin_col.addWidget(self.list_admins, 1)
        a_row: QHBoxLayout = QHBoxLayout()
        self.edit_admin_add: QLineEdit = QLineEdit()
        self.edit_admin_add.setPlaceholderText("Phone or JID...")
        a_row.addWidget(self.edit_admin_add, 1)
        btn_a_add: QPushButton = QPushButton("+")
        btn_a_add.clicked.connect(lambda: self._add_list_entry(self.edit_admin_add, self.list_admins))
        btn_a_del: QPushButton = QPushButton("-")
        btn_a_del.clicked.connect(lambda: self._remove_selected_entry(self.list_admins))
        a_row.addWidget(btn_a_add)
        a_row.addWidget(btn_a_del)
        admin_col.addLayout(a_row)
        cols.addLayout(admin_col, 1)

        member_col: QVBoxLayout = QVBoxLayout()
        lbl_member: QLabel = QLabel("Members (Chat + Media only):")
        lbl_member.setStyleSheet("color: #e2e8f0; font-weight: 600; background: transparent;")
        member_col.addWidget(lbl_member)
        self.list_members: QListWidget = QListWidget()
        member_col.addWidget(self.list_members, 1)
        m_row: QHBoxLayout = QHBoxLayout()
        self.edit_member_add: QLineEdit = QLineEdit()
        self.edit_member_add.setPlaceholderText("Phone or JID...")
        m_row.addWidget(self.edit_member_add, 1)
        btn_m_add: QPushButton = QPushButton("+")
        btn_m_add.clicked.connect(lambda: self._add_list_entry(self.edit_member_add, self.list_members))
        btn_m_del: QPushButton = QPushButton("-")
        btn_m_del.clicked.connect(lambda: self._remove_selected_entry(self.list_members))
        m_row.addWidget(btn_m_add)
        m_row.addWidget(btn_m_del)
        member_col.addLayout(m_row)
        cols.addLayout(member_col, 1)

        layout.addLayout(cols, 1)

        lbl_groups: QLabel = QLabel(
            "Allowed Group JIDs (optional, leave empty to allow any group when groups enabled):"
        )
        lbl_groups.setStyleSheet("color: #e2e8f0; background: transparent;")
        layout.addWidget(lbl_groups)
        g_row: QHBoxLayout = QHBoxLayout()
        self.edit_group_jids: QLineEdit = QLineEdit()
        self.edit_group_jids.setPlaceholderText("Comma-separated group JIDs e.g. 1203630...@g.us")
        g_row.addWidget(self.edit_group_jids, 1)
        layout.addLayout(g_row)
        return page

    def _build_step3_status(self) -> QWidget:
        page: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(12)

        card: QFrame = QFrame()
        card.setStyleSheet(
            "QFrame { background-color: #0b0d14; border: 1px solid rgba(56, 189, 248, 0.25); "
            "border-radius: 10px; padding: 12px; }"
        )
        card_lay: QVBoxLayout = QVBoxLayout(card)
        self.lbl_status_summary: QLabel = QLabel("Status: Offline")
        self.lbl_status_summary.setWordWrap(True)
        self.lbl_status_summary.setStyleSheet("color: #f8fafc; font-size: 13px; border: none; background: transparent;")
        card_lay.addWidget(self.lbl_status_summary)
        layout.addWidget(card)

        ctrl_row: QHBoxLayout = QHBoxLayout()
        btn_start: QPushButton = QPushButton("Start Bot")
        btn_start.setObjectName("primaryBtn")
        btn_start.clicked.connect(self._on_start_bot)
        ctrl_row.addWidget(btn_start)

        btn_restart: QPushButton = QPushButton("Restart Bot")
        btn_restart.clicked.connect(self._on_restart_bot)
        ctrl_row.addWidget(btn_restart)

        btn_stop: QPushButton = QPushButton("Stop Bot")
        btn_stop.setObjectName("dangerBtn")
        btn_stop.clicked.connect(self._on_stop_bot)
        ctrl_row.addWidget(btn_stop)
        ctrl_row.addStretch()
        layout.addLayout(ctrl_row)
        layout.addStretch()
        return page

    def _add_list_entry(self, edit: QLineEdit, target_list: QListWidget) -> None:
        val: str = edit.text().strip()
        if not val:
            return
        existing: List[str] = [target_list.item(i).text() for i in range(target_list.count())]
        if val not in existing:
            target_list.addItem(val)
        edit.clear()

    def _remove_selected_entry(self, target_list: QListWidget) -> None:
        row: int = target_list.currentRow()
        if row >= 0:
            target_list.takeItem(row)

    def _load_values(self) -> None:
        from extensions.whatsapp_bot.main import load_bot_config

        cfg: Dict[str, Any] = load_bot_config()
        self.edit_prefix.setText(str(cfg.get("command_prefix", "!")))
        self.spin_history.setValue(int(cfg.get("max_history_turns", 10)))
        self.chk_allow_dm.setChecked(bool(cfg.get("allow_dm", True)))
        self.chk_allow_groups.setChecked(bool(cfg.get("allow_groups", False)))
        self.chk_auto_start.setChecked(bool(cfg.get("auto_start_on_active", True)))

        self.list_admins.clear()
        for item in cfg.get("admin_jids", []):
            self.list_admins.addItem(str(item))
        self.list_members.clear()
        for item in cfg.get("member_jids", []):
            self.list_members.addItem(str(item))
        self.edit_group_jids.setText(", ".join(cfg.get("allowed_group_jids", [])))

    def _collect_config(self) -> Dict[str, Any]:
        admins: List[str] = [self.list_admins.item(i).text().strip() for i in range(self.list_admins.count())]
        members: List[str] = [self.list_members.item(i).text().strip() for i in range(self.list_members.count())]
        groups: List[str] = [g.strip() for g in self.edit_group_jids.text().split(",") if g.strip()]
        return {
            "command_prefix": self.edit_prefix.text().strip() or "!",
            "max_history_turns": self.spin_history.value(),
            "allow_dm": self.chk_allow_dm.isChecked(),
            "allow_groups": self.chk_allow_groups.isChecked(),
            "auto_start_on_active": self.chk_auto_start.isChecked(),
            "admin_jids": admins,
            "member_jids": members,
            "allowed_group_jids": groups,
        }

    def _on_save_only(self) -> None:
        from extensions.whatsapp_bot.main import save_bot_config

        if save_bot_config(self._collect_config()):
            notification_manager.notify("WhatsApp Bot Saved", "WhatsApp Bot configuration saved.", level="notify")

    def _on_save_and_restart(self) -> None:
        from extensions.whatsapp_bot.main import save_bot_config

        save_bot_config(self._collect_config())
        ok, msg = self.bot_service.restart()
        notification_manager.notify(
            "WhatsApp Bot",
            msg,
            level="notify" if ok else "error",
        )
        self._refresh_status()

    def _on_reset_qr_session(self) -> None:
        self._last_rendered_qr = ""
        ok, msg = self.bot_service.reset_session_for_qr()
        notification_manager.notify(
            "WhatsApp QR Session Reset",
            msg,
            level="notify" if ok else "error",
        )
        self._refresh_status()

    def _on_start_bot(self) -> None:
        ok, msg = self.bot_service.start()
        notification_manager.notify("WhatsApp Bot", msg, level="notify" if ok else "error")
        self._refresh_status()

    def _on_restart_bot(self) -> None:
        ok, msg = self.bot_service.restart()
        notification_manager.notify("WhatsApp Bot", msg, level="notify" if ok else "error")
        self._refresh_status()

    def _on_stop_bot(self) -> None:
        ok, msg = self.bot_service.stop()
        notification_manager.notify("WhatsApp Bot", msg, level="notify" if ok else "warning")
        self._refresh_status()

    def _refresh_status(self) -> None:
        st: Dict[str, Any] = self.bot_service.get_status()
        connected: bool = bool(st.get("connected", False))
        running: bool = bool(st.get("running", False))
        paired_jid: str = str(st.get("paired_jid", "") or "Unpaired")
        err: str = str(st.get("last_error", "") or "")

        state_txt: str = "Connected" if connected else ("Connecting / Awaiting QR Scan" if running else "Offline")
        summary_lines: List[str] = [
            f"State: {state_txt}",
            f"Paired Account: {paired_jid}",
            f"Session DB Present: {'Yes' if st.get('session_db_exists') else 'No'}",
            f"Admins: {st.get('admin_count', 0)}   |   Members: {st.get('member_count', 0)}",
        ]
        if err:
            summary_lines.append(f"Last Error: {err}")
        self.lbl_status_summary.setText("\n".join(summary_lines))

        qr_str: str = str(st.get("latest_qr", "") or "")
        if connected:
            self._last_rendered_qr = ""
            self.lbl_qr_status.setText(f"Connected as {paired_jid}")
            self.lbl_qr_status.setStyleSheet(
                "color: #34d399; font-weight: 700; font-size: 13px; background: transparent;"
            )
            self.lbl_qr_image.setPixmap(QPixmap())
            self.lbl_qr_image.setText(f"Paired & Connected\n\n{paired_jid}")
            self.lbl_qr_image.setStyleSheet(
                "color: #34d399; font-size: 12px; font-weight: 700; background: transparent; border: none;"
            )
            self.txt_qr_preview.setPlainText("Device is paired and connected to WhatsApp.")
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
                self.lbl_qr_status.setText("Offline — Click 'Start Bot / Generate QR' to pair")
                self.lbl_qr_image.setText("Start Bot to\ngenerate QR")
            self.lbl_qr_status.setStyleSheet(
                "color: #94a3b8; font-weight: 700; font-size: 13px; background: transparent;"
            )
            self.lbl_qr_image.setStyleSheet(
                "color: #94a3b8; font-size: 12px; font-weight: 600; background: transparent; border: none;"
            )
