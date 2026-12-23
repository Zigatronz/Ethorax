from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from core.chat import OllamaChatWorker, chat_session_manager
from core.searxng import searxng_manager
from core.settings import get_configured_main_model, load_settings
from core.toolextractor import tool_extractor
from core.ui.chat.clarification_form import ClarificationFormCard


class TurnClarificationMixin:
    # Inline clarification form mounting, cancellation, and submission continuation

    def _mount_clarification_card(self, form_args: Dict[str, Any]) -> None:
        if self._active_clarification_card is not None:
            try:
                self._active_clarification_card.setParent(None)
                self._active_clarification_card.deleteLater()
            except RuntimeError:
                pass
            self._active_clarification_card = None

        tail_offset: int = 2 if self._inline_status_widget is not None else 1
        insert_idx: int = max(0, self.transcript_layout.count() - tail_offset)
        card: ClarificationFormCard = ClarificationFormCard(form_spec=form_args, initial_state="active")
        card.submitted.connect(self._on_clarification_submitted)
        card.cancelled.connect(self._on_clarification_cancelled)
        self.transcript_layout.insertWidget(insert_idx, card)
        self._active_clarification_card = card
        self._scroll_transcript_to_bottom(force=True)

    def _cancel_pending_clarification_for_stop(self) -> None:
        ctx: Optional[Dict[str, Any]] = self._pending_clarification_ctx
        self._pending_clarification_ctx = None
        card: Optional[ClarificationFormCard] = self._active_clarification_card
        self._active_clarification_card = None
        if card is not None:
            try:
                card.mark_cancelled()
            except RuntimeError:
                pass
        if ctx is None:
            return
        req_sid: str = str(ctx.get("session_id", "")).strip()
        target_session = self._load_target_session_without_switching_view(req_sid)
        cancel_payload: str = json.dumps({"status": "cancelled", "message": "User stopped generation."}, indent=4)
        target_session["messages"].append({
            "role": "tool",
            "name": "ask_user_clarification",
            "content": cancel_payload,
        })
        target_session["messages"].append({
            "role": "clarification_form",
            "state": "cancelled",
            "spec": dict(ctx.get("arguments") or {}),
            "answers": {},
            "content": cancel_payload,
        })
        chat_session_manager.save_session(target_session)

    def _on_clarification_submitted(self, answers: Dict[str, Any]) -> None:
        ctx: Optional[Dict[str, Any]] = self._pending_clarification_ctx
        if ctx is None or self._user_stop_requested:
            return
        self._pending_clarification_ctx = None
        self._active_clarification_card = None

        req_sid: str = str(ctx.get("session_id", "")).strip()
        target_session = self._load_target_session_without_switching_view(req_sid)
        result_data: Dict[str, Any] = {"status": "submitted", "answers": dict(answers or {})}
        formatted_result: str = json.dumps(result_data, indent=4, ensure_ascii=False)

        self._executed_tools_in_turn.add("ask_user_clarification")
        self._tool_call_depth += 1
        self._ensure_active_ai_steps_card("✓ Clarification Submitted", formatted_result)

        target_session["messages"].append({
            "role": "tool",
            "name": "ask_user_clarification",
            "content": formatted_result,
        })
        target_session["messages"].append({
            "role": "clarification_form",
            "state": "submitted",
            "spec": dict(ctx.get("arguments") or {}),
            "answers": dict(answers or {}),
            "content": formatted_result,
        })
        chat_session_manager.save_session(target_session)

        settings: Dict[str, Any] = load_settings()
        max_react_steps: int = max(1, min(25, int(settings.get("react_max_steps", 6) or 6)))
        remaining_tool_names: List[str] = (
            list(self._turn_tool_names) if self._tool_call_depth < max_react_steps else []
        )
        remaining_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(remaining_tool_names)
        selected_model: str = get_configured_main_model(settings)
        self._active_request_model = selected_model
        self._set_inline_processing_status("Continuing with your clarification...")

        next_messages: List[Dict[str, Any]] = [
            m for m in target_session["messages"] if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        web_search_grounded: bool = bool(
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
        )
        active_effort_clarify: str = str(getattr(self, "_thinking_effort", "low") or "low").strip().lower()
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=remaining_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=bool(self._tool_call_depth < max_react_steps and not self._is_remote_mode()),
            think_mode=(active_effort_clarify != "off"),
            parent=None,
        )
        self._register_worker(worker)
        self._current_chat_worker = worker
        worker.token_streamed.connect(self._on_llm_token_streamed)
        worker.thinking_extracted.connect(self._on_llm_thinking_extracted)
        worker.memory_injected.connect(self._on_llm_memory_injected)
        worker.token_usage_updated.connect(self._on_llm_token_usage_updated)
        worker.response_ready.connect(self._on_llm_response)
        worker.tool_call_requested.connect(self._on_tool_call_requested)
        worker.request_failed.connect(self._on_chat_failed)
        worker.start()

    def _on_clarification_cancelled(self) -> None:
        ctx: Optional[Dict[str, Any]] = self._pending_clarification_ctx
        self._pending_clarification_ctx = None
        self._active_clarification_card = None
        if ctx is not None:
            req_sid: str = str(ctx.get("session_id", "")).strip()
            target_session = self._load_target_session_without_switching_view(req_sid)
            cancel_payload: str = json.dumps({"status": "cancelled", "message": "User cancelled the clarification form."}, indent=4)
            target_session["messages"].append({
                "role": "tool",
                "name": "ask_user_clarification",
                "content": cancel_payload,
            })
            target_session["messages"].append({
                "role": "clarification_form",
                "state": "cancelled",
                "spec": dict(ctx.get("arguments") or {}),
                "answers": {},
                "content": cancel_payload,
            })
            chat_session_manager.save_session(target_session)
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self._finalize_active_ai_steps(auto_collapse=True)
        self._active_request_session_id = ""
