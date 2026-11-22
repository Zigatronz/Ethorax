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
    MODERN_SCROLLBAR_QSS,
    load_svg_pixmap,
    notification_manager,
    theme_manager,
)
from core.ui.settings.config_store import (
    BRAND_WORDMARK_PATH,
    get_app_metadata,
    get_os_username,
)
from core.ui.widgets import ModernToggleSwitch


def build_general_tab(dlg: Any) -> QWidget:
    # Builds General & Theme settings tab with ID-scoped transparency so child inputs keep their styles
    scroll: QScrollArea = QScrollArea()
    scroll.setObjectName("generalTabScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setStyleSheet(
        f"QScrollArea#generalTabScroll {{ background: transparent; border: none; }}\n{MODERN_SCROLLBAR_QSS}"
    )
    scroll.viewport().setObjectName("generalTabViewport")
    scroll.viewport().setStyleSheet("QWidget#generalTabViewport { background: transparent; border: none; }")

    widget: QWidget = QWidget()
    widget.setObjectName("generalTabBody")
    widget.setStyleSheet("QWidget#generalTabBody { background: transparent; }")
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(10, 8, 20, 12)
    layout.setSpacing(12)

    # Row 1: Username & Global Hotkey
    row1: QHBoxLayout = QHBoxLayout()
    u_col: QVBoxLayout = QVBoxLayout()
    u_col.addWidget(QLabel("Display Username (shown on chat bubbles & extensions):"))
    dlg.edit_username = QLineEdit()
    dlg.edit_username.setPlaceholderText(get_os_username())
    u_col.addWidget(dlg.edit_username)
    row1.addLayout(u_col, 1)

    hk_col: QVBoxLayout = QVBoxLayout()
    hk_col.addWidget(QLabel("Global Activation Hotkey:"))
    dlg.edit_hotkey = QLineEdit()
    dlg.edit_hotkey.setPlaceholderText("e.g. Alt+Space, Ctrl+Space")
    hk_col.addWidget(dlg.edit_hotkey)
    row1.addLayout(hk_col, 1)
    layout.addLayout(row1)

    # Row 1b: Default Address (auto-populated from IP if blank)
    addr_col: QVBoxLayout = QVBoxLayout()
    addr_col.addWidget(
        QLabel("Address (default location for Weather & location tools; auto-detected from IP if blank):")
    )
    dlg.edit_address = QLineEdit()
    dlg.edit_address.setPlaceholderText("e.g. Kuala Lumpur, Malaysia (leave blank to auto-detect on startup)")
    addr_col.addWidget(dlg.edit_address)
    layout.addLayout(addr_col)

    # Row 2: Theme & Log Level
    row2: QHBoxLayout = QHBoxLayout()
    theme_col: QVBoxLayout = QVBoxLayout()
    theme_col.addWidget(QLabel("Visual & Sound Theme (core/theme & userdata/theme):"))
    dlg.combo_theme = QComboBox()
    themes = theme_manager.get_available_themes()
    for t_id, t_data in themes.items():
        dlg.combo_theme.addItem(f"{t_data.get('name', t_id)} ({t_id})", userData=t_id)
    theme_col.addWidget(dlg.combo_theme)
    row2.addLayout(theme_col, 1)

    log_col: QVBoxLayout = QVBoxLayout()
    log_col.addWidget(QLabel("Log Verbosity Level:"))
    dlg.combo_log_level = QComboBox()
    dlg.combo_log_level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
    log_col.addWidget(dlg.combo_log_level)
    row2.addLayout(log_col, 1)
    layout.addLayout(row2)

    # Row 3: Notification Style & Test button (immediately honors currently selected combo style)
    row3: QHBoxLayout = QHBoxLayout()
    notif_col: QVBoxLayout = QVBoxLayout()
    notif_col.addWidget(QLabel("Notification Style:"))
    dlg.combo_notif_style = QComboBox()
    dlg.combo_notif_style.addItem("Ethorax Compact (KDE Neon Style)", userData="ethorax")
    dlg.combo_notif_style.addItem("OS System Tray Notification", userData="os")
    notif_col.addWidget(dlg.combo_notif_style)
    row3.addLayout(notif_col, 2)

    test_col: QVBoxLayout = QVBoxLayout()
    test_col.addWidget(QLabel("Preview Notification:"))
    btn_test_notif: QPushButton = QPushButton("Test Notification")
    btn_test_notif.setObjectName("secondaryBtn")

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
    row3.addLayout(test_col, 1)
    layout.addLayout(row3)

    # Row 4: Chat Session Keyboard Shortcuts
    row_shortcuts: QHBoxLayout = QHBoxLayout()
    sc_new_col: QVBoxLayout = QVBoxLayout()
    sc_new_col.addWidget(QLabel("New Session Shortcut:"))
    dlg.edit_shortcut_new_session = QLineEdit()
    dlg.edit_shortcut_new_session.setPlaceholderText("Ctrl+N")
    sc_new_col.addWidget(dlg.edit_shortcut_new_session)
    row_shortcuts.addLayout(sc_new_col, 1)

    sc_next_col: QVBoxLayout = QVBoxLayout()
    sc_next_col.addWidget(QLabel("Next Session Shortcut (Down):"))
    dlg.edit_shortcut_next_session = QLineEdit()
    dlg.edit_shortcut_next_session.setPlaceholderText("Ctrl+Tab")
    sc_next_col.addWidget(dlg.edit_shortcut_next_session)
    row_shortcuts.addLayout(sc_next_col, 1)

    sc_prev_col: QVBoxLayout = QVBoxLayout()
    sc_prev_col.addWidget(QLabel("Previous Session Shortcut (Up):"))
    dlg.edit_shortcut_prev_session = QLineEdit()
    dlg.edit_shortcut_prev_session.setPlaceholderText("Ctrl+Shift+Tab")
    sc_prev_col.addWidget(dlg.edit_shortcut_prev_session)
    row_shortcuts.addLayout(sc_prev_col, 1)
    layout.addLayout(row_shortcuts)

    # Row 5: Startup Splash Minimum Duration (ms)
    row4: QHBoxLayout = QHBoxLayout()
    splash_col: QVBoxLayout = QVBoxLayout()
    splash_col.addWidget(QLabel("Startup Splash Minimum Duration (ms):"))
    dlg.spin_splash_duration = QSpinBox()
    dlg.spin_splash_duration.setRange(0, 15000)
    dlg.spin_splash_duration.setSingleStep(100)
    dlg.spin_splash_duration.setValue(1000)
    splash_col.addWidget(dlg.spin_splash_duration)
    row4.addLayout(splash_col, 1)
    layout.addLayout(row4)

    # Modern Toggle Switches
    dlg.toggle_start_with_os = ModernToggleSwitch("Start Ethorax automatically with OS")
    layout.addWidget(dlg.toggle_start_with_os)

    dlg.toggle_new_chat = ModernToggleSwitch("Start with fresh chat on every summon")
    layout.addWidget(dlg.toggle_new_chat)

    dlg.toggle_notif_sound = ModernToggleSwitch(
        "Enable Theme Audio Cues (notify.wav, warning.wav, error.wav)"
    )
    layout.addWidget(dlg.toggle_notif_sound)

    layout.addStretch()
    scroll.setWidget(widget)
    return scroll


