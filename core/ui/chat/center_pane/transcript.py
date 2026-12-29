from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, TYPE_CHECKING, cast
if TYPE_CHECKING:
    from PySide6.QtCore import QThread, QTimer
    from PySide6.QtWidgets import QScrollArea
    from core.ui.chat.input_bar import ChatPromptInput
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from core.chat import (
    chat_session_manager,
    download_remote_image_to_attachments,
    fix_mermaid_blocks,
    resolve_ethorax_path,
)
from core.llm.ollama_workers import resolve_vram_aware_num_ctx
from core.memory import (
    MemoryExtractWorker,
    should_attempt_memory_extraction,
)
from core.notification import notification_manager
from core.settings import (
    get_configured_main_model,
    get_os_username,
    load_settings,
)
from core.toolextractor import tool_extractor
from core.ui.chat.clarification_form import ClarificationFormCard
from core.ui.chat.input_bar import ActiveToolsBar
from core.ui.chat.media_preview import ClickableImageLabel, ImagePreviewDialog
from core.ui.chat.steps_card import AIStepsCard
from core.ui.widgets.controls import clear_layout
from core.ui.widgets.markdown import extract_markdown_image_urls
from core.ui.widgets.markdown_bubble import MarkdownBubbleView
from core.ui.widgets.message_card import CollapsibleMessageCard


