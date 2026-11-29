from __future__ import annotations
from typing import Any, Dict
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from core.notification import (
    ETHORAX_WORDMARK_SVG,
    load_svg_pixmap,
)
from core.ui.settings.config_store import (
    BRAND_WORDMARK_PATH,
    get_app_metadata,
)


def build_about_tab(dlg: Any) -> QWidget:
    # Builds About Ethorax tab with SVG wordmark header and concise product overview
    meta: Dict[str, Any] = get_app_metadata()
    widget: QWidget = QWidget()
    widget.setObjectName("settingsTabPage")
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(16, 14, 20, 14)
    layout.setSpacing(12)

    logo_lbl: QLabel = QLabel()
    pix: QPixmap = load_svg_pixmap(ETHORAX_WORDMARK_SVG, height=34)
    if pix.isNull():
        pix = load_svg_pixmap(BRAND_WORDMARK_PATH, height=34)
    if not pix.isNull():
        logo_lbl.setPixmap(pix)
        logo_lbl.setFixedHeight(pix.height() + 4)
    else:
        logo_lbl.setText(meta.get("name", "Ethorax"))
        logo_lbl.setObjectName("aboutLogoFallback")
    layout.addWidget(logo_lbl)

    ver_dev_lbl: QLabel = QLabel(
        f"Version {meta.get('version', '1.0.0')}   ·   Developed by {meta.get('developer', 'Zigatronz')}"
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
        "<b>Overview</b><br/>"
        "Ethorax is a local-first desktop AI command launcher and automation workspace built for Windows and Linux. "
        "It pairs an instant hotkey-driven Prompt Overlay with a full PySide6 Chat UI powered by local Ollama models, "
        "giving you fast, private control over files, applications, web research, and custom workflows.<br/><br/>"
        "<b>Core Capabilities</b><br/>"
        "• <b>Tiered Tool Routing:</b> Zero-VRAM keyword matching with on-demand SLM routing and periodic tool pruning "
        "to keep context lean and responsive.<br/>"
        "• <b>Interactive Workflows:</b> Native Chat UI clarification forms, multi-step ReAct execution, vision (VLM) &amp; "
        "PDF inspection, and optional SearXNG web grounding &amp; Deep Research.<br/>"
        "• <b>Automation &amp; Memory:</b> Event-driven folder watchdogs, scheduled tasks, and a persistent two-tier "
        "long-term memory engine.<br/>"
        "• <b>Modular Extensions &amp; Mesh:</b> Hot-reloadable isolated extensions and AES-128-GCM encrypted "
        "LAN/Tailscale peer control.<br/><br/>"
        "<b>Design Philosophy</b><br/>"
        "Built for low idle overhead, strict local privacy, and practical day-to-day utility—every component stays "
        "modular, inspectable, and under your direct control.<br/><br/>"
        "<b>Maintainer:</b> Zigatronz"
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