def build_quick_launch_tab(dlg: Any) -> QWidget:
    # Builds Quick Launch configuration tab
    widget: QWidget = QWidget()
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(10, 8, 20, 12)
    layout.setSpacing(14)

    desc: QLabel = QLabel(
        "Quick Launch opens on the 1st hotkey press for ultra-fast, zero-LLM matching of "
        "zero-argument tools. Pressing the hotkey a 2nd time transitions to the full Chat GUI."
    )
    desc.setWordWrap(True)
    desc.setStyleSheet("color: #94a3b8; font-size: 12px;")
    layout.addWidget(desc)

    layout.addWidget(QLabel("Maximum Suggestions Shown (Default: 5):"))
    dlg.spin_ql_max = QSpinBox()
    dlg.spin_ql_max.setRange(1, 15)
    dlg.spin_ql_max.setValue(5)
    layout.addWidget(dlg.spin_ql_max)

    queue_frame: QFrame = QFrame()
    queue_frame.setStyleSheet(
        "QFrame { background-color: rgba(255, 255, 255, 0.03); "
        "border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 8px; padding: 10px; }"
    )
    q_layout: QVBoxLayout = QVBoxLayout(queue_frame)
    q_lbl: QLabel = QLabel(
        "Extension Dialog Queue System: Extensions can enqueue custom question & answer arrays "
        "(e.g., ['yes', 'no', 'abort', 'cancel']) into Quick Launch. Only one displays at a time."
    )
    q_lbl.setWordWrap(True)
    q_lbl.setStyleSheet("color: #cbd5e1; font-size: 12px; border: none;")
    q_layout.addWidget(q_lbl)

    btn_test_ql: QPushButton = QPushButton("Test Queued Custom Dialog in Quick Launch")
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
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(16, 14, 20, 14)
    layout.setSpacing(12)

    logo_lbl: QLabel = QLabel()
    pix: QPixmap = load_svg_pixmap(BRAND_WORDMARK_PATH, width=200)
    if not pix.isNull():
        logo_lbl.setPixmap(pix)
    else:
        logo_lbl.setText(meta.get("name", "Ethorax"))
        logo_lbl.setStyleSheet("font-size: 24px; font-weight: 800; color: #38bdf8;")
    layout.addWidget(logo_lbl)

    ver_dev_lbl: QLabel = QLabel(
        f"Version {meta.get('version', '1.0.0')}   ·   Architected & Developed by {meta.get('developer', 'Zigatronz')}"
    )
    ver_dev_lbl.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 700;")
    layout.addWidget(ver_dev_lbl)

    motto_lbl: QLabel = QLabel(
        f'“{meta.get("motto", "At your service. Zero-overhead intelligence at the speed of thought.")}”'
    )
    motto_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; font-style: italic;")
    layout.addWidget(motto_lbl)

    about_card: QFrame = QFrame()
    about_card.setObjectName("aboutCard")
    about_card.setStyleSheet(
        "QFrame#aboutCard { background-color: #0b0d14; border: 1px solid rgba(255,255,255,0.08); border-radius: 10px; }"
    )
    card_vbox: QVBoxLayout = QVBoxLayout(about_card)
    card_vbox.setContentsMargins(14, 14, 14, 14)
    card_vbox.setSpacing(8)

    about_scroll: QScrollArea = QScrollArea()
    about_scroll.setWidgetResizable(True)
    about_scroll.setFrameShape(QFrame.Shape.NoFrame)
    about_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    about_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    about_scroll.setAutoFillBackground(False)
    about_scroll.viewport().setAutoFillBackground(False)
    about_scroll.viewport().setStyleSheet("background: transparent; background-color: transparent; border: none;")
    about_scroll.setStyleSheet(
        "QScrollArea { background: transparent; background-color: transparent; border: none; }\n"
        + MODERN_SCROLLBAR_QSS
    )

    about_html: str = (
        "<b>What Ethorax Does:</b><br/>"
        "Ethorax is a stealthy, zero-CPU global hotkey command overlay and local AI productivity launcher "
        "for Windows and Linux. It combines an instant algorithmic Quick Launch bar with a Dual-Model "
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
    dlg.body_lbl.setWordWrap(True)
    dlg.body_lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
    dlg.body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    dlg.body_lbl.setStyleSheet(
        "color: #cbd5e1; font-size: 12px; line-height: 1.5; background: transparent; border: none; padding-right: 12px;"
    )
    about_scroll.setWidget(dlg.body_lbl)
    card_vbox.addWidget(about_scroll, 1)

    layout.addWidget(about_card, 1)
    return widget