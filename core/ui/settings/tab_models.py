from __future__ import annotations
from typing import Any
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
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
from core.notification import MODERN_SCROLLBAR_QSS
from core.ui.widgets import ModernToggleSwitch


def build_models_tab(dlg: Any) -> QWidget:
    # Builds AI & Ollama settings tab with ID-scoped transparency so all inputs and double spinboxes render cleanly
    scroll: QScrollArea = QScrollArea()
    scroll.setObjectName("modelsTabScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setStyleSheet(
        f"QScrollArea#modelsTabScroll {{ background: transparent; border: none; }}\n{MODERN_SCROLLBAR_QSS}"
    )
    scroll.viewport().setObjectName("modelsTabViewport")
    scroll.viewport().setStyleSheet("QWidget#modelsTabViewport { background: transparent; border: none; }")

    widget: QWidget = QWidget()
    widget.setObjectName("modelsTabBody")
    widget.setStyleSheet(
        """
        QWidget#modelsTabBody {
            background: transparent;
        }
        QWidget#modelsTabBody QDoubleSpinBox {
            background-color: #0b0d13;
            border: 1px solid rgba(255, 255, 255, 0.14);
            border-radius: 6px;
            color: #f8fafc;
            padding: 6px 10px;
            font-size: 13px;
        }
        QWidget#modelsTabBody QDoubleSpinBox:focus {
            border: 1px solid #38bdf8;
        }
        """
    )
    layout: QVBoxLayout = QVBoxLayout(widget)
    layout.setContentsMargins(10, 8, 20, 12)
    layout.setSpacing(10)

    host_layout: QHBoxLayout = QHBoxLayout()
    host_vbox: QVBoxLayout = QVBoxLayout()
    host_vbox.addWidget(QLabel("Ollama Host:"))
    dlg.edit_host = QLineEdit()
    dlg.edit_host.setPlaceholderText("127.0.0.1")
    host_vbox.addWidget(dlg.edit_host)
    host_layout.addLayout(host_vbox, 3)

    port_vbox: QVBoxLayout = QVBoxLayout()
    port_vbox.addWidget(QLabel("Port:"))
    dlg.spin_port = QSpinBox()
    dlg.spin_port.setRange(1, 65535)
    dlg.spin_port.setValue(11434)
    port_vbox.addWidget(dlg.spin_port)
    host_layout.addLayout(port_vbox, 1)

    refresh_vbox: QVBoxLayout = QVBoxLayout()
    refresh_vbox.addWidget(QLabel("Installed Models:"))
    dlg.btn_refresh_models = QPushButton("Refresh Models")
    dlg.btn_refresh_models.setObjectName("secondaryBtn")
    dlg.btn_refresh_models.clicked.connect(dlg._fetch_ollama_models_async)
    refresh_vbox.addWidget(dlg.btn_refresh_models)
    host_layout.addLayout(refresh_vbox, 1)
    layout.addLayout(host_layout)

    layout.addWidget(QLabel("Main LLM (Command Execution — Kept Alive 10m in VRAM):"))
    dlg.combo_main_model = QComboBox()
    dlg.combo_main_model.setEditable(True)
    layout.addWidget(dlg.combo_main_model)

    layout.addWidget(QLabel("SLM Model (Fast Lightweight Tasks — Default: phi4-mini:latest):"))
    dlg.combo_slm_model = QComboBox()
    dlg.combo_slm_model.setEditable(True)
    layout.addWidget(dlg.combo_slm_model)

    layout.addWidget(QLabel("Tier-1 Ambiguity Tool Router Model (Optional — blank uses SLM Model on ambiguous submits):"))
    dlg.combo_tool_filter_model = QComboBox()
    dlg.combo_tool_filter_model.setEditable(True)
    layout.addWidget(dlg.combo_tool_filter_model)

    layout.addWidget(QLabel("Vision Language Model / VLM (Used by LLM Tool for Image Analysis):"))
    dlg.combo_vlm_model = QComboBox()
    dlg.combo_vlm_model.setEditable(True)
    if dlg.combo_vlm_model.lineEdit() is not None:
        dlg.combo_vlm_model.lineEdit().setPlaceholderText(
            "Not configured (select an installed Ollama VLM to enable images)"
        )
    layout.addWidget(dlg.combo_vlm_model)

    vlm_hint: QLabel = QLabel(
        "User prompts always go to the Main LLM first. When images are attached, the Main LLM invokes the VLM tool (analyze_image) as needed."
    )
    vlm_hint.setWordWrap(True)
    vlm_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
    layout.addWidget(vlm_hint)

    layout.addWidget(QLabel("Tool & Memory Filtering Debounce Interval (milliseconds):"))
    dlg.spin_debounce = QSpinBox()
    dlg.spin_debounce.setRange(50, 3000)
    dlg.spin_debounce.setSingleStep(25)
    dlg.spin_debounce.setValue(150)
    layout.addWidget(dlg.spin_debounce)

    layout.addWidget(QLabel("Active Tool Pruning Interval (user messages per SLM review chunk):"))
    dlg.spin_tool_prune_interval = QSpinBox()
    dlg.spin_tool_prune_interval.setRange(1, 50)
    dlg.spin_tool_prune_interval.setSingleStep(1)
    dlg.spin_tool_prune_interval.setValue(3)
    dlg.spin_tool_prune_interval.setToolTip(
        "Every N user messages (2N total messages), the SLM reviews the conversation chunk and deactivates irrelevant tool groups."
    )
    layout.addWidget(dlg.spin_tool_prune_interval)

    layout.addWidget(QLabel("ReAct / Tool-Call Loop Limit (max tool iterations per turn, 1–25):"))
    dlg.spin_react_max_steps = QSpinBox()
    dlg.spin_react_max_steps.setRange(1, 25)
    dlg.spin_react_max_steps.setSingleStep(1)
    dlg.spin_react_max_steps.setValue(6)
    dlg.spin_react_max_steps.setToolTip(
        "Maximum number of sequential ReAct tool-call steps (e.g., web_search -> fetch_webpage -> retry) allowed per user turn before synthesizing a final answer."
    )
    layout.addWidget(dlg.spin_react_max_steps)

    # SearXNG Online Search & Deep Research Section
    searx_frame: QFrame = QFrame()
    searx_frame.setObjectName("searxSettingsCard")
    searx_frame.setStyleSheet(
        "QFrame#searxSettingsCard { background-color: rgba(255, 255, 255, 0.03); "
        "border: 1px solid rgba(56, 189, 248, 0.22); border-radius: 8px; padding: 8px; }"
    )
    sx_layout: QVBoxLayout = QVBoxLayout(searx_frame)
    sx_layout.setSpacing(8)

    sx_hdr: QHBoxLayout = QHBoxLayout()
    sx_title: QLabel = QLabel("SearXNG Online Search & Deep Research")
    sx_title.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 700; border: none;")
    sx_hdr.addWidget(sx_title)
    sx_hdr.addStretch()

    dlg.lbl_searxng_status = QLabel("Status: Inactive")
    dlg.lbl_searxng_status.setStyleSheet("color: #94a3b8; font-size: 11px; font-family: monospace; border: none;")
    sx_hdr.addWidget(dlg.lbl_searxng_status)
    sx_layout.addLayout(sx_hdr)

    dlg.toggle_searxng_enabled = ModernToggleSwitch(
        "Enable SearXNG web search, webpage reader, and Deep Research tools"
    )
    sx_layout.addWidget(dlg.toggle_searxng_enabled)

    sx_url_row: QHBoxLayout = QHBoxLayout()
    dlg.edit_searxng_url = QLineEdit()
    dlg.edit_searxng_url.setPlaceholderText("Auto-discovered or manual URL, e.g. http://127.0.0.1:8080")
    sx_url_row.addWidget(dlg.edit_searxng_url, 1)

    dlg.btn_ping_searxng = QPushButton("Ping / Test")
    dlg.btn_ping_searxng.setObjectName("secondaryBtn")
    dlg.btn_ping_searxng.setToolTip("Test live connection, latency, and SearXNG /config response for this URL")
    dlg.btn_ping_searxng.clicked.connect(dlg._ping_searxng_now)
    sx_url_row.addWidget(dlg.btn_ping_searxng)

    btn_scan_searxng: QPushButton = QPushButton("Scan Localhost & LAN")
    btn_scan_searxng.setObjectName("secondaryBtn")
    btn_scan_searxng.clicked.connect(dlg._scan_searxng_now)
    sx_url_row.addWidget(btn_scan_searxng)
    sx_layout.addLayout(sx_url_row)

    sx_note: QLabel = QLabel(
        "Scans ports 8080, 8888, 8081, 8880, 8181 on localhost first, then LAN. "
        "Validates via /config before requesting approval in Quick Launch."
    )
    sx_note.setWordWrap(True)
    sx_note.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
    sx_layout.addWidget(sx_note)

    layout.addWidget(searx_frame)

    # Deep Research Behavior & Tuning Parameters Section
    dr_frame: QFrame = QFrame()
    dr_frame.setObjectName("deepResearchSettingsCard")
    dr_frame.setStyleSheet(
        "QFrame#deepResearchSettingsCard { background-color: rgba(255, 255, 255, 0.03); "
        "border: 1px solid rgba(56, 189, 248, 0.22); border-radius: 8px; padding: 8px; }"
    )
    dr_layout: QVBoxLayout = QVBoxLayout(dr_frame)
    dr_layout.setSpacing(8)

    dr_title: QLabel = QLabel("Deep Research Tuning Parameters")
    dr_title.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: 700; border: none;")
    dr_layout.addWidget(dr_title)

    dr_desc: QLabel = QLabel(
        "Tune search depth, scraping budget, context size, temperature, and model strategy for iterative Deep Research."
    )
    dr_desc.setWordWrap(True)
    dr_desc.setStyleSheet("color: #94a3b8; font-size: 11px; border: none;")
    dr_layout.addWidget(dr_desc)

    dr_row1: QHBoxLayout = QHBoxLayout()
    dr_iter_col: QVBoxLayout = QVBoxLayout()
    dr_iter_col.addWidget(QLabel("Max Search Rounds (1–8):"))
    dlg.spin_dr_max_iterations = QSpinBox()
    dlg.spin_dr_max_iterations.setRange(1, 8)
    dlg.spin_dr_max_iterations.setValue(3)
    dr_iter_col.addWidget(dlg.spin_dr_max_iterations)
    dr_row1.addLayout(dr_iter_col, 1)

    dr_q_col: QVBoxLayout = QVBoxLayout()
    dr_q_col.addWidget(QLabel("Queries per Round (1–6):"))
    dlg.spin_dr_queries_per_round = QSpinBox()
    dlg.spin_dr_queries_per_round.setRange(1, 6)
    dlg.spin_dr_queries_per_round.setValue(3)
    dr_q_col.addWidget(dlg.spin_dr_queries_per_round)
    dr_row1.addLayout(dr_q_col, 1)
    dr_layout.addLayout(dr_row1)

    dr_row2: QHBoxLayout = QHBoxLayout()
    dr_res_col: QVBoxLayout = QVBoxLayout()
    dr_res_col.addWidget(QLabel("SearXNG Results / Query (2–15):"))
    dlg.spin_dr_search_results = QSpinBox()
    dlg.spin_dr_search_results.setRange(2, 15)
    dlg.spin_dr_search_results.setValue(5)
    dr_res_col.addWidget(dlg.spin_dr_search_results)
    dr_row2.addLayout(dr_res_col, 1)

    dr_urls_col: QVBoxLayout = QVBoxLayout()
    dr_urls_col.addWidget(QLabel("Webpages Scraped / Round (1–8):"))
    dlg.spin_dr_urls_per_round = QSpinBox()
    dlg.spin_dr_urls_per_round.setRange(1, 8)
    dlg.spin_dr_urls_per_round.setValue(3)
    dr_urls_col.addWidget(dlg.spin_dr_urls_per_round)
    dr_row2.addLayout(dr_urls_col, 1)
    dr_layout.addLayout(dr_row2)

    dr_row3: QHBoxLayout = QHBoxLayout()
    dr_chars_col: QVBoxLayout = QVBoxLayout()
    dr_chars_col.addWidget(QLabel("Max Chars per Webpage:"))
    dlg.spin_dr_max_page_chars = QSpinBox()
    dlg.spin_dr_max_page_chars.setRange(1000, 25000)
    dlg.spin_dr_max_page_chars.setSingleStep(500)
    dlg.spin_dr_max_page_chars.setValue(7500)
    dr_chars_col.addWidget(dlg.spin_dr_max_page_chars)
    dr_row3.addLayout(dr_chars_col, 1)

    dr_timeout_col: QVBoxLayout = QVBoxLayout()
    dr_timeout_col.addWidget(QLabel("Webpage Timeout (sec):"))
    dlg.spin_dr_page_timeout = QSpinBox()
    dlg.spin_dr_page_timeout.setRange(5, 60)
    dlg.spin_dr_page_timeout.setValue(15)
    dr_timeout_col.addWidget(dlg.spin_dr_page_timeout)
    dr_row3.addLayout(dr_timeout_col, 1)
    dr_layout.addLayout(dr_row3)

    dr_row4: QHBoxLayout = QHBoxLayout()
    dr_ctx_col: QVBoxLayout = QVBoxLayout()
    dr_ctx_col.addWidget(QLabel("LLM Context Window (num_ctx):"))
    dlg.spin_dr_num_ctx = QSpinBox()
    dlg.spin_dr_num_ctx.setRange(2048, 32768)
    dlg.spin_dr_num_ctx.setSingleStep(1024)
    dlg.spin_dr_num_ctx.setValue(8192)
    dr_ctx_col.addWidget(dlg.spin_dr_num_ctx)
    dr_row4.addLayout(dr_ctx_col, 1)

    dr_mode_col: QVBoxLayout = QVBoxLayout()
    dr_mode_col.addWidget(QLabel("Model Strategy:"))
    dlg.combo_dr_model_mode = QComboBox()
    dlg.combo_dr_model_mode.addItem("Main LLM for all stages", "main_llm")
    dlg.combo_dr_model_mode.addItem("SLM for planning/summary + Main LLM report", "slm_for_summary")
    dlg.combo_dr_model_mode.addItem("SLM for all stages (fastest)", "slm_only")
    dr_mode_col.addWidget(dlg.combo_dr_model_mode)
    dr_row4.addLayout(dr_mode_col, 1)
    dr_layout.addLayout(dr_row4)

    dr_row5: QHBoxLayout = QHBoxLayout()
    dr_ptemp_col: QVBoxLayout = QVBoxLayout()
    dr_ptemp_col.addWidget(QLabel("Planner & Summarizer Temp (0.0–1.0):"))
    dlg.spin_dr_planner_temp = QDoubleSpinBox()
    dlg.spin_dr_planner_temp.setRange(0.0, 1.0)
    dlg.spin_dr_planner_temp.setSingleStep(0.05)
    dlg.spin_dr_planner_temp.setDecimals(2)
    dlg.spin_dr_planner_temp.setValue(0.10)
    dr_ptemp_col.addWidget(dlg.spin_dr_planner_temp)
    dr_row5.addLayout(dr_ptemp_col, 1)

    dr_rtemp_col: QVBoxLayout = QVBoxLayout()
    dr_rtemp_col.addWidget(QLabel("Final Report Temp (0.0–1.0):"))
    dlg.spin_dr_report_temp = QDoubleSpinBox()
    dlg.spin_dr_report_temp.setRange(0.0, 1.0)
    dlg.spin_dr_report_temp.setSingleStep(0.05)
    dlg.spin_dr_report_temp.setDecimals(2)
    dlg.spin_dr_report_temp.setValue(0.25)
    dr_rtemp_col.addWidget(dlg.spin_dr_report_temp)
    dr_row5.addLayout(dr_rtemp_col, 1)
    dr_layout.addLayout(dr_row5)

    layout.addWidget(dr_frame)
    layout.addStretch()

    scroll.setWidget(widget)
    return scroll