from __future__ import annotations
from typing import Any, Dict
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from core.notification import (
    load_svg_pixmap,
    notification_manager,
)
from core.ui.settings.config_store import (
    BRAND_WORDMARK_PATH,
    get_app_metadata,
    get_os_username,
)
from core.ui.widgets import ModernToggleSwitch


def _create_section_card(title: str) -> tuple[QFrame, QVBoxLayout]:
    card: QFrame = QFrame()
    card.setObjectName("settingsSectionCard")
    card_lay: QVBoxLayout = QVBoxLayout(card)
    card_lay.setContentsMargins(14, 12, 14, 12)
    card_lay.setSpacing(10)

    hdr: QLabel = QLabel(title)
    hdr.setObjectName("sectionAccentTitle")
    card_lay.addWidget(hdr)
    return card, card_lay


def build_general_tab(dlg: Any) -> QWidget:
    # Builds cleanly grouped General settings tab (Profile, Shortcuts, Notifications, Startup & Diagnostics)
    scroll: QScrollArea = QScrollArea()
    scroll.setObjectName("settingsTransparentScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.viewport().setObjectName("settingsTransparentViewport")

    widget: QWidget = QWidget()
    widget.setObjectName("settingsTransparentBody")
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(10, 8, 20, 12)
    layout.setSpacing(12)

    # Section 1: Profile & Location
    profile_card, profile_lay = _create_section_card("Profile & Location")
    profile_row: QHBoxLayout = QHBoxLayout()
    profile_row.setSpacing(12)

    u_col: QVBoxLayout = QVBoxLayout()
    u_col.setSpacing(4)
    u_col.addWidget(QLabel("Display Username:"))
    dlg.edit_username = QLineEdit()
    dlg.edit_username.setPlaceholderText(get_os_username())
    u_col.addWidget(dlg.edit_username)
    profile_row.addLayout(u_col, 1)

    addr_col: QVBoxLayout = QVBoxLayout()
    addr_col.setSpacing(4)
    addr_col.addWidget(QLabel("Default Address:"))
    dlg.edit_address = QLineEdit()
    dlg.edit_address.setPlaceholderText("e.g. Kuala Lumpur, Malaysia (blank = auto-detect)")
    addr_col.addWidget(dlg.edit_address)
    profile_row.addLayout(addr_col, 2)
    profile_lay.addLayout(profile_row)

    profile_hint: QLabel = QLabel(
        "Username is shown on chat bubbles & extensions. Address is used by Weather and location tools."
    )
    profile_hint.setObjectName("hintLabel")
    profile_hint.setWordWrap(True)
    profile_lay.addWidget(profile_hint)
    layout.addWidget(profile_card)

    # Section 2: Keyboard Shortcuts
    shortcuts_card, shortcuts_lay = _create_section_card("Keyboard Shortcuts")
    sc_row1: QHBoxLayout = QHBoxLayout()
    sc_row1.setSpacing(12)

    hk_col: QVBoxLayout = QVBoxLayout()
    hk_col.setSpacing(4)
    hk_col.addWidget(QLabel("Global Activation Hotkey:"))
    dlg.edit_hotkey = QLineEdit()
    dlg.edit_hotkey.setPlaceholderText("e.g. Alt+Space, Ctrl+Space")
    hk_col.addWidget(dlg.edit_hotkey)
    sc_row1.addLayout(hk_col, 1)

    sc_new_col: QVBoxLayout = QVBoxLayout()
    sc_new_col.setSpacing(4)
    sc_new_col.addWidget(QLabel("New Chat Session:"))
    dlg.edit_shortcut_new_session = QLineEdit()
    dlg.edit_shortcut_new_session.setPlaceholderText("Ctrl+N")
    sc_new_col.addWidget(dlg.edit_shortcut_new_session)
    sc_row1.addLayout(sc_new_col, 1)
    shortcuts_lay.addLayout(sc_row1)

    sc_row2: QHBoxLayout = QHBoxLayout()
    sc_row2.setSpacing(12)

    sc_next_col: QVBoxLayout = QVBoxLayout()
    sc_next_col.setSpacing(4)
    sc_next_col.addWidget(QLabel("Next Session (Down):"))
    dlg.edit_shortcut_next_session = QLineEdit()
    dlg.edit_shortcut_next_session.setPlaceholderText("Ctrl+Tab")
    sc_next_col.addWidget(dlg.edit_shortcut_next_session)
    sc_row2.addLayout(sc_next_col, 1)

    sc_prev_col: QVBoxLayout = QVBoxLayout()
    sc_prev_col.setSpacing(4)
    sc_prev_col.addWidget(QLabel("Previous Session (Up):"))
    dlg.edit_shortcut_prev_session = QLineEdit()
    dlg.edit_shortcut_prev_session.setPlaceholderText("Ctrl+Shift+Tab")
    sc_prev_col.addWidget(dlg.edit_shortcut_prev_session)
    sc_row2.addLayout(sc_prev_col, 1)
    shortcuts_lay.addLayout(sc_row2)
    layout.addWidget(shortcuts_card)

    # Section 3: Notifications & Audio
    notif_card, notif_lay = _create_section_card("Notifications & Audio")
    notif_row: QHBoxLayout = QHBoxLayout()
    notif_row.setSpacing(12)

    notif_col: QVBoxLayout = QVBoxLayout()
    notif_col.setSpacing(4)
    notif_col.addWidget(QLabel("Notification Style:"))
    dlg.combo_notif_style = QComboBox()
    dlg.combo_notif_style.addItem("Ethorax Compact (KDE Neon Style)", userData="ethorax")
    dlg.combo_notif_style.addItem("OS System Tray Notification", userData="os")
    notif_col.addWidget(dlg.combo_notif_style)
    notif_row.addLayout(notif_col, 2)

    test_col: QVBoxLayout = QVBoxLayout()
    test_col.setSpacing(4)
    test_col.addWidget(QLabel("Preview:"))
    btn_test_notif: QPushButton = QPushButton("Test Notification")
    btn_test_notif.setObjectName("secondaryBtn")
    btn_test_notif.setCursor(Qt.CursorShape.PointingHandCursor)

    def _fire_test_notification() -> None:
        selected_style: str = str(dlg.combo_notif_style.currentData() or "ethorax").strip().lower()
        body_msg: str = (
            "OS System Tray notification test from Ethorax!"
            if selected_style == "os"
            else "Hover over this card to pause the KDE Neon timeout bar!"
        )
        notification_manager.notify(
            title="Ethorax Notification",
            message=body_msg,
            level="notify",
            style_override=selected_style,
        )

    btn_test_notif.clicked.connect(_fire_test_notification)
    test_col.addWidget(btn_test_notif)
    notif_row.addLayout(test_col, 1)
    notif_lay.addLayout(notif_row)

    dlg.toggle_notif_sound = ModernToggleSwitch(
        "Enable Theme Audio Cues (notify.wav, warning.wav, error.wav)"
    )
    notif_lay.addWidget(dlg.toggle_notif_sound)
    layout.addWidget(notif_card)

    # Section 4: Startup, Behavior & Diagnostics
    sys_card, sys_lay = _create_section_card("Startup, Behavior & Diagnostics")
    sys_row: QHBoxLayout = QHBoxLayout()
    sys_row.setSpacing(12)

    splash_col: QVBoxLayout = QVBoxLayout()
    splash_col.setSpacing(4)
    splash_col.addWidget(QLabel("Startup Splash Minimum Duration (ms):"))
    dlg.spin_splash_duration = QSpinBox()
    dlg.spin_splash_duration.setRange(0, 15000)
    dlg.spin_splash_duration.setSingleStep(100)
    dlg.spin_splash_duration.setValue(1000)
    splash_col.addWidget(dlg.spin_splash_duration)
    sys_row.addLayout(splash_col, 1)

    log_col: QVBoxLayout = QVBoxLayout()
    log_col.setSpacing(4)
    log_col.addWidget(QLabel("Log Verbosity Level:"))
    dlg.combo_log_level = QComboBox()
    dlg.combo_log_level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
    log_col.addWidget(dlg.combo_log_level)
    sys_row.addLayout(log_col, 1)
    sys_lay.addLayout(sys_row)

    dlg.toggle_start_with_os = ModernToggleSwitch("Start Ethorax automatically with OS")
    sys_lay.addWidget(dlg.toggle_start_with_os)

    dlg.toggle_new_chat = ModernToggleSwitch("Start with fresh chat on every summon")
    sys_lay.addWidget(dlg.toggle_new_chat)
    layout.addWidget(sys_card)

    layout.addStretch()
    scroll.setWidget(widget)
    return scroll


def build_quick_launch_tab(dlg: Any) -> QWidget:
    # Builds Prompt Overlay configuration tab
    widget: QWidget = QWidget()
    widget.setObjectName("settingsTabPage")
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(10, 8, 20, 12)
    layout.setSpacing(14)

    desc: QLabel = QLabel(
        "Prompt Overlay opens on the 1st hotkey press for ultra-fast, zero-LLM matching of "
        "zero-argument tools. Pressing the hotkey a 2nd time transitions to the full Chat GUI."
    )
    desc.setObjectName("mutedDescLabel")
    desc.setWordWrap(True)
    layout.addWidget(desc)

    layout.addWidget(QLabel("Maximum Suggestions Shown (Default: 5):"))
    dlg.spin_ql_max = QSpinBox()
    dlg.spin_ql_max.setRange(1, 15)
    dlg.spin_ql_max.setValue(5)
    layout.addWidget(dlg.spin_ql_max)

    queue_frame: QFrame = QFrame()
    queue_frame.setObjectName("settingsSubCard")
    q_layout: QVBoxLayout = QVBoxLayout(queue_frame)
    q_lbl: QLabel = QLabel(
        "Extension Dialog Queue System: Extensions can enqueue custom question & answer arrays "
        "(e.g., ['yes', 'no', 'abort', 'cancel']) into Prompt Overlay. Only one displays at a time."
    )
    q_lbl.setObjectName("secondaryBodyLabel")
    q_lbl.setWordWrap(True)
    q_layout.addWidget(q_lbl)

    btn_test_ql: QPushButton = QPushButton("Test Queued Custom Dialog in Prompt Overlay")
    btn_test_ql.setObjectName("secondaryBtn")
    btn_test_ql.clicked.connect(dlg._test_quick_launch_dialog)
    q_layout.addWidget(btn_test_ql)

    layout.addWidget(queue_frame)
    layout.addStretch()
    return widget


def build_about_tab(dlg: Any) -> QWidget:
    # Builds About Ethorax tab crediting Zigatronz and outlining vision, aim, and motto
    meta: Dict[str, Any] = get_app_metadata()
    widget: QWidget = QWidget()
    widget.setObjectName("settingsTabPage")
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(16, 14, 20, 14)
    layout.setSpacing(12)

    logo_lbl: QLabel = QLabel()
    pix: QPixmap = load_svg_pixmap(BRAND_WORDMARK_PATH, width=200)
    if not pix.isNull():
        logo_lbl.setPixmap(pix)
    else:
        logo_lbl.setText(meta.get("name", "Ethorax"))
        logo_lbl.setObjectName("aboutLogoFallback")
    layout.addWidget(logo_lbl)

    ver_dev_lbl: QLabel = QLabel(
        f"Version {meta.get('version', '1.0.0')}   ·   Architected & Developed by {meta.get('developer', 'Zigatronz')}"
    )
    ver_dev_lbl.setObjectName("accentSubtitleLabel")
    layout.addWidget(ver_dev_lbl)

    motto_lbl: QLabel = QLabel(
        f'“{meta.get("motto", "At your service. Zero-overhead intelligence at the speed of thought.")}”'
    )
    motto_lbl.setObjectName("italicMutedLabel")
    layout.addWidget(motto_lbl)

    about_card: QFrame = QFrame()
    about_card.setObjectName("aboutCard")
    card_vbox: QVBoxLayout = QVBoxLayout(about_card)
    card_vbox.setContentsMargins(14, 14, 14, 14)
    card_vbox.setSpacing(8)

    about_scroll: QScrollArea = QScrollArea()
    about_scroll.setObjectName("settingsTransparentScroll")
    about_scroll.setWidgetResizable(True)
    about_scroll.setFrameShape(QFrame.Shape.NoFrame)
    about_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    about_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    about_scroll.setAutoFillBackground(False)
    about_scroll.viewport().setObjectName("settingsTransparentViewport")
    about_scroll.viewport().setAutoFillBackground(False)

    about_html: str = (
        "<b>What Ethorax Does:</b><br/>"
        "Ethorax is a stealthy, zero-CPU global hotkey command overlay and local AI productivity launcher "
        "for Windows and Linux. It combines an instant algorithmic Prompt Overlay bar with a Dual-Model "
        "Ollama pipeline: a speculative Small Language Model (SLM) filters candidate tools in real time "
        "as you type, while the Main LLM executes commands with minimal token overhead.<br/><br/>"
        "<b>What It Is Used For:</b><br/>"
        "Instant desktop automation, natural-language tool execution, custom PySide6 utility widgets, "
        "and sandboxed plugin workflows without cloud latency or privacy trade-offs.<br/><br/>"
        "<b>Aim & Vision:</b><br/>"
        "To empower developers and power users with a modular, local-first AI operating layer where "
        "every feature is an isolated plugin and every keystroke responds at native speed.<br/><br/>"
        "<b>Developer:</b> Zigatronz"
    )
    dlg.body_lbl = QLabel(about_html)
    dlg.body_lbl.setObjectName("aboutBodyLabel")
    dlg.body_lbl.setWordWrap(True)
    dlg.body_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
    dlg.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    about_scroll.setWidget(dlg.body_lbl)
    card_vbox.addWidget(about_scroll, 1)

    layout.addWidget(about_card, 1)
    return widget