class CenterPaneTranscriptMixin():

    if TYPE_CHECKING:
        _active_ai_steps_card: Optional[AIStepsCard]
        _active_clarification_card: Optional[ClarificationFormCard]
        _active_request_model: str
        _active_request_session_id: str
        _active_tools_bar: Optional[ActiveToolsBar]
        _candidate_tool_names: List[str]
        _current_mem_extract_worker: Optional[MemoryExtractWorker]
        _is_processing: bool
        _last_eval_tokens: int
        _last_max_ctx: int
        _last_prompt_tokens: int
        _latest_user_widget: Optional[QWidget]
        _pending_clarification_ctx: Optional[Dict[str, Any]]
        _remote_state: Optional[Dict[str, Any]]
        _scroll_settle_timer: QTimer
        _scroll_timer: QTimer
        _session_active_tools: List[str]
        _session_injected_memories: Dict[str, str]
        _turn_collected_image_paths: List[str]
        _user_stop_requested: bool

        _assistant_bubbles: List[MarkdownBubbleView]
        _user_bubbles: List[Tuple[QWidget, QLabel]]
        _inline_status_widget: Optional[QFrame]
        _streaming_bubble: Optional[MarkdownBubbleView]
        _streaming_wrapper: Optional[QWidget]
        _streaming_text_buffer: str

        center_pane: QWidget
        input_field: ChatPromptInput
        lbl_session_title: QLabel
        transcript_layout: QVBoxLayout
        transcript_scroll: QScrollArea

        def _is_remote_mode(self) -> bool: ...
        def _is_viewing_request_session(self) -> bool: ...

        def _load_target_session_without_switching_view(
            self, target_session_id: str
        ) -> Dict[str, Any]: ...

        def _mount_clarification_card(
            self, form_args: Dict[str, Any]
        ) -> None: ...

        def _refresh_memory_candidates_ui(self) -> None: ...
        def _refresh_session_list(self) -> None: ...
        def _register_worker(self, worker: QThread) -> None: ...
        def _resolve_active_display_model(self) -> str: ...

        def _sync_web_search_mode_from_session(
            self, session_data: Dict[str, Any]
        ) -> None: ...

        def _update_tool_pills(
            self, active_tool_names: List[str]
        ) -> None: ...
    # Center Pane transcript rendering, bubble reflow, streaming, and memory/steps cards

    def _get_transcript_usable_width(self) -> int:
        if hasattr(self, "transcript_scroll") and self.transcript_scroll.viewport() is not None:
            vp_w: int = int(self.transcript_scroll.viewport().width())
            if vp_w > 60:
                return max(220, vp_w - 16)
        pane_w: int = int(self.center_pane.width()) if hasattr(self, "center_pane") else 640
        return max(220, pane_w - 56)

    def _compute_assistant_bubble_max_width(self) -> int:
        # Computes responsive Markdown bubble max-width fitted strictly inside the transcript viewport
        usable_w: int = self._get_transcript_usable_width()
        return max(200, int(usable_w * 0.94))

    def _compute_user_bubble_max_width(self) -> int:
        # Computes responsive user bubble max-width fitted strictly inside the transcript viewport
        usable_w: int = self._get_transcript_usable_width()
        return max(180, int(usable_w * 0.82))

    def _reflow_transcript_bubbles(self) -> None:
        # Dynamically updates all existing user and assistant bubbles when the chat window is resized
        a_max: int = self._compute_assistant_bubble_max_width()
        u_max: int = self._compute_user_bubble_max_width()

        alive_assistant: List[MarkdownBubbleView] = []
        for md_b in self._assistant_bubbles:
            try:
                md_b.set_max_bubble_width(a_max)
                alive_assistant.append(md_b)
            except RuntimeError:
                continue
        self._assistant_bubbles = alive_assistant

        alive_user: List[Tuple[QWidget, QLabel]] = []
        for wrapper, lbl in self._user_bubbles:
            try:
                wrapper.setMaximumWidth(u_max)
                lbl.setMaximumWidth(u_max)
                lbl.adjustSize()
                lbl.updateGeometry()
                wrapper.adjustSize()
                wrapper.updateGeometry()
                alive_user.append((wrapper, lbl))
            except RuntimeError:
                continue
        self._user_bubbles = alive_user

    @staticmethod
    def _format_duration_label(duration_sec: float) -> str:
        # Formats elapsed generation seconds into compact human text (e.g. 'took 4.2s' or 'took 1m 23s')
        secs: float = max(0.0, float(duration_sec))
        if secs < 60.0:
            return f"took {secs:.1f}s"
        total_int: int = int(round(secs))
        mins: int = total_int // 60
        rem_s: int = total_int % 60
        if mins < 60:
            return f"took {mins}m {rem_s}s"
        hrs: int = mins // 60
        rem_m: int = mins % 60
        return f"took {hrs}h {rem_m}m {rem_s}s"

    @classmethod
    def _format_assistant_meta_label(
        cls,
        duration_sec: Optional[float] = None,
        prompt_tokens: Optional[int] = None,
        max_ctx: Optional[int] = None,
    ) -> str:
        # Formats combined response time + token usage footer (e.g. 'took 42s | 4,525 / 8,192 tokens (55%)')
        parts: List[str] = []
        if duration_sec is not None and duration_sec > 0.0:
            parts.append(cls._format_duration_label(duration_sec))
        if prompt_tokens is not None and prompt_tokens > 0:
            used: int = int(prompt_tokens)
            safe_max: int = int(max_ctx or 0)
            if safe_max > 0:
                pct: int = min(999, int(round((used / safe_max) * 100.0)))
                parts.append(f"{used:,} / {safe_max:,} tokens ({pct}%)")
            else:
                parts.append(f"{used:,} tokens")
        return " | ".join(parts)

    def _on_llm_token_usage_updated(self, prompt_tokens: int, eval_tokens: int, max_ctx: int) -> None:
        safe_max: int = max(1, int(max_ctx or 0))
        self._last_prompt_tokens = max(0, int(prompt_tokens or 0))
        self._last_eval_tokens = max(0, int(eval_tokens or 0))
        self._last_max_ctx = safe_max
        if not self._is_remote_mode() and self._active_request_session_id:
            target_session = self._load_target_session_without_switching_view(self._active_request_session_id)
            target_session["last_prompt_tokens"] = self._last_prompt_tokens
            target_session["last_max_ctx"] = self._last_max_ctx
            chat_session_manager.save_session(target_session)

    def _render_transcript(self, session_data: Dict[str, Any]) -> None:
        # Recursively clears previous widgets and renders clean messages in the Center Pane
        self.lbl_session_title.setText(session_data.get("title", "Conversation"))
        self._last_prompt_tokens = int(session_data.get("last_prompt_tokens", 0) or 0)
        self._last_max_ctx = int(session_data.get("last_max_ctx", 0) or 0) or resolve_vram_aware_num_ctx()
        self._inline_status_widget = None
        self._active_ai_steps_card = None
        self._active_tools_bar = None
        self._active_clarification_card = None
        self._latest_user_widget = None
        self._assistant_bubbles.clear()
        self._user_bubbles.clear()
        self._streaming_bubble = None
        self._streaming_wrapper = None
        if not self._is_processing:
            self._streaming_text_buffer = ""

        clear_layout(self.transcript_layout)
        self.transcript_layout.addStretch()

        session_default_model: str = str(session_data.get("model", ""))
        messages: List[Dict[str, Any]] = session_data.get("messages", [])

        covered_tool_indices: Set[int] = set()
        for idx, msg in enumerate(messages):
            if msg.get("role") == "assistant" and msg.get("ai_steps"):
                back_i: int = idx - 1
                while back_i >= 0 and messages[back_i].get("role") in ("tool", "assistant"):
                    if messages[back_i].get("role") == "tool":
                        covered_tool_indices.add(back_i)
                    elif messages[back_i].get("role") == "assistant" and not str(messages[back_i].get("content", "")).strip():
                        back_i -= 1
                        continue
                    else:
                        break
                    back_i -= 1

        for idx, msg in enumerate(messages):
            role: str = str(msg.get("role", ""))
            content: str = str(msg.get("content", ""))
            tool_name: str = str(msg.get("name", ""))
            msg_model: str = str(msg.get("model", session_default_model))
            msg_image_paths: List[str] = list(msg.get("image_paths", []) or [])
            msg_pdf_paths: List[str] = list(msg.get("pdf_paths", []) or [])
            msg_code_paths: List[str] = list(msg.get("code_paths", []) or [])
            msg_ai_steps: List[Dict[str, str]] = list(msg.get("ai_steps", []) or [])

            if role == "assistant" and not content.strip() and msg.get("tool_calls"):
                continue
            if role == "tool" and (idx in covered_tool_indices or tool_name in ("save_memory", "ask_user_clarification")):
                continue

            if role == "assistant" and msg_ai_steps:
                tail_offset: int = 2 if self._inline_status_widget is not None else 1
                insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
                steps_card: AIStepsCard = AIStepsCard(
                    steps=msg_ai_steps,
                    working=False,
                    initially_expanded=False,
                )
                self.transcript_layout.insertWidget(insert_idx, steps_card)

            if role == "memory_injection":
                self._append_collapsed_memory_card(
                    titles=list(msg.get("titles", []) or []),
                    formatted_block=content,
                    persist=False,
                )
                continue

            if role == "memory_saved":
                saved_title: str = str(msg.get("title") or f"Memory Saved: {msg.get('summary', 'Memory')}").strip()
                self._append_saved_memory_feedback_card(
                    title=saved_title,
                    formatted_block=content,
                )
                continue

            if role == "clarification_form":
                tail_offset = 2 if self._inline_status_widget is not None else 1
                insert_idx = max(0, self.transcript_layout.count() - tail_offset)
                locked_card: ClarificationFormCard = ClarificationFormCard(
                    form_spec=dict(msg.get("spec") or {}),
                    initial_state=str(msg.get("state") or "submitted"),
                    initial_answers=dict(msg.get("answers") or {}),
                )
                self.transcript_layout.insertWidget(insert_idx, locked_card)
                continue

            if role in ("user", "assistant", "system", "tool"):
                raw_dur: Any = msg.get("duration_sec")
                msg_dur: Optional[float] = float(raw_dur) if isinstance(raw_dur, (int, float)) else None
                raw_ptok: Any = msg.get("prompt_tokens")
                msg_ptok: Optional[int] = int(raw_ptok) if isinstance(raw_ptok, (int, float)) and raw_ptok > 0 else None
                raw_mctx: Any = msg.get("max_ctx")
                msg_mctx: Optional[int] = int(raw_mctx) if isinstance(raw_mctx, (int, float)) and raw_mctx > 0 else None
                self._add_message_bubble(
                    role,
                    content,
                    tool_name=tool_name,
                    model_name=msg_model,
                    image_paths=msg_image_paths,
                    pdf_paths=msg_pdf_paths,
                    code_paths=msg_code_paths,
                    msg_index=idx,
                    duration_sec=msg_dur,
                    prompt_tokens=msg_ptok,
                    max_ctx=msg_mctx,
                )

            if role == "user" and "active_tools" in msg:
                saved_tools: List[str] = [str(t) for t in (msg.get("active_tools") or [])]
                self._insert_active_tools_bar(saved_tools)

        if (
            self._pending_clarification_ctx is not None
            and str(self._pending_clarification_ctx.get("session_id", "")) == str(session_data.get("id", ""))
        ):
            self._mount_clarification_card(dict(self._pending_clarification_ctx.get("arguments") or {}))

        self._scroll_transcript_to_bottom()

    def _apply_scroll_to_bottom(self) -> None:
        vbar = self.transcript_scroll.verticalScrollBar()
        vbar.setValue(vbar.maximum())

    def _should_auto_scroll(self, force: bool = False) -> bool:
        if force:
            return True
        vbar = self.transcript_scroll.verticalScrollBar()
        if vbar.maximum() <= vbar.minimum():
            return True
        # Sensitive near-bottom check so normal reading near the end always follows new replies
        if (vbar.maximum() - vbar.value()) <= 280:
            return True
        # Scroll if the latest user prompt is visible on viewport, above viewport, or just entering below
        latest_user: Optional[QWidget] = self._latest_user_widget
        if latest_user is not None:
            try:
                if latest_user.isVisible():
                    viewport: QWidget = self.transcript_scroll.viewport()
                    top_in_vp: int = latest_user.mapTo(viewport, QPoint(0, 0)).y()
                    if top_in_vp <= (viewport.height() + 120):
                        return True
            except RuntimeError:
                self._latest_user_widget = None
        return False

    def _scroll_transcript_to_bottom(self, force: bool = False) -> None:
        # Auto-scrolls to latest message with a fast initial pass and a layout-settle pass
        if not self._should_auto_scroll(force=force):
            return
        self._apply_scroll_to_bottom()
        self._scroll_timer.start()
        self._scroll_settle_timer.start()

    def _insert_active_tools_bar(self, tool_names: List[str]) -> ActiveToolsBar:
        # Inserts a default-collapsed horizontal ActiveToolsBar right below the user message
        from core.tool_registry import filter_visible_tool_names

        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
        bar: ActiveToolsBar = ActiveToolsBar(filter_visible_tool_names(tool_names))
        self.transcript_layout.insertWidget(insert_idx, bar)
        self._scroll_transcript_to_bottom()
        return bar

    def _ensure_active_ai_steps_card(self, title: str = "", detail: str = "") -> Optional[AIStepsCard]:
        # Creates or appends to the live auto-expanded AIStepsCard for the current AI turn
        if not self._is_viewing_request_session():
            return None
        if self._active_ai_steps_card is None:
            tail_offset: int = 2 if self._inline_status_widget is not None else 1
            insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
            card: AIStepsCard = AIStepsCard(steps=[], working=True, initially_expanded=True)
            self.transcript_layout.insertWidget(insert_idx, card)
            self._active_ai_steps_card = card
        if title:
            self._active_ai_steps_card.add_step(title, detail)
        self._scroll_transcript_to_bottom()
        return self._active_ai_steps_card

    def _finalize_active_ai_steps(self, auto_collapse: bool = True) -> List[Dict[str, str]]:
        # Collapses the live AI Steps card when the assistant generates its reply and returns saved steps
        if self._active_ai_steps_card is None:
            return []
        steps_snapshot: List[Dict[str, str]] = self._active_ai_steps_card.get_steps()
        self._active_ai_steps_card.mark_finished(auto_collapse=auto_collapse)
        self._active_ai_steps_card = None
        return steps_snapshot

    def _on_llm_thinking_extracted(self, thinking_text: str) -> None:
        clean_think: str = str(thinking_text or "").strip()
        if clean_think:
            card = self._ensure_active_ai_steps_card()
            if card is not None and not card.update_step(
                "🧠 Model Reasoning",
                clean_think,
            ):
                card.add_step("🧠 Model Reasoning", clean_think)

    def _on_llm_memory_injected(self, count: int, preview: str) -> None:
        if count > 0:
            noun: str = "memory" if count == 1 else "memories"
            self._ensure_active_ai_steps_card(
                f"🧩 Long-Term Memory ({count} {noun} recalled)",
                preview,
            )

    def _collect_session_image_list(self) -> List[Path]:
        # Gathers all image paths in the active session in chronological order (older -> latest) for lightbox arrows
        sess_data: Optional[Dict[str, Any]] = None
        if self._is_remote_mode() and isinstance(self._remote_state, dict):
            sess_data = self._remote_state.get("active_session")
        elif chat_session_manager.active_session_id:
            sess_data = chat_session_manager.load_session(chat_session_manager.active_session_id)

        ordered: List[Path] = []
        seen: Set[str] = set()
        if not isinstance(sess_data, dict):
            return ordered

        for msg in list(sess_data.get("messages", []) or []):
            if not isinstance(msg, dict):
                continue
            candidates: List[str] = list(msg.get("image_paths", []) or [])
            candidates.extend(extract_markdown_image_urls(str(msg.get("content", ""))))
            for raw_p in candidates:
                clean_p: str = str(raw_p or "").strip()
                if not clean_p or clean_p.lower().startswith(("http://", "https://")):
                    continue
                resolved: Path = resolve_ethorax_path(clean_p)
                if resolved.is_file():
                    key: str = str(resolved.resolve())
                    if key not in seen:
                        seen.add(key)
                        ordered.append(resolved)
        return ordered

    def _open_image_preview(self, path_str: str) -> None:
        # Opens the zoomable dark lightbox modal with left/right previous/next session image navigation
        resolved: Path = resolve_ethorax_path(path_str)
        all_images: List[Path] = self._collect_session_image_list()
        dlg: ImagePreviewDialog = ImagePreviewDialog(
            resolved,
            image_list=all_images,
            parent=cast(QWidget, self),
        )
        dlg.exec()

    def _on_branch_from_message(self, msg_index: int) -> None:
        # Creates a new conversation branched up through the selected assistant reply
        if self._is_processing or self._is_remote_mode():
            return
        source_id: Optional[str] = chat_session_manager.active_session_id
        if not source_id:
            return
        branched: Optional[Dict[str, Any]] = chat_session_manager.branch_session(source_id, msg_index)
        if branched is None:
            notification_manager.notify(
                title="Branch Failed",
                message="Could not branch from that message.",
                level="warning",
                duration_ms=5000,
            )
            return

        if isinstance(self._session_injected_memories, dict) and self._session_injected_memories:
            branched["injected_memories"] = dict(self._session_injected_memories)
            chat_session_manager.save_session(branched)

        self._session_active_tools = tool_extractor.expand_tool_groups(
            list(branched.get("active_tools", []) or [])
        )
        self._candidate_tool_names = []
        self._sync_web_search_mode_from_session(branched)
        self._render_transcript(branched)
        self._refresh_session_list()
        self._update_tool_pills([])
        self.input_field.setFocus()
        notification_manager.notify(
            title="Conversation Branched",
            message=f"Switched to '{branched.get('title', 'Branch')}'.",
            level="info",
            duration_ms=5000,
        )

    def _set_inline_processing_status(self, status_text: str) -> None:
        # Renders or updates the inline processing status banner inside the chat stream
        if not status_text.strip():
            if self._inline_status_widget is not None:
                self._inline_status_widget.setParent(None)
                self._inline_status_widget.deleteLater()
                self._inline_status_widget = None
            return

        if not self._is_viewing_request_session():
            return

        model_label: str = self._resolve_active_display_model()

        if self._inline_status_widget is None:
            status_card: QFrame = QFrame()
            status_card.setObjectName("inlineStatusCard")
            card_layout: QHBoxLayout = QHBoxLayout(status_card)
            card_layout.setContentsMargins(12, 8, 12, 8)
            card_layout.setSpacing(8)

            pulse_dot: QLabel = QLabel("✦")
            pulse_dot.setObjectName("inlineStatusDot")
            card_layout.addWidget(pulse_dot)

            tag_lbl: QLabel = QLabel(model_label)
            tag_lbl.setObjectName("inlineStatusModelTag")
            card_layout.addWidget(tag_lbl)

            text_lbl: QLabel = QLabel(status_text)
            text_lbl.setObjectName("inlineStatusText")
            text_lbl.setMinimumWidth(0)
            text_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text_lbl.setWordWrap(True)
            card_layout.addWidget(text_lbl, 1)

            self._inline_status_widget = status_card
            insert_idx: int = max(0, self.transcript_layout.count() - 1)
            self.transcript_layout.insertWidget(insert_idx, self._inline_status_widget)
        else:
            tag_lbl_existing = self._inline_status_widget.findChild(QLabel, "inlineStatusModelTag")
            if tag_lbl_existing is not None:
                tag_lbl_existing.setText(model_label)
            lbl = self._inline_status_widget.findChild(QLabel, "inlineStatusText")
            if lbl is not None:
                lbl.setText(status_text)

        self._scroll_transcript_to_bottom()

    def _add_message_bubble(
        self,
        role: str,
        content: str,
        tool_name: str = "",
        model_name: str = "",
        image_paths: Optional[List[str]] = None,
        pdf_paths: Optional[List[str]] = None,
        code_paths: Optional[List[str]] = None,
        msg_index: Optional[int] = None,
        duration_sec: Optional[float] = None,
        prompt_tokens: Optional[int] = None,
        max_ctx: Optional[int] = None,
    ) -> None:
        # Creates a styled message card with sender tags, clickable inline images, PDF/code badges, Markdown, and Branch action
        settings: Dict[str, Any] = load_settings()
        username: str = str(settings.get("username", "")).strip() or get_os_username()
        main_model: str = model_name.strip() or self._resolve_active_display_model()

        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)

        if role == "system":
            card = CollapsibleMessageCard(
                role_tag="system",
                summary_title="System Prompt & Injected Context",
                full_content=content,
                accent_color="text_muted",
            )
            self.transcript_layout.insertWidget(insert_idx, card)
            self._scroll_transcript_to_bottom()
            return

        if role == "tool":
            summary_label: str = f"Tool Output ({tool_name})" if tool_name else "Tool Execution Output"
            card = CollapsibleMessageCard(
                role_tag="tool",
                summary_title=summary_label,
                full_content=content,
                accent_color="accent",
            )
            self.transcript_layout.insertWidget(insert_idx, card)
            self._scroll_transcript_to_bottom()
            return

        row_layout: QHBoxLayout = QHBoxLayout()
        msg_wrapper: QWidget = QWidget()
        msg_wrapper.setStyleSheet("background: transparent;")
        msg_vbox: QVBoxLayout = QVBoxLayout(msg_wrapper)
        msg_vbox.setContentsMargins(0, 0, 0, 0)
        msg_vbox.setSpacing(4)

        sender_lbl: QLabel = QLabel()
        if role == "user":
            sender_lbl.setText(username)
            sender_lbl.setObjectName("userSenderLabel")
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        else:
            sender_lbl.setText(main_model)
            sender_lbl.setObjectName("assistantSenderLabel")
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft)
        msg_vbox.addWidget(sender_lbl)

        if role == "user":
            if image_paths:
                img_row: QHBoxLayout = QHBoxLayout()
                img_row.setContentsMargins(0, 0, 0, 0)
                img_row.setSpacing(6)
                img_row.addStretch()
                for img_p in image_paths:
                    resolved_img: Path = resolve_ethorax_path(str(img_p))
                    thumb_lbl: ClickableImageLabel = ClickableImageLabel(
                        resolved_path=resolved_img,
                        display_label=str(img_p),
                        max_w=140,
                        max_h=140,
                    )
                    if not thumb_lbl.pixmap().isNull():
                        thumb_lbl.clicked.connect(self._open_image_preview)
                        img_row.addWidget(thumb_lbl)
                msg_vbox.addLayout(img_row)

            if pdf_paths:
                pdf_row: QHBoxLayout = QHBoxLayout()
                pdf_row.setContentsMargins(0, 0, 0, 0)
                pdf_row.setSpacing(6)
                pdf_row.addStretch()
                for pdf_p in pdf_paths:
                    pdf_name: str = Path(str(pdf_p)).name
                    pdf_badge: QLabel = QLabel(f"📄 {pdf_name}")
                    pdf_badge.setObjectName("pdfAttachBadge")
                    pdf_badge.setToolTip(str(pdf_p))
                    pdf_row.addWidget(pdf_badge)
                msg_vbox.addLayout(pdf_row)

            if code_paths:
                code_row: QHBoxLayout = QHBoxLayout()
                code_row.setContentsMargins(0, 0, 0, 0)
                code_row.setSpacing(6)
                code_row.addStretch()
                for code_p in code_paths:
                    code_name: str = Path(str(code_p)).name
                    code_badge: QLabel = QLabel(f"💻 {code_name}")
                    code_badge.setObjectName("codeAttachBadge")
                    code_badge.setToolTip(str(code_p))
                    code_row.addWidget(code_badge)
                msg_vbox.addLayout(code_row)

            u_max_w: int = self._compute_user_bubble_max_width()
            msg_wrapper.setMaximumWidth(u_max_w)
            msg_wrapper.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Minimum)
            bubble: QLabel = QLabel(content)
            bubble.setObjectName("userMessageBubble")
            bubble.setWordWrap(True)
            bubble.setMinimumWidth(0)
            bubble.setMaximumWidth(u_max_w)
            bubble.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            bubble.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            bubble.adjustSize()
            msg_vbox.addWidget(bubble, 0, Qt.AlignmentFlag.AlignRight)
            row_layout.addStretch()
            row_layout.addWidget(msg_wrapper)
            self._latest_user_widget = msg_wrapper
            self._user_bubbles.append((msg_wrapper, bubble))
        else:
            fixed_md: str = fix_mermaid_blocks(content)
            # Map any leftover remote Markdown image URLs to local cached paths when available
            url_map: Dict[str, str] = {}
            md_urls: List[str] = extract_markdown_image_urls(fixed_md)
            if image_paths and md_urls:
                remote_urls: List[str] = [u for u in md_urls if u.lower().startswith(("http://", "https://"))]
                for r_idx, r_url in enumerate(remote_urls):
                    if r_idx < len(image_paths):
                        url_map[r_url] = str(image_paths[r_idx])

            md_bubble: MarkdownBubbleView = MarkdownBubbleView(
                fixed_md,
                max_width=self._compute_assistant_bubble_max_width(),
                image_url_map=url_map,
                on_image_clicked=self._open_image_preview,
            )
            msg_vbox.addWidget(md_bubble)
            self._assistant_bubbles.append(md_bubble)

            # Render only images not already embedded inline inside the Markdown message bubble
            rendered_inline: Set[str] = md_bubble.get_rendered_inline_paths()
            if image_paths:
                res_img_row: QHBoxLayout = QHBoxLayout()
                res_img_row.setContentsMargins(2, 4, 2, 2)
                res_img_row.setSpacing(8)
                added_res_imgs: int = 0
                for img_p in image_paths:
                    clean_raw: str = str(img_p).strip()
                    resolved_img = resolve_ethorax_path(clean_raw)
                    resolved_key: str = str(resolved_img.resolve()) if resolved_img.is_file() else ""
                    if clean_raw in rendered_inline or (resolved_key and resolved_key in rendered_inline):
                        continue
                    if not resolved_img.is_file():
                        continue
                    r_thumb: ClickableImageLabel = ClickableImageLabel(
                        resolved_path=resolved_img,
                        display_label=str(img_p),
                        max_w=240,
                        max_h=170,
                    )
                    if not r_thumb.pixmap().isNull():
                        r_thumb.clicked.connect(self._open_image_preview)
                        res_img_row.addWidget(r_thumb)
                        added_res_imgs += 1
                if added_res_imgs > 0:
                    res_img_row.addStretch()
                    msg_vbox.addLayout(res_img_row)

            meta_text: str = self._format_assistant_meta_label(
                duration_sec=duration_sec,
                prompt_tokens=prompt_tokens,
                max_ctx=max_ctx,
            )
            if meta_text:
                dur_lbl: QLabel = QLabel(meta_text)
                dur_lbl.setObjectName("msgDurationLabel")
                msg_vbox.addWidget(dur_lbl)

            if msg_index is not None and not self._is_remote_mode():
                action_row: QHBoxLayout = QHBoxLayout()
                action_row.setContentsMargins(2, 2, 0, 0)
                action_row.setSpacing(6)

                btn_branch: QPushButton = QPushButton("⑂ Branch")
                btn_branch.setObjectName("branchMsgBtn")
                btn_branch.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_branch.setToolTip("Fork a new chat session up to this response")
                target_idx: int = int(msg_index)
                btn_branch.clicked.connect(
                    lambda checked=False, b_idx=target_idx: self._on_branch_from_message(b_idx)
                )
                action_row.addWidget(btn_branch)
                action_row.addStretch()
                msg_vbox.addLayout(action_row)

            row_layout.addWidget(msg_wrapper)
            row_layout.addStretch()

        self.transcript_layout.insertLayout(insert_idx, row_layout)
        self._scroll_transcript_to_bottom(force=(role == "user"))

    def _append_saved_memory_feedback_card(self, title: str, formatted_block: str) -> None:
        if not title or not formatted_block:
            return
        card: CollapsibleMessageCard = CollapsibleMessageCard(
            role_tag="MEMORY",
            summary_title=title,
            full_content=formatted_block,
            accent_color="success",
        )
        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
        self.transcript_layout.insertWidget(insert_idx, card)
        self._scroll_transcript_to_bottom(force=False)

    def _maybe_schedule_memory_extraction(
        self,
        session_id: str,
        user_prompt: str,
        assistant_reply: str = "",
    ) -> None:
        if self._is_remote_mode():
            return
        clean_sid: str = str(session_id or "").strip()
        clean_prompt: str = str(user_prompt or "").strip()
        if not clean_sid or not clean_prompt or not should_attempt_memory_extraction(clean_prompt):
            return

        m_worker: MemoryExtractWorker = MemoryExtractWorker(
            session_id=clean_sid,
            user_prompt=clean_prompt,
            assistant_reply=assistant_reply,
            parent=None,
        )
        self._register_worker(m_worker)
        self._current_mem_extract_worker = m_worker
        m_worker.memory_saved.connect(self._on_auto_memory_saved)
        m_worker.start()

    def _on_auto_memory_saved(self, session_id: str, result: Dict[str, Any]) -> None:
        mem_obj: Dict[str, Any] = dict(result.get("memory") or {})
        action_str: str = str(result.get("action", "created")).strip().lower()
        formatted_block: str = str(result.get("formatted_block", "")).strip()
        summary_txt: str = str(mem_obj.get("summary", "Memory")).strip()
        if not formatted_block:
            return

        badge_word: str = "Merged" if action_str == "merged" else "Saved"
        card_title: str = f"Memory {badge_word}: {summary_txt}"

        target_session = self._load_target_session_without_switching_view(session_id)
        target_session.setdefault("messages", []).append(
            {
                "role": "memory_saved",
                "title": card_title,
                "summary": summary_txt,
                "action": action_str,
                "content": formatted_block,
            }
        )
        chat_session_manager.save_session(target_session)

        cur_sid: str = str(chat_session_manager.active_session_id or "").strip()
        if not self._is_remote_mode() and cur_sid == session_id:
            self._append_saved_memory_feedback_card(card_title, formatted_block)
            self._refresh_memory_candidates_ui()

    def _append_collapsed_memory_card(self, titles: List[str], formatted_block: str, persist: bool = True) -> None:
        if not titles or not formatted_block:
            return
        summary_str: str = f"Injected Memories ({len(titles)}): " + ", ".join(titles[:4])
        if len(titles) > 4:
            summary_str += "..."
        card: CollapsibleMessageCard = CollapsibleMessageCard(
            role_tag="MEMORY",
            summary_title=summary_str,
            full_content=formatted_block,
            accent_color="accent",
        )
        if not persist or self._is_viewing_request_session():
            tail_offset: int = 2 if self._inline_status_widget is not None else 1
            insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
            self.transcript_layout.insertWidget(insert_idx, card)
            self._scroll_transcript_to_bottom(force=False)
        else:
            card.deleteLater()
        if persist:
            target_session = self._load_target_session_without_switching_view(self._active_request_session_id)
            target_session.setdefault("messages", []).append(
                {
                    "role": "memory_injection",
                    "titles": list(titles),
                    "content": formatted_block,
                }
            )
            target_session["injected_memories"] = dict(target_session.get("injected_memories") or self._session_injected_memories)
            chat_session_manager.save_session(target_session)

    def _collect_response_images_with_map(self, response_text: str) -> Tuple[List[str], Dict[str, str]]:
        # Downloads remote Markdown images into attachments and builds a URL -> local relative path map
        merged: List[str] = []
        seen: Set[str] = set()
        url_map: Dict[str, str] = {}

        for rel_path in self._turn_collected_image_paths:
            clean_p: str = str(rel_path or "").strip()
            if clean_p and clean_p not in seen:
                seen.add(clean_p)
                merged.append(clean_p)

        for target in extract_markdown_image_urls(response_text):
            if len(merged) >= 6:
                break
            if target.lower().startswith(("http://", "https://")):
                downloaded_rel: Optional[str] = download_remote_image_to_attachments(target, timeout=10.0)
                if downloaded_rel:
                    url_map[target] = downloaded_rel
                    if downloaded_rel not in seen:
                        seen.add(downloaded_rel)
                        merged.append(downloaded_rel)
            else:
                resolved_local: Path = resolve_ethorax_path(target)
                if resolved_local.is_file():
                    if target not in seen:
                        seen.add(target)
                        merged.append(target)

        return merged, url_map

    def _collect_response_images(self, response_text: str) -> List[str]:
        # Merges tool-downloaded web images and any Markdown image links into Ethorax-relative attachment paths
        merged, _ = self._collect_response_images_with_map(response_text)
        return merged

    def _clear_streaming_bubble(self) -> None:
        wrapper: Optional[QWidget] = self._streaming_wrapper
        self._streaming_bubble = None
        self._streaming_wrapper = None
        self._streaming_text_buffer = ""
        if wrapper is not None:
            try:
                wrapper.hide()
                wrapper.setParent(None)
                wrapper.deleteLater()
            except RuntimeError:
                pass

    def _on_llm_token_streamed(self, delta: str) -> None:
        if self._user_stop_requested or not delta:
            return
        self._streaming_text_buffer += str(delta)
        if not self._is_viewing_request_session():
            return
        # Avoid showing raw JSON tool call payloads mid-stream if the model emits JSON text tool calls
        stripped_buf: str = self._streaming_text_buffer.lstrip()
        if stripped_buf.startswith("{") or stripped_buf.startswith("["):
            return

        if self._streaming_bubble is None:
            settings: Dict[str, Any] = load_settings()
            main_model: str = self._active_request_model or get_configured_main_model(settings)
            tail_offset: int = 2 if self._inline_status_widget is not None else 1
            insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)

            row_layout: QHBoxLayout = QHBoxLayout()
            msg_wrapper: QWidget = QWidget()
            msg_wrapper.setStyleSheet("background: transparent;")
            msg_vbox: QVBoxLayout = QVBoxLayout(msg_wrapper)
            msg_vbox.setContentsMargins(0, 0, 0, 0)
            msg_vbox.setSpacing(4)

            sender_lbl: QLabel = QLabel(main_model)
            sender_lbl.setObjectName("assistantSenderLabel")
            sender_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft)
            msg_vbox.addWidget(sender_lbl)

            md_bubble: MarkdownBubbleView = MarkdownBubbleView(
                self._streaming_text_buffer,
                max_width=self._compute_assistant_bubble_max_width(),
                on_image_clicked=self._open_image_preview,
            )
            msg_vbox.addWidget(md_bubble)
            row_layout.addWidget(msg_wrapper)
            row_layout.addStretch()

            self.transcript_layout.insertLayout(insert_idx, row_layout)
            self._streaming_bubble = md_bubble
            self._streaming_wrapper = msg_wrapper
            self._assistant_bubbles.append(md_bubble)
        else:
            try:
                self._streaming_bubble.set_markdown(self._streaming_text_buffer)
            except RuntimeError:
                self._streaming_bubble = None
                self._streaming_wrapper = None
                return

        self._scroll_transcript_to_bottom(force=False)
