from __future__ import annotations
from typing import Any
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def build_prompt_overlay_tab(dlg: Any) -> QWidget:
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
    btn_test_ql.clicked.connect(dlg._test_prompt_overlay_dialog)
    q_layout.addWidget(btn_test_ql)

    layout.addWidget(queue_frame)
    layout.addStretch()
    return widget
