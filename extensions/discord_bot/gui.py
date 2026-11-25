from __future__ import annotations
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QTimer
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
    QVBoxLayout,
    QWidget,
)
from core.notification import (
    center_widget_on_cursor_screen,
    load_ethorax_icon,
    notification_manager,
)
from core.theme import build_base_qss, color_with_alpha, get_colors, theme_manager


class DiscordBotWizardDialog(QDialog):
    # Basic 3-step Setup Wizard UI for configuring Discord Bot auth, RBAC groups, and live status
    def __init__(
        self,
        bot_service: Any,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.bot_service = bot_service
        self.setWindowIcon(load_ethorax_icon())
        self.setWindowTitle("Ethorax — Discord Bot Setup Wizard")
        self.setMinimumSize(620, 520)
        self.resize(650, 540)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self._status_state: str = "offline"
        self._init_ui()
        self._apply_styles()
        self._load_values()
        self._refresh_status()

        theme_manager.theme_changed.connect(self._apply_styles)

        # Lightweight UI-only status refresh timer active solely while this dialog is open
        self._status_timer: QTimer = QTimer(self)
        self._status_timer.setInterval(2000)
        self._status_timer.timeout.connect(self._refresh_status)
        self._status_timer.start()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        center_widget_on_cursor_screen(self)

    def closeEvent(self, event: Any) -> None:
        self._status_timer.stop()
        try:
            theme_manager.theme_changed.disconnect(self._apply_styles)
        except Exception:
            pass
        super().closeEvent(event)

    def _apply_status_badge_style(self, colors: Optional[Dict[str, str]] = None) -> None:
        if not hasattr(self, "lbl_status_badge"):
            return
        c: Dict[str, str] = colors if colors is not None else get_colors()
        state: str = getattr(self, "_status_state", "offline")
        if state == "online":
            fg: str = c["success"]
        elif state == "connecting":
            fg = c["accent"]
        else:
            fg = c["text_muted"]
        self.lbl_status_badge.setStyleSheet(
            f"font-size: 15px; font-weight: 700; color: {fg}; background: transparent; border: none;"
        )

    def _apply_styles(self, _theme_payload: Optional[Dict[str, Any]] = None) -> None:
        c: Dict[str, str] = get_colors()
        accent_border: str = color_with_alpha(c["accent"], 0.34)
        extra_qss: str = f"""
QWidget#discordTabPage {{
    background: transparent;
}}
QTabWidget::pane {{
    border: 1px solid {c["border"]};
    border-radius: 10px;
    background-color: {c["bg_card"]};
    padding: 8px;
}}
QTabBar::tab {{
    background: {c["bg_canvas"]};
    color: {c["text_secondary"]};
    padding: 8px 14px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 4px;
    font-weight: 600;
}}
QTabBar::tab:hover {{
    background: {c["bg_card"]};
    color: {c["text_primary"]};
}}
QTabBar::tab:selected {{
    background: {c["primary"]};
    color: {c["on_primary"]};
    border-bottom: none;
}}
QLineEdit, QSpinBox, QListWidget {{
    border-radius: 7px;
    padding: 6px 10px;
}}
QListWidget::item {{
    padding: 4px 6px;
    border-radius: 4px;
}}
QListWidget::item:selected {{
    background-color: {c["accent_muted"]};
    color: {c["text_primary"]};
}}
QListWidget::item:hover {{
    background-color: {c["bg_elevated"]};
}}
QPushButton {{
    background-color: {c["bg_elevated"]};
    color: {c["text_primary"]};
    border: 1px solid {c["border"]};
    border-radius: 7px;
    padding: 7px 14px;
    font-weight: 600;
}}
QPushButton:hover {{
    background-color: {c["bg_hover"]};
    color: {c["text_primary"]};
}}
QPushButton#primaryBtn {{
    background-color: {c["primary"]};
    border: 1px solid {c["accent"]};
    color: {c["on_primary"]};
}}
QPushButton#primaryBtn:hover {{
    background-color: {c["primary_hover"]};
}}
QPushButton#primaryBtn:pressed {{
    background-color: {c["primary_active"]};
}}
QPushButton#dangerBtn {{
    background-color: {c["error_bg"]};
    border: 1px solid {c["error_border"]};
    color: {c["error"]};
}}
QPushButton#dangerBtn:hover {{
    background-color: {c["error_fill"]};
    color: {c["on_error"]};
}}
QCheckBox {{
    spacing: 8px;
    color: {c["text_secondary"]};
    background: transparent;
}}
QCheckBox::indicator {{
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid {c["border_strong"]};
    background-color: {c["bg_input"]};
}}
QCheckBox::indicator:checked {{
    background-color: {c["primary"]};
    border: 1px solid {c["accent"]};
}}
QLabel#discordHeaderLabel {{
    font-size: 16px;
    font-weight: 700;
    color: {c["accent"]};
    border: none;
}}
QLabel#discordMutedLabel {{
    color: {c["text_muted"]};
    font-size: 12px;
    border: none;
}}
QLabel#discordFieldTitle {{
    font-weight: 600;
    color: {c["text_primary"]};
    border: none;
}}
QLabel#discordInfoBanner {{
    background-color: {c["accent_muted"]};
    border: 1px solid {accent_border};
    border-radius: 8px;
    padding: 8px 10px;
    color: {c["text_secondary"]};
    font-size: 11px;
}}
QLabel#discordAdminHeader {{
    font-weight: 700;
    color: {c["accent"]};
    border: none;
}}
QLabel#discordMemberHeader {{
    font-weight: 700;
    color: {c["secondary_fg"]};
    border: none;
}}
QFrame#discordStatusCard {{
    background-color: {c["bg_canvas"]};
    border: 1px solid {c["border"]};
    border-radius: 10px;
}}
QLabel#discordStatusDetails {{
    color: {c["text_secondary"]};
    font-family: monospace;
    font-size: 12px;
    border: none;
}}
QLabel#discordStatusError {{
    color: {c["error"]};
    font-size: 11px;
    border: none;
}}
QLabel#discordCmdsInfo {{
    color: {c["text_muted"]};
    font-size: 11px;
    font-family: monospace;
    border: none;
}}
"""
        self.setStyleSheet(build_base_qss(colors=c, extra_qss=extra_qss))
        self._apply_status_badge_style(c)

    def _init_ui(self) -> None:
        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 16)
        root_layout.setSpacing(12)

        header_lbl: QLabel = QLabel("Discord Bot Setup Wizard")
        header_lbl.setObjectName("discordHeaderLabel")
        root_layout.addWidget(header_lbl)

        sub_lbl: QLabel = QLabel(
            "Configure your Discord Bot credentials, Admin/Member access control groups, and live bot controls."
        )
        sub_lbl.setObjectName("discordMutedLabel")
        sub_lbl.setWordWrap(True)
        root_layout.addWidget(sub_lbl)

        self.tabs: QTabWidget = QTabWidget()
        self.tabs.addTab(self._build_step1_auth(), "1. Bot Authentication")
        self.tabs.addTab(self._build_step2_rbac(), "2. Access Control")
        self.tabs.addTab(self._build_step3_status(), "3. Status & Controls")
        root_layout.addWidget(self.tabs, 1)

        # Bottom navigation & save bar
        footer_row: QHBoxLayout = QHBoxLayout()
        footer_row.setSpacing(8)

        self.btn_save_only: QPushButton = QPushButton("Save Config")
        self.btn_save_only.clicked.connect(self._on_save_only)
        footer_row.addWidget(self.btn_save_only)

        footer_row.addStretch()

        self.btn_save_restart: QPushButton = QPushButton("Save & Start / Restart Bot")
        self.btn_save_restart.setObjectName("primaryBtn")
        self.btn_save_restart.clicked.connect(self._on_save_and_restart)
        footer_row.addWidget(self.btn_save_restart)

        btn_close: QPushButton = QPushButton("Close")
        btn_close.clicked.connect(self.close)
        footer_row.addWidget(btn_close)

        root_layout.addLayout(footer_row)

    def _build_step1_auth(self) -> QWidget:
        page: QWidget = QWidget()
        page.setObjectName("discordTabPage")
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        lbl_tok: QLabel = QLabel("Discord Bot Token")
        lbl_tok.setObjectName("discordFieldTitle")
        layout.addWidget(lbl_tok)

        token_row: QHBoxLayout = QHBoxLayout()
        token_row.setSpacing(8)
        self.edit_token: QLineEdit = QLineEdit()
        self.edit_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.edit_token.setPlaceholderText("Paste your Discord Bot Token from Discord Developer Portal...")
        token_row.addWidget(self.edit_token, 1)

        self.btn_toggle_token: QPushButton = QPushButton("Show")
        self.btn_toggle_token.setFixedWidth(74)
        self.btn_toggle_token.clicked.connect(self._toggle_token_visibility)
        token_row.addWidget(self.btn_toggle_token)
        layout.addLayout(token_row)

        prefix_row: QHBoxLayout = QHBoxLayout()
        prefix_row.setSpacing(12)

        lbl_prefix: QLabel = QLabel("Command Prefix:")
        prefix_row.addWidget(lbl_prefix)
        self.edit_prefix: QLineEdit = QLineEdit("!")
        self.edit_prefix.setFixedWidth(70)
        prefix_row.addWidget(self.edit_prefix)

        lbl_hist: QLabel = QLabel("Max History Turns:")
        prefix_row.addWidget(lbl_hist)
        self.spin_history: QSpinBox = QSpinBox()
        self.spin_history.setRange(1, 40)
        self.spin_history.setValue(10)
        prefix_row.addWidget(self.spin_history)
        prefix_row.addStretch()
        layout.addLayout(prefix_row)

        self.chk_allow_dm: QCheckBox = QCheckBox("Allow Direct Messages (DM) to trigger the bot")
        layout.addWidget(self.chk_allow_dm)

        self.chk_mention_only: QCheckBox = QCheckBox("Require @Bot mention in server channels (unless using command prefix)")
        layout.addWidget(self.chk_mention_only)

        self.chk_auto_start: QCheckBox = QCheckBox("Auto-start Discord Bot when Ethorax launches")
        layout.addWidget(self.chk_auto_start)

        lbl_channels: QLabel = QLabel("Allowed Channel IDs (optional — comma-separated; leave blank for all channels):")
        lbl_channels.setObjectName("discordMutedLabel")
        layout.addWidget(lbl_channels)

        self.edit_channels: QLineEdit = QLineEdit()
        self.edit_channels.setPlaceholderText("e.g. 123456789012345678, 987654321098765432")
        layout.addWidget(self.edit_channels)

        layout.addStretch()
        return page

    def _build_step2_rbac(self) -> QWidget:
        page: QWidget = QWidget()
        page.setObjectName("discordTabPage")
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        note_lbl: QLabel = QLabel(
            "Admins have full Chat + Tool Execution access. Members have Chat-only access (zero tools exposed). "
            "All other Discord users (Guests) receive an immediate Access Denied reply without calling Ollama."
        )
        note_lbl.setObjectName("discordInfoBanner")
        note_lbl.setWordWrap(True)
        layout.addWidget(note_lbl)

        cols_row: QHBoxLayout = QHBoxLayout()
        cols_row.setSpacing(12)

        # Admin column
        admin_col: QVBoxLayout = QVBoxLayout()
        admin_col.setSpacing(6)
        lbl_admin: QLabel = QLabel("Admins (Chat + Tools)")
        lbl_admin.setObjectName("discordAdminHeader")
        admin_col.addWidget(lbl_admin)

        admin_add_row: QHBoxLayout = QHBoxLayout()
        self.edit_admin_id: QLineEdit = QLineEdit()
        self.edit_admin_id.setPlaceholderText("Discord User ID...")
        admin_add_row.addWidget(self.edit_admin_id, 1)
        btn_add_admin: QPushButton = QPushButton("Add")
        btn_add_admin.clicked.connect(self._add_admin_id)
        admin_add_row.addWidget(btn_add_admin)
        admin_col.addLayout(admin_add_row)

        self.list_admins: QListWidget = QListWidget()
        admin_col.addWidget(self.list_admins, 1)

        btn_rem_admin: QPushButton = QPushButton("Remove Selected Admin")
        btn_rem_admin.clicked.connect(lambda: self._remove_selected(self.list_admins))
        admin_col.addWidget(btn_rem_admin)
        cols_row.addLayout(admin_col, 1)

        # Member column
        member_col: QVBoxLayout = QVBoxLayout()
        member_col.setSpacing(6)
        lbl_member: QLabel = QLabel("Members (Chat Only)")
        lbl_member.setObjectName("discordMemberHeader")
        member_col.addWidget(lbl_member)

        member_add_row: QHBoxLayout = QHBoxLayout()
        self.edit_member_id: QLineEdit = QLineEdit()
        self.edit_member_id.setPlaceholderText("Discord User ID...")
        member_add_row.addWidget(self.edit_member_id, 1)
        btn_add_member: QPushButton = QPushButton("Add")
        btn_add_member.clicked.connect(self._add_member_id)
        member_add_row.addWidget(btn_add_member)
        member_col.addLayout(member_add_row)

        self.list_members: QListWidget = QListWidget()
        member_col.addWidget(self.list_members, 1)

        btn_rem_member: QPushButton = QPushButton("Remove Selected Member")
        btn_rem_member.clicked.connect(lambda: self._remove_selected(self.list_members))
        member_col.addWidget(btn_rem_member)
        cols_row.addLayout(member_col, 1)

        layout.addLayout(cols_row, 1)
        return page

    def _build_step3_status(self) -> QWidget:
        page: QWidget = QWidget()
        page.setObjectName("discordTabPage")
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(12)

        card: QFrame = QFrame()
        card.setObjectName("discordStatusCard")
        card_layout: QVBoxLayout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)

        self.lbl_status_badge: QLabel = QLabel("Status: Offline")
        card_layout.addWidget(self.lbl_status_badge)

        self.lbl_status_details: QLabel = QLabel("Bot User: Not connected")
        self.lbl_status_details.setObjectName("discordStatusDetails")
        self.lbl_status_details.setWordWrap(True)
        card_layout.addWidget(self.lbl_status_details)

        self.lbl_status_error: QLabel = QLabel("")
        self.lbl_status_error.setObjectName("discordStatusError")
        self.lbl_status_error.setWordWrap(True)
        card_layout.addWidget(self.lbl_status_error)

        layout.addWidget(card)

        ctrl_row: QHBoxLayout = QHBoxLayout()
        ctrl_row.setSpacing(10)

        btn_start: QPushButton = QPushButton("Save & Start / Restart Bot")
        btn_start.setObjectName("primaryBtn")
        btn_start.clicked.connect(self._on_save_and_restart)
        ctrl_row.addWidget(btn_start)

        btn_stop: QPushButton = QPushButton("Stop Bot")
        btn_stop.setObjectName("dangerBtn")
        btn_stop.clicked.connect(self._on_stop_bot)
        ctrl_row.addWidget(btn_stop)

        btn_refresh: QPushButton = QPushButton("Refresh Status")
        btn_refresh.clicked.connect(self._refresh_status)
        ctrl_row.addWidget(btn_refresh)
        ctrl_row.addStretch()

        layout.addLayout(ctrl_row)

        cmds_info: QLabel = QLabel(
            "Discord Fast-Path Commands:\n"
            "  • !whoami — Shows your Discord User ID and resolved Ethorax role\n"
            "  • !clear — Clears your conversation context (Admin & Member)\n"
            "  • !tools — Lists all enabled Ethorax tools (Admin only)\n"
            "  • !run <tool_name> [json_args] — Executes an Ethorax tool directly (Admin only)"
        )
        cmds_info.setObjectName("discordCmdsInfo")
        layout.addWidget(cmds_info)

        layout.addStretch()
        return page

    def _toggle_token_visibility(self) -> None:
        if self.edit_token.echoMode() == QLineEdit.EchoMode.Password:
            self.edit_token.setEchoMode(QLineEdit.EchoMode.Normal)
            self.btn_toggle_token.setText("Hide")
        else:
            self.edit_token.setEchoMode(QLineEdit.EchoMode.Password)
            self.btn_toggle_token.setText("Show")

    def _add_admin_id(self) -> None:
        uid: str = self.edit_admin_id.text().strip()
        if not uid:
            return
        existing: List[str] = self._collect_list(self.list_admins)
        if uid not in existing:
            self.list_admins.addItem(uid)
        self.edit_admin_id.clear()

    def _add_member_id(self) -> None:
        uid: str = self.edit_member_id.text().strip()
        if not uid:
            return
        existing: List[str] = self._collect_list(self.list_members)
        if uid not in existing:
            self.list_members.addItem(uid)
        self.edit_member_id.clear()

    def _remove_selected(self, list_widget: QListWidget) -> None:
        for item in list_widget.selectedItems():
            row: int = list_widget.row(item)
            list_widget.takeItem(row)

    def _collect_list(self, list_widget: QListWidget) -> List[str]:
        items: List[str] = []
        for idx in range(list_widget.count()):
            entry = list_widget.item(idx)
            if entry is not None and entry.text().strip():
                items.append(entry.text().strip())
        return items

    def _load_values(self) -> None:
        from extensions.discord_bot.main import load_bot_config

        cfg: Dict[str, Any] = load_bot_config()
        self.edit_token.setText(str(cfg.get("bot_token", "")))
        self.edit_prefix.setText(str(cfg.get("command_prefix", "!")))
        self.spin_history.setValue(int(cfg.get("max_history_turns", 10)))
        self.chk_allow_dm.setChecked(bool(cfg.get("allow_dm", True)))
        self.chk_mention_only.setChecked(bool(cfg.get("mention_only_in_guilds", True)))
        self.chk_auto_start.setChecked(bool(cfg.get("auto_start_on_active", True)))
        self.edit_channels.setText(", ".join(cfg.get("allowed_channel_ids", [])))

        self.list_admins.clear()
        for uid in cfg.get("admin_user_ids", []):
            self.list_admins.addItem(str(uid))

        self.list_members.clear()
        for uid in cfg.get("member_user_ids", []):
            self.list_members.addItem(str(uid))

    def _save_form_to_disk(self) -> bool:
        from extensions.discord_bot.main import save_bot_config

        raw_channels: str = self.edit_channels.text().strip()
        channel_ids: List[str] = [
            c.strip() for c in raw_channels.split(",") if c.strip()
        ]
        cfg: Dict[str, Any] = {
            "bot_token": self.edit_token.text().strip(),
            "command_prefix": self.edit_prefix.text().strip() or "!",
            "allow_dm": self.chk_allow_dm.isChecked(),
            "mention_only_in_guilds": self.chk_mention_only.isChecked(),
            "allowed_channel_ids": channel_ids,
            "admin_user_ids": self._collect_list(self.list_admins),
            "member_user_ids": self._collect_list(self.list_members),
            "max_history_turns": self.spin_history.value(),
            "auto_start_on_active": self.chk_auto_start.isChecked(),
        }
        return save_bot_config(cfg)

    def _on_save_only(self) -> None:
        if self._save_form_to_disk():
            notification_manager.notify(
                title="Discord Bot Config Saved",
                message="Saved configuration to userdata/extensions/discord_bot/config.json.",
                level="notify",
            )
            self._refresh_status()

    def _on_save_and_restart(self) -> None:
        if not self._save_form_to_disk():
            return
        ok, msg = self.bot_service.restart()
        notification_manager.notify(
            title="Discord Bot" if ok else "Discord Bot Start Failed",
            message=msg,
            level="notify" if ok else "warning",
        )
        self._refresh_status()

    def _on_stop_bot(self) -> None:
        ok, msg = self.bot_service.stop()
        notification_manager.notify(
            title="Discord Bot Stopped" if ok else "Discord Bot Error",
            message=msg,
            level="notify" if ok else "warning",
        )
        self._refresh_status()

    def _refresh_status(self) -> None:
        st: Dict[str, Any] = self.bot_service.get_status()
        state: str = str(st.get("status", "offline")).lower()
        self._status_state = state if state in ("online", "connecting") else "offline"
        if self._status_state == "online":
            self.lbl_status_badge.setText("● Status: Online")
        elif self._status_state == "connecting":
            self.lbl_status_badge.setText("● Status: Connecting...")
        else:
            self.lbl_status_badge.setText("● Status: Offline")
        self._apply_status_badge_style()

        lat_str: str = f"{st['latency_ms']} ms" if st.get("latency_ms") is not None else "N/A"
        self.lbl_status_details.setText(
            f"Bot User: {st.get('bot_username', 'Not connected')}\n"
            f"Gateway Latency: {lat_str}   ·   Guilds: {st.get('guild_count', 0)}\n"
            f"Configured Admins: {st.get('admin_count', 0)}   ·   Configured Members: {st.get('member_count', 0)}"
        )
        err_msg: str = str(st.get("last_error", "")).strip()
        self.lbl_status_error.setText(err_msg)
        self.lbl_status_error.setVisible(bool(err_msg))
