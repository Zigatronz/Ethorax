from __future__ import annotations
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from core.logger import logger
from core.memory import (
    get_all_memory_entries,
    match_memory_candidates,
)
from core.mesh.workers import MeshRpcWorker
from core.mesh.manager import mesh_manager
from core.settings import (
    get_configured_slm_model,
    get_configured_tool_filter_model,
    load_settings,
)
from core.theme import color_with_alpha, get_colors
from core.toolextractor import SLMFilterWorker, tool_extractor
from core.ui.widgets.controls import clear_layout, style_combobox_popup


class RightPaneCandidatesMixin():
    # Right Pane Tool Filtering & Memory Candidates preview panels and debounced routing

    def _format_routing_status_summary(self, settings: Optional[Dict[str, Any]] = None) -> str:
        active_settings: Dict[str, Any] = settings if settings is not None else load_settings()
        prune_n: int = max(1, int(active_settings.get("tool_prune_interval", 3) or 3))
        router_model: str = (
            get_configured_tool_filter_model(active_settings)
            or get_configured_slm_model(active_settings)
        )
        router_label: str = f"On-Submit SLM ({router_model})" if router_model else "Tier-0 Only"
        return f"Tier-0 + {router_label} · N={prune_n} Prune"

    def _build_right_pane(self) -> QWidget:
        # Constructs the Right Pane with a vertical resizable split for Tool Groups & Memory Candidates + Mesh control
        pane: QWidget = QWidget()
        pane.setObjectName("rightPane")
        layout: QVBoxLayout = QVBoxLayout(pane)
        layout.setContentsMargins(14, 16, 14, 14)
        layout.setSpacing(8)

        self.right_splitter: QSplitter = QSplitter(Qt.Orientation.Vertical, pane)
        self.right_splitter.setObjectName("rightPaneSplitter")
        self.right_splitter.setChildrenCollapsible(False)
        self.right_splitter.setHandleWidth(6)

        # Top Section: Tool Filtering Candidates (by Tool Group)
        tool_section: QWidget = QWidget()
        tool_section.setObjectName("rightSectionContainer")
        tool_section.setMinimumHeight(110)
        tool_sec_layout: QVBoxLayout = QVBoxLayout(tool_section)
        tool_sec_layout.setContentsMargins(0, 0, 0, 6)
        tool_sec_layout.setSpacing(6)

        header_row: QHBoxLayout = QHBoxLayout()
        header_lbl: QLabel = QLabel("Tool Filtering Candidates")
        header_lbl.setObjectName("paneHeaderLabel")
        header_row.addWidget(header_lbl)
        header_row.addStretch()

        self.lbl_tools_count: QLabel = QLabel("0/0")
        self.lbl_tools_count.setObjectName("paneAccentCount")
        header_row.addWidget(self.lbl_tools_count)
        tool_sec_layout.addLayout(header_row)

        self.lbl_slm_model_info: QLabel = QLabel(f"Tool Filter: {get_configured_tool_filter_model()}")
        self.lbl_slm_model_info.setObjectName("paneMonoMuted")
        tool_sec_layout.addWidget(self.lbl_slm_model_info)

        self.tools_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.tools_scroll)

        self.tools_widget: QWidget = QWidget()
        self.tools_widget.setObjectName("toolsWidget")
        self.tools_widget.setAutoFillBackground(False)
        self.tools_widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tools_layout: QVBoxLayout = QVBoxLayout(self.tools_widget)
        self.tools_layout.setContentsMargins(0, 0, 2, 0)
        self.tools_layout.setSpacing(4)

        self.tools_scroll.setWidget(self.tools_widget)
        tool_sec_layout.addWidget(self.tools_scroll, 1)

        # Tool Filtering Status Block
        tool_status_row: QHBoxLayout = QHBoxLayout()
        tool_status_row.setContentsMargins(0, 2, 0, 0)
        tool_status_row.setSpacing(6)
        self.slm_status_dot: QLabel = QLabel("●")
        tool_status_row.addWidget(self.slm_status_dot)
        self.lbl_slm_status: QLabel = QLabel("Tool Filtering: Ready")
        self.lbl_slm_status.setObjectName("paneStatusLabel")
        tool_status_row.addWidget(self.lbl_slm_status)
        tool_status_row.addStretch()
        tool_sec_layout.addLayout(tool_status_row)

        self.lbl_slm_keepalive: QLabel = QLabel(self._format_routing_status_summary())
        self.lbl_slm_keepalive.setObjectName("paneMonoMuted")
        tool_sec_layout.addWidget(self.lbl_slm_keepalive)

        self.right_splitter.addWidget(tool_section)

        # Bottom Section: Memory Candidates (mirrors Tool Filtering Candidates layout & status)
        mem_section: QWidget = QWidget()
        mem_section.setObjectName("rightSectionContainer")
        mem_section.setMinimumHeight(110)
        mem_sec_layout: QVBoxLayout = QVBoxLayout(mem_section)
        mem_sec_layout.setContentsMargins(0, 6, 0, 2)
        mem_sec_layout.setSpacing(6)

        mem_hdr_row: QHBoxLayout = QHBoxLayout()
        mem_hdr_row.setContentsMargins(0, 0, 0, 0)
        self.lbl_mem_candidates_title: QLabel = QLabel("Memory Candidates")
        self.lbl_mem_candidates_title.setObjectName("paneHeaderLabel")
        mem_hdr_row.addWidget(self.lbl_mem_candidates_title)
        mem_hdr_row.addStretch()
        self.lbl_mem_count: QLabel = QLabel("0/0")
        self.lbl_mem_count.setObjectName("paneAccentCount")
        mem_hdr_row.addWidget(self.lbl_mem_count)
        mem_sec_layout.addLayout(mem_hdr_row)

        self.lbl_mem_filter_info: QLabel = QLabel("Memory Filter: Dynamic Index")
        self.lbl_mem_filter_info.setObjectName("paneMonoMuted")
        mem_sec_layout.addWidget(self.lbl_mem_filter_info)

        self.mem_scroll: QScrollArea = QScrollArea()
        self._configure_transparent_scroll_area(self.mem_scroll)

        self.mem_container: QWidget = QWidget()
        self.mem_container.setObjectName("memContainer")
        self.mem_container.setAutoFillBackground(False)
        self.mem_layout: QVBoxLayout = QVBoxLayout(self.mem_container)
        self.mem_layout.setContentsMargins(0, 0, 2, 0)
        self.mem_layout.setSpacing(4)
        self.mem_layout.addStretch()

        self.mem_scroll.setWidget(self.mem_container)
        mem_sec_layout.addWidget(self.mem_scroll, 1)

        # Memory Filtering Status Block
        mem_status_row: QHBoxLayout = QHBoxLayout()
        mem_status_row.setContentsMargins(0, 2, 0, 0)
        mem_status_row.setSpacing(6)
        self.mem_status_dot: QLabel = QLabel("●")
        mem_status_row.addWidget(self.mem_status_dot)
        self.lbl_mem_status: QLabel = QLabel("Memory Filter: Ready")
        self.lbl_mem_status.setObjectName("paneStatusLabel")
        mem_status_row.addWidget(self.lbl_mem_status)
        mem_status_row.addStretch()
        mem_sec_layout.addLayout(mem_status_row)

        self.lbl_mem_substatus: QLabel = QLabel("Dynamic Memory Injection · Session Deduplicated")
        self.lbl_mem_substatus.setObjectName("paneMonoMuted")
        mem_sec_layout.addWidget(self.lbl_mem_substatus)

        self.right_splitter.addWidget(mem_section)
        self.right_splitter.setStretchFactor(0, 1)
        self.right_splitter.setStretchFactor(1, 1)
        self.right_splitter.splitterMoved.connect(self._on_splitter_moved)
        layout.addWidget(self.right_splitter, 1)

        mesh_divider: QFrame = QFrame()
        mesh_divider.setObjectName("sectionDivider")
        mesh_divider.setFrameShape(QFrame.Shape.HLine)
        mesh_divider.setFixedHeight(1)
        layout.addWidget(mesh_divider)

        self.mesh_ctrl_box: QFrame = QFrame()
        self.mesh_ctrl_box.setObjectName("meshControlBox")
        mesh_ctrl_layout: QVBoxLayout = QVBoxLayout(self.mesh_ctrl_box)
        mesh_ctrl_layout.setContentsMargins(10, 10, 10, 10)
        mesh_ctrl_layout.setSpacing(8)

        mesh_hdr_row: QHBoxLayout = QHBoxLayout()
        mesh_hdr_row.setContentsMargins(0, 0, 0, 0)
        mesh_hdr_row.setSpacing(8)

        self.lbl_machine_icon: QLabel = QLabel("🖥️")
        self.lbl_machine_icon.setFixedSize(28, 28)
        self.lbl_machine_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mesh_hdr_row.addWidget(self.lbl_machine_icon)

        machine_text_col: QVBoxLayout = QVBoxLayout()
        machine_text_col.setContentsMargins(0, 0, 0, 0)
        machine_text_col.setSpacing(1)

        self.lbl_machine_mode_tag: QLabel = QLabel("LOCAL MACHINE")
        machine_text_col.addWidget(self.lbl_machine_mode_tag)

        self.lbl_machine_status: QLabel = QLabel("● Local")
        self.lbl_machine_status.setWordWrap(True)
        machine_text_col.addWidget(self.lbl_machine_status)

        mesh_hdr_row.addLayout(machine_text_col, 1)

        btn_refresh_peers: QPushButton = QPushButton("↻")
        btn_refresh_peers.setObjectName("refreshPeersBtn")
        btn_refresh_peers.setFixedSize(26, 26)
        btn_refresh_peers.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_refresh_peers.setToolTip("Scan LAN & refresh paired Mesh machines")
        btn_refresh_peers.clicked.connect(self._on_refresh_mesh_peers_clicked)
        mesh_hdr_row.addWidget(btn_refresh_peers, 0, Qt.AlignmentFlag.AlignTop)
        mesh_ctrl_layout.addLayout(mesh_hdr_row)

        self.combo_target_machine: QComboBox = QComboBox()
        self.combo_target_machine.setCursor(Qt.CursorShape.PointingHandCursor)
        self.combo_target_machine.setToolTip("Select Local or a paired remote Ethorax machine to control")
        style_combobox_popup(self.combo_target_machine)
        self.combo_target_machine.currentIndexChanged.connect(self._on_target_machine_changed)
        mesh_ctrl_layout.addWidget(self.combo_target_machine)

        self.btn_card_back_local: QPushButton = QPushButton("↩ Return to Local Machine")
        self.btn_card_back_local.setObjectName("meshBackLocalBtn")
        self.btn_card_back_local.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_card_back_local.setVisible(False)
        self.btn_card_back_local.clicked.connect(self._switch_back_to_local)
        mesh_ctrl_layout.addWidget(self.btn_card_back_local)

        layout.addWidget(self.mesh_ctrl_box)

        return pane

    def _on_input_text_changed(self, text: str) -> None:
        # Debounces Tier-0 keyword/group preview using configured slm_debounce_ms (default 150ms)
        self.slm_debounce_timer.stop()
        clean_text: str = text.strip()
        if not clean_text:
            self._candidate_tool_names = []
            self._last_preview_tools = []
            self._memory_candidates = []
            self.lbl_slm_status.setText("Tool Filtering: Ready")
            self._set_slm_status_dot("success")
            self._update_tool_pills([])
            self._refresh_memory_candidates_ui()
            return

        settings: Dict[str, Any] = load_settings()
        debounce_ms: int = max(0, int(settings.get("slm_debounce_ms", 150)))
        if debounce_ms <= 0:
            self._run_tier0_preview(clean_text)
        else:
            self.slm_debounce_timer.start(debounce_ms)

    def _run_tier0_preview(self, clean_text: str) -> None:
        if not clean_text:
            return
        if self._is_remote_mode():
            self._trigger_slm_filter()
            rem_cands: List[Dict[str, Any]] = match_memory_candidates(
                clean_text,
                limit=6,
                entries_override=self._get_active_machine_memory_entries(),
            )
            self._memory_candidates = rem_cands
            self._refresh_memory_candidates_ui(rem_cands)
            return

        tier0: Dict[str, Any] = tool_extractor.evaluate_tier0_routing(clean_text)
        preview_tools: List[str] = list(tier0.get("expanded_tools", []))
        conf: str = str(tier0.get("confidence", "none"))
        self._candidate_tool_names = preview_tools

        if conf == "high":
            tool_to_group, _ = tool_extractor.get_tool_group_mappings()
            matched_groups: Set[str] = {tool_to_group.get(t, f"core:{t}") for t in preview_tools}
            grp_word: str = "group" if len(matched_groups) == 1 else "groups"
            self.lbl_slm_status.setText(f"Tier-0 Match ({len(matched_groups)} {grp_word})")
            self._set_slm_status_dot("success")
        elif conf == "ambiguous":
            self.lbl_slm_status.setText("Tier-0 Weak (SLM on Submit)")
            self._set_slm_status_dot("warning")
        else:
            self.lbl_slm_status.setText("Tier-0 Direct Chat")
            self._set_slm_status_dot("accent")

        if preview_tools != self._last_preview_tools:
            self._last_preview_tools = list(preview_tools)
            self._update_tool_pills(preview_tools)

        mem_cands: List[Dict[str, Any]] = match_memory_candidates(
            clean_text,
            limit=6,
            entries_override=self._get_active_machine_memory_entries(),
        )
        self._memory_candidates = mem_cands
        self._refresh_memory_candidates_ui(mem_cands)

    def _on_debounce_timer_timeout(self) -> None:
        clean_text: str = self.input_field.text().strip()
        if not clean_text:
            self._candidate_tool_names = []
            self._last_preview_tools = []
            self._memory_candidates = []
            self._update_tool_pills([])
            self._refresh_memory_candidates_ui([])
            return
        self._run_tier0_preview(clean_text)

    def _trigger_slm_filter(self) -> None:
        # Initiates background speculative tool filtering on Local OR Remote machine
        prompt_text: str = self.input_field.text().strip()
        if not prompt_text:
            self._update_tool_pills([])
            return

        if self._is_remote_mode():
            self.lbl_slm_status.setText(f"Tool Filtering ({self._target_machine_name}): Filtering...")
            self._set_slm_status_dot("accent")
            r_worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "slm_filter",
                {"prompt": prompt_text},
                timeout=12.0,
                parent=None,
            )
            self._register_worker(r_worker)
            self._current_remote_slm_worker = r_worker

            def _on_remote_slm(ok: bool, resp: Dict[str, Any], _err: str) -> None:
                if not self._is_remote_mode():
                    return
                matched: List[str] = list(resp.get("matched_tools", [])) if ok else []
                self._candidate_tool_names = matched
                self.lbl_slm_status.setText("Tool Filtering: Ready (Remote)")
                self._set_slm_status_dot("accent")
                self._update_tool_pills(matched)

            r_worker.rpc_completed.connect(_on_remote_slm)
            r_worker.start()
            return

        summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
        settings: Dict[str, Any] = load_settings()

        if self._current_slm_worker is not None and self._is_worker_running(self._current_slm_worker):
            try:
                self._current_slm_worker.abort()
                self._current_slm_worker.filter_completed.disconnect(self._on_slm_filter_completed)
                self._current_slm_worker.filter_failed.disconnect(self._on_slm_filter_failed)
            except (RuntimeError, TypeError) as exc:
                logger.debug(f"Tool filter signal already disconnected: {exc}")
        self._current_slm_worker = None

        self.lbl_slm_status.setText("Tool Filtering: Filtering...")
        self._set_slm_status_dot("warning")

        worker: SLMFilterWorker = SLMFilterWorker(
            prompt=prompt_text,
            tool_summaries=summaries,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=get_configured_tool_filter_model(settings),
            parent=None,
        )
        self._register_worker(worker)
        self._current_slm_worker = worker
        worker.filter_completed.connect(self._on_slm_filter_completed)
        worker.filter_failed.connect(self._on_slm_filter_failed)
        worker.start()

    def _on_slm_filter_completed(self, prompt_snapshot: str, tool_names: List[str]) -> None:
        # Handles (prompt_snapshot, selected_tool_names) from the speculative Tool Filtering worker
        if self._user_stop_requested:
            return
        self.lbl_slm_status.setText("Tool Filtering: Ready")
        self._set_slm_status_dot("success")

        clean_tools: List[str] = (
            [str(t).strip() for t in tool_names if str(t).strip()]
            if isinstance(tool_names, (list, tuple, set))
            else []
        )
        current_input: str = self.input_field.text().strip()
        if current_input:
            if not prompt_snapshot.strip() or prompt_snapshot.strip() == current_input:
                self._candidate_tool_names = list(clean_tools)
                self._update_tool_pills(clean_tools)
        else:
            self._candidate_tool_names = []
            self._update_tool_pills([])

        if self._pending_user_prompt is not None:
            prompt: str = self._pending_user_prompt
            self._pending_user_prompt = None
            self._execute_main_llm_with_filtered_tools(prompt, clean_tools)

    def _on_slm_filter_failed(self, error_msg: str) -> None:
        # Recovers cleanly when speculative Tool Filtering fails or times out
        if self._user_stop_requested:
            return
        logger.warning(f"SLM tool filtering failed: {error_msg}")
        self.lbl_slm_status.setText("Tool Filtering: Ready")
        self._set_slm_status_dot("warning")

        if self._pending_user_prompt is not None:
            prompt: str = self._pending_user_prompt
            self._pending_user_prompt = None
            self._execute_main_llm_with_filtered_tools(prompt, [])

    def _get_active_machine_memory_entries(self) -> List[Dict[str, Any]]:
        if self._is_remote_mode() and self._remote_state is not None:
            return list(self._remote_state.get("memories", []) or [])
        return get_all_memory_entries()

    def _refresh_memory_candidates_ui(self, candidates: Optional[List[Dict[str, Any]]] = None) -> None:
        if not hasattr(self, "mem_layout"):
            return
        all_entries: List[Dict[str, Any]] = self._get_active_machine_memory_entries()
        is_querying: bool = bool(self.input_field.text().strip()) if hasattr(self, "input_field") else False

        matched_ids: Set[str] = set()
        if candidates is not None:
            for c in candidates:
                c_id = str(c.get("_mem_id") or c.get("id") or "").strip()
                if c_id:
                    matched_ids.add(c_id)
        elif self._memory_candidates:
            for c in self._memory_candidates:
                c_id = str(c.get("_mem_id") or c.get("id") or "").strip()
                if c_id:
                    matched_ids.add(c_id)

        items: List[Dict[str, Any]] = []
        for idx, mem in enumerate(all_entries):
            mid: str = str(mem.get("_mem_id") or mem.get("id") or f"mem_{idx}").strip()
            tier1_title: str = str(
                mem.get("summary")
                or mem.get("_mem_title")
                or mem.get("title")
                or "Untitled Memory"
            ).strip()
            body: str = str(mem.get("_mem_content") or mem.get("content") or "").strip()
            tags_list: List[str] = [str(t).strip() for t in list(mem.get("tags", []) or []) if str(t).strip()]
            desc_text: str = body if body and body != tier1_title else (", ".join(f"#{t}" for t in tags_list) or tier1_title)

            item_copy: Dict[str, Any] = dict(mem)
            item_copy["_mem_id"] = mid
            item_copy["_mem_title"] = tier1_title
            item_copy["_mem_content"] = desc_text
            item_copy["_mem_sig"] = str(mem.get("_mem_sig", ""))
            items.append(item_copy)

        # Sort injected first, then matched candidates, then passive/idle memories (matching tool list order)
        def _sort_key(m: Dict[str, Any]) -> Tuple[int, str]:
            m_id = str(m.get("_mem_id", ""))
            m_sig = str(m.get("_mem_sig", ""))
            is_inj = bool(m_id and m_id in self._session_injected_memories and (not m_sig or self._session_injected_memories.get(m_id) == m_sig))
            is_cand = m_id in matched_ids
            rank = 0 if (is_inj or is_cand) else 1
            return (rank, str(m.get("_mem_title", "")).lower())

        items.sort(key=_sort_key)

        c: Dict[str, str] = get_colors()
        passive_pill_bg: str = color_with_alpha(c["bg_card"], 0.72)

        self.mem_container.setUpdatesEnabled(False)
        try:
            clear_layout(self.mem_layout)

            active_mem_count: int = 0
            for item in items:
                mid = str(item.get("_mem_id", ""))
                sig = str(item.get("_mem_sig", ""))
                is_injected: bool = bool(
                    mid
                    and mid in self._session_injected_memories
                    and (not sig or self._session_injected_memories.get(mid) == sig)
                )
                is_candidate: bool = is_querying and (mid in matched_ids)
                is_highlighted: bool = is_injected or is_candidate
                if is_highlighted:
                    active_mem_count += 1

                title_text: str = str(item.get("_mem_title", "Memory")).strip()
                desc_text = str(item.get("_mem_content", "")).strip()

                pill_card: QFrame = QFrame(self.mem_container)
                pill_card.setObjectName("memPillCard")
                pill_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                pill_card.setToolTip(f"{title_text}: {desc_text}")

                if is_highlighted:
                    pill_card.setStyleSheet(
                        f"QFrame#memPillCard {{ background-color: {c['accent_muted']}; "
                        f"border: 1px solid {c['accent']}; border-radius: 6px; }}"
                    )
                else:
                    pill_card.setStyleSheet(
                        f"QFrame#memPillCard {{ background-color: {passive_pill_bg}; "
                        f"border: 1px solid {c['border_subtle']}; border-radius: 6px; }}"
                    )

                p_layout: QVBoxLayout = QVBoxLayout(pill_card)
                p_layout.setContentsMargins(7, 4, 7, 4)
                p_layout.setSpacing(2)

                title_row: QHBoxLayout = QHBoxLayout()
                title_row.setContentsMargins(0, 0, 0, 0)
                title_row.setSpacing(4)

                name_lbl: QLabel = QLabel(title_text, pill_card)
                name_lbl.setMinimumWidth(0)
                name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                if is_highlighted:
                    name_lbl.setStyleSheet(
                        f"color: {c['accent_bright']}; font-weight: 700; font-size: 11px; background: transparent; border: none;"
                    )
                else:
                    name_lbl.setStyleSheet(
                        f"color: {c['text_secondary']}; font-weight: 600; font-size: 11px; background: transparent; border: none;"
                    )
                title_row.addWidget(name_lbl, 1)

                if is_candidate:
                    badge_text: str = "ACTIVE"
                elif is_injected:
                    badge_text = "INJECTED"
                else:
                    badge_text = "PASSIVE" if not is_querying else "IDLE"

                badge_lbl: QLabel = QLabel(badge_text, pill_card)
                badge_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                if is_highlighted:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['primary']}; color: {c['on_primary']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; font-weight: 700; border: none;"
                    )
                else:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['bg_elevated']}; color: {c['text_muted']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; border: none;"
                    )
                title_row.addWidget(badge_lbl)
                p_layout.addLayout(title_row)

                if desc_text:
                    compact_desc: str = desc_text if len(desc_text) <= 44 else desc_text[:41] + "..."
                    desc_lbl: QLabel = QLabel(compact_desc, pill_card)
                    desc_lbl.setWordWrap(True)
                    desc_lbl.setMinimumWidth(0)
                    desc_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    desc_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 9px; background: transparent; border: none;")
                    p_layout.addWidget(desc_lbl)

                self.mem_layout.addWidget(pill_card)

            self.mem_layout.addStretch()
        finally:
            self.mem_container.setUpdatesEnabled(True)

        total_shown: int = len(items)
        self.lbl_mem_count.setText(f"{active_mem_count}/{total_shown} active")
        if hasattr(self, "lbl_mem_status") and hasattr(self, "mem_status_dot"):
            scope_prefix: str = f"Memory Filter ({self._target_machine_name})" if self._is_remote_mode() else "Memory Filter"
            if is_querying:
                if matched_ids:
                    self.lbl_mem_status.setText(f"{scope_prefix}: {len(matched_ids)} matched")
                    self._set_mem_status_dot("success")
                else:
                    self.lbl_mem_status.setText(f"{scope_prefix}: No match")
                    self._set_mem_status_dot("text_muted")
            elif active_mem_count > 0:
                self.lbl_mem_status.setText(f"{scope_prefix}: {active_mem_count} injected")
                self._set_mem_status_dot("success")
            else:
                self.lbl_mem_status.setText(f"{scope_prefix}: Ready")
                self._set_mem_status_dot("accent")

    @staticmethod
    def _format_tool_group_label(group_id: str) -> str:
        raw: str = str(group_id or "").strip()
        for prefix in ("ext:", "core:"):
            if raw.startswith(prefix):
                raw = raw[len(prefix):]
                break
        cleaned: str = raw.replace("_", " ").replace("-", " ").strip()
        return cleaned.title() if cleaned else str(group_id or "Group")

    def _update_tool_pills(self, active_tool_names: List[str]) -> None:
        # Renders compact tool-group cards in the Right Pane (tools activate by group)
        was_visible: bool = self.isVisible()
        self._tools_dirty = False

        self.tools_widget.setUpdatesEnabled(False)
        if was_visible:
            self.tools_widget.hide()
        try:
            clear_layout(self.tools_layout)

            grouped_entries: List[Dict[str, Any]] = []
            if self._is_remote_mode() and self._remote_state is not None:
                remote_tools: List[Dict[str, Any]] = list(self._remote_state.get("tools", []))
                remote_map: Dict[str, List[Dict[str, str]]] = {}
                remote_order: List[str] = []
                for t in remote_tools:
                    t_name: str = str(t.get("name", "")).strip()
                    if not t_name:
                        continue
                    gid: str = str(t.get("group", "")).strip() or t_name
                    if gid not in remote_map:
                        remote_map[gid] = []
                        remote_order.append(gid)
                    remote_map[gid].append({
                        "name": t_name,
                        "description": str(t.get("description", "")).strip(),
                    })
                grouped_entries = [{"group": gid, "tools": remote_map[gid]} for gid in remote_order]
            else:
                grouped_entries = tool_extractor.get_all_grouped_summaries()

            is_querying: bool = bool(self.input_field.text().strip())
            persisted_set: Set[str] = (
                set(tool_extractor.expand_tool_groups(self._session_active_tools))
                if not self._is_remote_mode()
                else set()
            )
            candidate_set: Set[str] = (
                set(tool_extractor.expand_tool_groups(active_tool_names))
                if (is_querying and not self._is_remote_mode())
                else (set(active_tool_names) if is_querying else set())
            )
            active_set: Set[str] = persisted_set | candidate_set

            c: Dict[str, str] = get_colors()
            passive_pill_bg: str = color_with_alpha(c["bg_card"], 0.72)

            if not grouped_entries:
                self.lbl_tools_count.setText("0/0 active")
                no_lbl: QLabel = QLabel("No extensions or tools currently enabled.", self.tools_widget)
                no_lbl.setWordWrap(True)
                no_lbl.setStyleSheet(
                    f"color: {c['text_muted']}; font-size: 11px; font-style: italic; padding: 6px; background: transparent; border: none;"
                )
                self.tools_layout.addWidget(no_lbl)
                self.tools_layout.addStretch()
                return

            prepared_groups: List[Dict[str, Any]] = []
            active_group_count: int = 0
            for g_entry in grouped_entries:
                gid = str(g_entry.get("group", "")).strip()
                members: List[Dict[str, str]] = list(g_entry.get("tools", []) or [])
                member_names: List[str] = [str(m.get("name", "")).strip() for m in members if str(m.get("name", "")).strip()]
                if not member_names:
                    continue
                is_candidate_grp: bool = any(m in candidate_set for m in member_names)
                is_persisted_grp: bool = any(m in persisted_set for m in member_names)
                is_active_grp: bool = is_candidate_grp or is_persisted_grp
                if is_active_grp:
                    active_group_count += 1
                label: str = self._format_tool_group_label(gid)
                prepared_groups.append({
                    "group": gid,
                    "label": label,
                    "members": members,
                    "member_names": member_names,
                    "is_candidate": is_candidate_grp,
                    "is_persisted": is_persisted_grp,
                    "is_active": is_active_grp,
                })

            self.lbl_tools_count.setText(f"{active_group_count}/{len(prepared_groups)} active")

            prepared_groups.sort(
                key=lambda g: (
                    0 if g["is_active"] else 1,
                    1 if str(g["group"]).startswith("ext:") else 0,
                    str(g["label"]).lower(),
                ),
            )

            for grp in prepared_groups:
                label = str(grp["label"])
                gid = str(grp["group"])
                members = list(grp["members"])
                member_names = list(grp["member_names"])
                is_active = bool(grp["is_active"])
                tool_cnt: int = len(member_names)

                tooltip_lines: List[str] = [f"{label} ({gid} · {tool_cnt} {'tool' if tool_cnt == 1 else 'tools'})"]
                for m in members[:14]:
                    m_desc: str = str(m.get("description", "")).strip()
                    tooltip_lines.append(f"• {m['name']}: {m_desc}" if m_desc else f"• {m['name']}")
                if len(members) > 14:
                    tooltip_lines.append(f"... +{len(members) - 14} more")

                pill_card: QFrame = QFrame(self.tools_widget)
                pill_card.setObjectName("toolPillCard")
                pill_card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                pill_card.setToolTip("\n".join(tooltip_lines))

                if is_active:
                    pill_card.setStyleSheet(
                        f"QFrame#toolPillCard {{ background-color: {c['accent_muted']}; "
                        f"border: 1px solid {c['accent']}; border-radius: 6px; }}"
                    )
                else:
                    pill_card.setStyleSheet(
                        f"QFrame#toolPillCard {{ background-color: {passive_pill_bg}; "
                        f"border: 1px solid {c['border_subtle']}; border-radius: 6px; }}"
                    )

                p_layout: QVBoxLayout = QVBoxLayout(pill_card)
                p_layout.setContentsMargins(7, 4, 7, 4)
                p_layout.setSpacing(2)

                title_row: QHBoxLayout = QHBoxLayout()
                title_row.setContentsMargins(0, 0, 0, 0)
                title_row.setSpacing(4)

                name_lbl: QLabel = QLabel(label, pill_card)
                name_lbl.setMinimumWidth(0)
                name_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                if is_active:
                    name_lbl.setStyleSheet(
                        f"color: {c['accent_bright']}; font-weight: 700; font-size: 11px; background: transparent; border: none;"
                    )
                else:
                    name_lbl.setStyleSheet(
                        f"color: {c['text_secondary']}; font-weight: 600; font-size: 11px; background: transparent; border: none;"
                    )
                title_row.addWidget(name_lbl, 1)

                if grp["is_candidate"]:
                    badge_text: str = "ACTIVE"
                elif grp["is_persisted"]:
                    badge_text = "PERSISTED"
                else:
                    badge_text = "PASSIVE" if not is_querying else "IDLE"
                badge_lbl: QLabel = QLabel(badge_text, pill_card)
                badge_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                if is_active:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['primary']}; color: {c['on_primary']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; font-weight: 700; border: none;"
                    )
                else:
                    badge_lbl.setStyleSheet(
                        f"background-color: {c['bg_elevated']}; color: {c['text_muted']}; border-radius: 3px; "
                        "padding: 1px 4px; font-size: 8px; border: none;"
                    )
                title_row.addWidget(badge_lbl)
                p_layout.addLayout(title_row)

                if tool_cnt == 1 and members[0].get("description"):
                    raw_sub: str = str(members[0]["description"]).strip()
                    sub_text: str = raw_sub if len(raw_sub) <= 46 else raw_sub[:43] + "..."
                else:
                    preview_names: str = ", ".join(member_names[:3])
                    if tool_cnt > 3:
                        preview_names += f", +{tool_cnt - 3}"
                    sub_text = f"{tool_cnt} {'tool' if tool_cnt == 1 else 'tools'} · {preview_names}"

                desc_lbl: QLabel = QLabel(sub_text, pill_card)
                desc_lbl.setWordWrap(True)
                desc_lbl.setMinimumWidth(0)
                desc_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                desc_lbl.setStyleSheet(f"color: {c['text_muted']}; font-size: 9px; background: transparent; border: none;")
                p_layout.addWidget(desc_lbl)

                self.tools_layout.addWidget(pill_card)

            self.tools_layout.addStretch()
        finally:
            if was_visible:
                self.tools_widget.show()
            self.tools_widget.setUpdatesEnabled(True)
