from __future__ import annotations
from typing import Any, Tuple
from PySide6.QtCore import Qt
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
from core.ui.widgets.controls import ModernToggleSwitch


def _create_section_card(title: str) -> Tuple[QFrame, QVBoxLayout]:
    # Creates a consistently padded themed section card matching the General settings tab
    card: QFrame = QFrame()
    card.setObjectName("settingsSectionCard")
    card_lay: QVBoxLayout = QVBoxLayout(card)
    card_lay.setContentsMargins(14, 12, 14, 12)
    card_lay.setSpacing(10)

    hdr: QLabel = QLabel(title)
    hdr.setObjectName("sectionAccentTitle")
    card_lay.addWidget(hdr)
    return card, card_lay


def build_models_tab(dlg: Any) -> QWidget:
    # Builds cleanly grouped AI & Ollama settings tab (Server, Models, Agent Pipeline, SearXNG, Deep Research)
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

    # Section 1: Ollama Server Connection
    server_card, server_lay = _create_section_card("Ollama Server Connection")
    host_layout: QHBoxLayout = QHBoxLayout()
    host_layout.setSpacing(12)

    host_vbox: QVBoxLayout = QVBoxLayout()
    host_vbox.setSpacing(4)
    host_vbox.addWidget(QLabel("Ollama Host:"))
    dlg.edit_host = QLineEdit()
    dlg.edit_host.setPlaceholderText("127.0.0.1")
    host_vbox.addWidget(dlg.edit_host)
    host_layout.addLayout(host_vbox, 3)

    port_vbox: QVBoxLayout = QVBoxLayout()
    port_vbox.setSpacing(4)
    port_vbox.addWidget(QLabel("Port:"))
    dlg.spin_port = QSpinBox()
    dlg.spin_port.setRange(1, 65535)
    dlg.spin_port.setValue(11434)
    port_vbox.addWidget(dlg.spin_port)
    host_layout.addLayout(port_vbox, 1)

    refresh_vbox: QVBoxLayout = QVBoxLayout()
    refresh_vbox.setSpacing(4)
    refresh_vbox.addWidget(QLabel("Installed Models:"))
    dlg.btn_refresh_models = QPushButton("Refresh Models")
    dlg.btn_refresh_models.setObjectName("secondaryBtn")
    dlg.btn_refresh_models.setCursor(Qt.CursorShape.PointingHandCursor)
    dlg.btn_refresh_models.clicked.connect(dlg._fetch_ollama_models_async)
    refresh_vbox.addWidget(dlg.btn_refresh_models)
    host_layout.addLayout(refresh_vbox, 1)

    server_lay.addLayout(host_layout)
    layout.addWidget(server_card)

    # Section 2: Model Assignments (2x2 balanced grid)
    models_card, models_lay = _create_section_card("Model Assignments")

    models_row1: QHBoxLayout = QHBoxLayout()
    models_row1.setSpacing(12)

    main_col: QVBoxLayout = QVBoxLayout()
    main_col.setSpacing(4)
    main_col.addWidget(QLabel("Main LLM (Chat & Execution — 10m VRAM):"))
    dlg.combo_main_model = QComboBox()
    dlg.combo_main_model.setEditable(True)
    dlg.combo_main_model.setToolTip("Primary model for chat responses and tool execution (kept alive 10m in VRAM).")
    main_col.addWidget(dlg.combo_main_model)
    models_row1.addLayout(main_col, 1)

    slm_col: QVBoxLayout = QVBoxLayout()
    slm_col.setSpacing(4)
    slm_col.addWidget(QLabel("SLM Model (Fast Lightweight Tasks):"))
    dlg.combo_slm_model = QComboBox()
    dlg.combo_slm_model.setEditable(True)
    dlg.combo_slm_model.setToolTip("Small Language Model for fast background tasks (default: phi4-mini:latest).")
    if dlg.combo_slm_model.lineEdit() is not None:
        dlg.combo_slm_model.lineEdit().setPlaceholderText("e.g. phi4-mini:latest")
    slm_col.addWidget(dlg.combo_slm_model)
    models_row1.addLayout(slm_col, 1)
    models_lay.addLayout(models_row1)

    models_row2: QHBoxLayout = QHBoxLayout()
    models_row2.setSpacing(12)

    router_col: QVBoxLayout = QVBoxLayout()
    router_col.setSpacing(4)
    router_col.addWidget(QLabel("Tier-1 Ambiguity Tool Router (Optional):"))
    dlg.combo_tool_filter_model = QComboBox()
    dlg.combo_tool_filter_model.setEditable(True)
    dlg.combo_tool_filter_model.setToolTip(
        "Optional dedicated tool-routing model. Leave blank to fall back to the SLM Model on ambiguous submits."
    )
    if dlg.combo_tool_filter_model.lineEdit() is not None:
        dlg.combo_tool_filter_model.lineEdit().setPlaceholderText("Blank uses SLM Model on ambiguous submits")
    router_col.addWidget(dlg.combo_tool_filter_model)
    models_row2.addLayout(router_col, 1)

    vlm_col: QVBoxLayout = QVBoxLayout()
    vlm_col.setSpacing(4)
    vlm_col.addWidget(QLabel("Vision Language Model / VLM (Images):"))
    dlg.combo_vlm_model = QComboBox()
    dlg.combo_vlm_model.setEditable(True)
    if dlg.combo_vlm_model.lineEdit() is not None:
        dlg.combo_vlm_model.lineEdit().setPlaceholderText(
            "Not configured (select an Ollama VLM to enable images)"
        )
    vlm_col.addWidget(dlg.combo_vlm_model)
    models_row2.addLayout(vlm_col, 1)
    models_lay.addLayout(models_row2)

    vlm_hint: QLabel = QLabel(
        "User prompts always go to the Main LLM first. When images are attached, the Main LLM invokes the VLM tool (analyze_image) as needed."
    )
    vlm_hint.setObjectName("hintLabel")
    vlm_hint.setWordWrap(True)
    models_lay.addWidget(vlm_hint)
    layout.addWidget(models_card)

    # Section 3: Tool Routing & ReAct Agent Pipeline
    pipeline_card, pipeline_lay = _create_section_card("Tool Routing & ReAct Agent Pipeline")

    pipe_row: QHBoxLayout = QHBoxLayout()
    pipe_row.setSpacing(12)

    deb_col: QVBoxLayout = QVBoxLayout()
    deb_col.setSpacing(4)
    deb_col.addWidget(QLabel("Filter Debounce (ms):"))
    dlg.spin_debounce = QSpinBox()
    dlg.spin_debounce.setRange(50, 3000)
    dlg.spin_debounce.setSingleStep(25)
    dlg.spin_debounce.setValue(150)
    dlg.spin_debounce.setToolTip("Debounce interval in milliseconds for live tool and memory filtering while typing.")
    deb_col.addWidget(dlg.spin_debounce)
    pipe_row.addLayout(deb_col, 1)

    prune_col: QVBoxLayout = QVBoxLayout()
    prune_col.setSpacing(4)
    prune_col.addWidget(QLabel("Tool Prune Interval (msgs):"))
    dlg.spin_tool_prune_interval = QSpinBox()
    dlg.spin_tool_prune_interval.setRange(1, 50)
    dlg.spin_tool_prune_interval.setSingleStep(1)
    dlg.spin_tool_prune_interval.setValue(3)
    dlg.spin_tool_prune_interval.setToolTip(
        "Every N user messages (2N total messages), the SLM reviews the conversation chunk and deactivates irrelevant tool groups."
    )
    prune_col.addWidget(dlg.spin_tool_prune_interval)
    pipe_row.addLayout(prune_col, 1)

    react_col: QVBoxLayout = QVBoxLayout()
    react_col.setSpacing(4)
    react_col.addWidget(QLabel("ReAct Loop Limit (1–25):"))
    dlg.spin_react_max_steps = QSpinBox()
    dlg.spin_react_max_steps.setRange(1, 25)
    dlg.spin_react_max_steps.setSingleStep(1)
    dlg.spin_react_max_steps.setValue(6)
    dlg.spin_react_max_steps.setToolTip(
        "Maximum number of sequential ReAct tool-call steps (e.g., web_search -> fetch_webpage -> retry) allowed per user turn before synthesizing a final answer."
    )
    react_col.addWidget(dlg.spin_react_max_steps)
    pipe_row.addLayout(react_col, 1)

    pipeline_lay.addLayout(pipe_row)

    pipe_hint: QLabel = QLabel(
        "Controls live tool/memory debounce, periodic SLM pruning of idle tool groups, max ReAct steps, and always-active hidden tools."
    )
    pipe_hint.setObjectName("hintLabel")
    pipe_hint.setWordWrap(True)
    pipeline_lay.addWidget(pipe_hint)
    layout.addWidget(pipeline_card)

    # Section 3B: Thinking Effort & Multi-Cycle Reasoning (8 GB VRAM Safe)
    think_card, think_lay = _create_section_card("Thinking Effort & Multi-Cycle Reasoning")
    think_desc: QLabel = QLabel(
        "Configure default thinking effort (right-click the Chat Run button to switch) and stateful cycle caps for 8 GB VRAM models."
    )
    think_desc.setObjectName("hintLabel")
    think_desc.setWordWrap(True)
    think_lay.addWidget(think_desc)

    t_row1: QHBoxLayout = QHBoxLayout()
    t_row1.setSpacing(12)

    t_def_col: QVBoxLayout = QVBoxLayout()
    t_def_col.setSpacing(4)
    t_def_col.addWidget(QLabel("Default Effort Tier:"))
    dlg.combo_thinking_effort = QComboBox()
    dlg.combo_thinking_effort.addItem("Off (1 cycle, think=False)", "off")
    dlg.combo_thinking_effort.addItem("Low (1 cycle, think=True)", "low")
    dlg.combo_thinking_effort.addItem("Medium (2-3 cycles: Search + Ground)", "medium")
    dlg.combo_thinking_effort.addItem("High (4-6 cycles: Plan + Deep Research)", "high")
    dlg.combo_thinking_effort.addItem("XHigh (6-10 cycles: Stress-Test + Critic)", "xhigh")
    t_def_col.addWidget(dlg.combo_thinking_effort)
    t_row1.addLayout(t_def_col, 2)

    t_ctx_col: QVBoxLayout = QVBoxLayout()
    t_ctx_col.setSpacing(4)
    t_ctx_col.addWidget(QLabel("Cycle Context Cap (num_ctx):"))
    dlg.spin_thinking_num_ctx = QSpinBox()
    dlg.spin_thinking_num_ctx.setRange(2048, 32768)
    dlg.spin_thinking_num_ctx.setSingleStep(1024)
    dlg.spin_thinking_num_ctx.setValue(4096)
    dlg.spin_thinking_num_ctx.setToolTip("Hard context window cap per reasoning cycle (4096 keeps KV cache comfortably inside 8 GB VRAM).")
    t_ctx_col.addWidget(dlg.spin_thinking_num_ctx)
    t_row1.addLayout(t_ctx_col, 1)
    think_lay.addLayout(t_row1)

    t_row2: QHBoxLayout = QHBoxLayout()
    t_row2.setSpacing(12)

    t_med_col: QVBoxLayout = QVBoxLayout()
    t_med_col.setSpacing(4)
    t_med_col.addWidget(QLabel("Medium Queries (1–6):"))
    dlg.spin_thinking_searxng_queries = QSpinBox()
    dlg.spin_thinking_searxng_queries.setRange(1, 6)
    dlg.spin_thinking_searxng_queries.setValue(3)
    t_med_col.addWidget(dlg.spin_thinking_searxng_queries)
    t_row2.addLayout(t_med_col, 1)

    t_high_col: QVBoxLayout = QVBoxLayout()
    t_high_col.setSpacing(4)
    t_high_col.addWidget(QLabel("High Max Research Loops (1–8):"))
    dlg.spin_thinking_high_iters = QSpinBox()
    dlg.spin_thinking_high_iters.setRange(1, 8)
    dlg.spin_thinking_high_iters.setValue(4)
    t_high_col.addWidget(dlg.spin_thinking_high_iters)
    t_row2.addLayout(t_high_col, 1)

    t_xloop_col: QVBoxLayout = QVBoxLayout()
    t_xloop_col.setSpacing(4)
    t_xloop_col.addWidget(QLabel("XHigh Max Research Loops (1–8):"))
    dlg.spin_thinking_xhigh_loops = QSpinBox()
    dlg.spin_thinking_xhigh_loops.setRange(1, 8)
    dlg.spin_thinking_xhigh_loops.setValue(4)
    t_xloop_col.addWidget(dlg.spin_thinking_xhigh_loops)
    t_row2.addLayout(t_xloop_col, 1)

    t_xcyc_col: QVBoxLayout = QVBoxLayout()
    t_xcyc_col.setSpacing(4)
    t_xcyc_col.addWidget(QLabel("XHigh Hard Cycle Cap (4–15):"))
    dlg.spin_thinking_xhigh_cycles = QSpinBox()
    dlg.spin_thinking_xhigh_cycles.setRange(4, 15)
    dlg.spin_thinking_xhigh_cycles.setValue(10)
    t_xcyc_col.addWidget(dlg.spin_thinking_xhigh_cycles)
    t_row2.addLayout(t_xcyc_col, 1)

    think_lay.addLayout(t_row2)
    layout.addWidget(think_card)

    # Section 4: SearXNG Online Search & Deep Research
    searx_frame: QFrame = QFrame()
    searx_frame.setObjectName("searxSettingsCard")
    sx_layout: QVBoxLayout = QVBoxLayout(searx_frame)
    sx_layout.setContentsMargins(6, 4, 6, 4)
    sx_layout.setSpacing(10)

    sx_hdr: QHBoxLayout = QHBoxLayout()
    sx_title: QLabel = QLabel("SearXNG Online Search & Deep Research")
    sx_title.setObjectName("sectionAccentTitle")
    sx_hdr.addWidget(sx_title)
    sx_hdr.addStretch()

    dlg.lbl_searxng_status = QLabel("Status: Inactive")
    dlg.lbl_searxng_status.setObjectName("searxngStatusLabel")
    sx_hdr.addWidget(dlg.lbl_searxng_status)
    sx_layout.addLayout(sx_hdr)

    dlg.toggle_searxng_enabled = ModernToggleSwitch(
        "Enable SearXNG web search, webpage reader, and Deep Research tools"
    )
    sx_layout.addWidget(dlg.toggle_searxng_enabled)

    sx_url_row: QHBoxLayout = QHBoxLayout()
    sx_url_row.setSpacing(8)
    dlg.edit_searxng_url = QLineEdit()
    dlg.edit_searxng_url.setPlaceholderText("Auto-discovered or manual URL, e.g. http://127.0.0.1:8080")
    sx_url_row.addWidget(dlg.edit_searxng_url, 1)

    dlg.btn_ping_searxng = QPushButton("Ping / Test")
    dlg.btn_ping_searxng.setObjectName("secondaryBtn")
    dlg.btn_ping_searxng.setCursor(Qt.CursorShape.PointingHandCursor)
    dlg.btn_ping_searxng.setToolTip("Test live connection, latency, and SearXNG /config response for this URL")
    dlg.btn_ping_searxng.clicked.connect(dlg._ping_searxng_now)
    sx_url_row.addWidget(dlg.btn_ping_searxng)

    btn_scan_searxng: QPushButton = QPushButton("Scan Localhost & LAN")
    btn_scan_searxng.setObjectName("secondaryBtn")
    btn_scan_searxng.setCursor(Qt.CursorShape.PointingHandCursor)
    btn_scan_searxng.clicked.connect(dlg._scan_searxng_now)
    sx_url_row.addWidget(btn_scan_searxng)
    sx_layout.addLayout(sx_url_row)

    sx_note: QLabel = QLabel(
        "Scans ports 8080, 8888, 8081, 8880, 8181 on localhost first, then LAN. "
        "Validates via /config before requesting approval in Prompt Overlay."
    )
    sx_note.setObjectName("hintLabel")
    sx_note.setWordWrap(True)
    sx_layout.addWidget(sx_note)
    layout.addWidget(searx_frame)

    # Section 5: Deep Research Behavior & Tuning Parameters
    dr_frame: QFrame = QFrame()
    dr_frame.setObjectName("deepResearchSettingsCard")
    dr_layout: QVBoxLayout = QVBoxLayout(dr_frame)
    dr_layout.setContentsMargins(6, 4, 6, 4)
    dr_layout.setSpacing(10)

    dr_title: QLabel = QLabel("Deep Research Tuning Parameters")
    dr_title.setObjectName("sectionAccentTitle")
    dr_layout.addWidget(dr_title)

    dr_desc: QLabel = QLabel(
        "Tune search depth, scraping budget, context size, temperature, and model strategy for iterative Deep Research."
    )
    dr_desc.setObjectName("hintLabel")
    dr_desc.setWordWrap(True)
    dr_layout.addWidget(dr_desc)

    dr_budget_hdr: QLabel = QLabel("Search & Scraping Budget")
    dr_budget_hdr.setObjectName("sectionSubHeader")
    dr_layout.addWidget(dr_budget_hdr)

    dr_row1: QHBoxLayout = QHBoxLayout()
    dr_row1.setSpacing(12)

    dr_iter_col: QVBoxLayout = QVBoxLayout()
    dr_iter_col.setSpacing(4)
    dr_iter_col.addWidget(QLabel("Max Search Rounds (1–8):"))
    dlg.spin_dr_max_iterations = QSpinBox()
    dlg.spin_dr_max_iterations.setRange(1, 8)
    dlg.spin_dr_max_iterations.setValue(3)
    dr_iter_col.addWidget(dlg.spin_dr_max_iterations)
    dr_row1.addLayout(dr_iter_col, 1)

    dr_q_col: QVBoxLayout = QVBoxLayout()
    dr_q_col.setSpacing(4)
    dr_q_col.addWidget(QLabel("Queries / Round (1–6):"))
    dlg.spin_dr_queries_per_round = QSpinBox()
    dlg.spin_dr_queries_per_round.setRange(1, 6)
    dlg.spin_dr_queries_per_round.setValue(3)
    dr_q_col.addWidget(dlg.spin_dr_queries_per_round)
    dr_row1.addLayout(dr_q_col, 1)

    dr_res_col: QVBoxLayout = QVBoxLayout()
    dr_res_col.setSpacing(4)
    dr_res_col.addWidget(QLabel("Results / Query (2–15):"))
    dlg.spin_dr_search_results = QSpinBox()
    dlg.spin_dr_search_results.setRange(2, 15)
    dlg.spin_dr_search_results.setValue(5)
    dr_res_col.addWidget(dlg.spin_dr_search_results)
    dr_row1.addLayout(dr_res_col, 1)
    dr_layout.addLayout(dr_row1)

    dr_row2: QHBoxLayout = QHBoxLayout()
    dr_row2.setSpacing(12)

    dr_urls_col: QVBoxLayout = QVBoxLayout()
    dr_urls_col.setSpacing(4)
    dr_urls_col.addWidget(QLabel("Webpages / Round (1–8):"))
    dlg.spin_dr_urls_per_round = QSpinBox()
    dlg.spin_dr_urls_per_round.setRange(1, 8)
    dlg.spin_dr_urls_per_round.setValue(3)
    dr_urls_col.addWidget(dlg.spin_dr_urls_per_round)
    dr_row2.addLayout(dr_urls_col, 1)

    dr_chars_col: QVBoxLayout = QVBoxLayout()
    dr_chars_col.setSpacing(4)
    dr_chars_col.addWidget(QLabel("Max Chars / Webpage:"))
    dlg.spin_dr_max_page_chars = QSpinBox()
    dlg.spin_dr_max_page_chars.setRange(1000, 25000)
    dlg.spin_dr_max_page_chars.setSingleStep(500)
    dlg.spin_dr_max_page_chars.setValue(7500)
    dr_chars_col.addWidget(dlg.spin_dr_max_page_chars)
    dr_row2.addLayout(dr_chars_col, 1)

    dr_timeout_col: QVBoxLayout = QVBoxLayout()
    dr_timeout_col.setSpacing(4)
    dr_timeout_col.addWidget(QLabel("Webpage Timeout (sec):"))
    dlg.spin_dr_page_timeout = QSpinBox()
    dlg.spin_dr_page_timeout.setRange(5, 60)
    dlg.spin_dr_page_timeout.setValue(15)
    dr_timeout_col.addWidget(dlg.spin_dr_page_timeout)
    dr_row2.addLayout(dr_timeout_col, 1)
    dr_layout.addLayout(dr_row2)

    dr_model_hdr: QLabel = QLabel("Model & Generation Strategy")
    dr_model_hdr.setObjectName("sectionSubHeader")
    dr_layout.addWidget(dr_model_hdr)

    dr_row3: QHBoxLayout = QHBoxLayout()
    dr_row3.setSpacing(12)

    dr_mode_col: QVBoxLayout = QVBoxLayout()
    dr_mode_col.setSpacing(4)
    dr_mode_col.addWidget(QLabel("Model Strategy:"))
    dlg.combo_dr_model_mode = QComboBox()
    dlg.combo_dr_model_mode.addItem("Main LLM for all stages", "main_llm")
    dlg.combo_dr_model_mode.addItem("SLM for planning/summary + Main LLM report", "slm_for_summary")
    dlg.combo_dr_model_mode.addItem("SLM for all stages (fastest)", "slm_only")
    dr_mode_col.addWidget(dlg.combo_dr_model_mode)
    dr_row3.addLayout(dr_mode_col, 2)

    dr_ctx_col: QVBoxLayout = QVBoxLayout()
    dr_ctx_col.setSpacing(4)
    dr_ctx_col.addWidget(QLabel("LLM Context Window (num_ctx):"))
    dlg.spin_dr_num_ctx = QSpinBox()
    dlg.spin_dr_num_ctx.setRange(2048, 32768)
    dlg.spin_dr_num_ctx.setSingleStep(1024)
    dlg.spin_dr_num_ctx.setValue(8192)
    dr_ctx_col.addWidget(dlg.spin_dr_num_ctx)
    dr_row3.addLayout(dr_ctx_col, 1)
    dr_layout.addLayout(dr_row3)

    dr_row4: QHBoxLayout = QHBoxLayout()
    dr_row4.setSpacing(12)

    dr_ptemp_col: QVBoxLayout = QVBoxLayout()
    dr_ptemp_col.setSpacing(4)
    dr_ptemp_col.addWidget(QLabel("Planner & Summarizer Temp (0.0–1.0):"))
    dlg.spin_dr_planner_temp = QDoubleSpinBox()
    dlg.spin_dr_planner_temp.setRange(0.0, 1.0)
    dlg.spin_dr_planner_temp.setSingleStep(0.05)
    dlg.spin_dr_planner_temp.setDecimals(2)
    dlg.spin_dr_planner_temp.setValue(0.10)
    dr_ptemp_col.addWidget(dlg.spin_dr_planner_temp)
    dr_row4.addLayout(dr_ptemp_col, 1)

    dr_rtemp_col: QVBoxLayout = QVBoxLayout()
    dr_rtemp_col.setSpacing(4)
    dr_rtemp_col.addWidget(QLabel("Final Report Temp (0.0–1.0):"))
    dlg.spin_dr_report_temp = QDoubleSpinBox()
    dlg.spin_dr_report_temp.setRange(0.0, 1.0)
    dlg.spin_dr_report_temp.setSingleStep(0.05)
    dlg.spin_dr_report_temp.setDecimals(2)
    dlg.spin_dr_report_temp.setValue(0.25)
    dr_rtemp_col.addWidget(dlg.spin_dr_report_temp)
    dr_row4.addLayout(dr_rtemp_col, 1)
    dr_layout.addLayout(dr_row4)

    layout.addWidget(dr_frame)
    layout.addStretch()

    scroll.setWidget(widget)
    return scroll