from __future__ import annotations

from typing import Any, Dict, List

from core.chat import chat_session_manager
from core.logger import logger
from core.notification import notification_manager
from core.settings import get_configured_main_model, load_settings
from core.theme import get_colors
from core.ui.widgets.controls import JoinedSplitButton


class TurnLifecycleMixin:
    # Host-widget contract: initialized by ChatOverlayWindow.
    btn_send: JoinedSplitButton

    # Action button state, immediate generation cancellation, and failure reporting

    def _set_send_button_running(self, running: bool) -> None:
        c: Dict[str, str] = get_colors()
        self.btn_send.setEnabled(True)

        if running:
            self.btn_send.setText("Stop")
            self.btn_send.setDropDownVisible(False)
            self.btn_send.setToolTip("Stop current generation")
            self.btn_send.setStyleSheet(
                f"""
                QPushButton {{
                    background-color: {c["error_fill"]};
                    color: {c["on_error"]};
                    border-radius: 10px;
                    padding: 0px 20px;
                    font-size: 14px;
                    font-weight: 600;
                    border: none;
                }}
                QPushButton:hover {{
                    background-color: {c["error_hover"]};
                }}
                """
            )
            return

        cur_eff: str = str(
            getattr(self, "_thinking_effort", "low") or "low"
        ).strip().lower()

        if self._workspace_mode:
            btn_label: str = "Build"
            show_effort_menu: bool = False
        elif self._deep_research_mode:
            btn_label = "Research"
            show_effort_menu = False
        else:
            effort_labels: Dict[str, str] = {
                "off": "Run",
                "low": "Run (L)",
                "medium": "Run (M)",
                "high": "Run (H)",
                "xhigh": "Run (xH)",
            }
            btn_label = effort_labels.get(cur_eff, "Run (L)")
            show_effort_menu = True

        self.btn_send.setText(btn_label)
        self.btn_send.setDropDownVisible(show_effort_menu)

        if show_effort_menu:
            tooltip: str = (
                "Run prompt (Enter to submit, Shift+Enter for new line)\n"
                f"Thinking effort: {cur_eff.title()}. "
                "Use the arrow to change it."
            )
        else:
            tooltip = "Submit prompt (Enter to submit, Shift+Enter for new line)"

        self.btn_send.setToolTip(tooltip)
        self.btn_send.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {c["primary"]};
                color: {c["on_primary"]};
                border-radius: 10px;
                padding: 0px 20px;
                font-size: 14px;
                font-weight: 600;
                border: none;
            }}
            QPushButton:hover {{
                background-color: {c["primary_hover"]};
            }}
            QPushButton:pressed {{
                background-color: {c["primary_active"]};
            }}
            QPushButton:disabled {{
                background-color: {c["bg_elevated"]};
                color: {c["text_disabled"]};
            }}
            """
        )

    def _on_send_or_stop_clicked(self) -> None:
        if self._is_processing:
            self._on_stop_generation()
        else:
            self._on_user_submit()

    def _on_stop_generation(self) -> None:
        if not self._is_processing:
            return
        logger.info("User clicked Stop button; halting active generation pipeline.")
        self._user_stop_requested = True
        self._is_processing = False
        self._pending_user_prompt = None
        self._react_nudge_count = 99
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self.lbl_slm_status.setText("Tool Filtering: Ready")
        self._set_slm_status_dot("success")

        if self._current_slm_worker is not None:
            try:
                self._current_slm_worker.abort()
                self._current_slm_worker.filter_completed.disconnect(self._on_slm_filter_completed)
                self._current_slm_worker.filter_failed.disconnect(self._on_slm_filter_failed)
            except Exception:
                pass
            self._current_slm_worker = None

        if self._current_chat_worker is not None:
            try:
                self._current_chat_worker.abort()
                self._current_chat_worker.token_streamed.disconnect(self._on_llm_token_streamed)
                self._current_chat_worker.thinking_extracted.disconnect(self._on_llm_thinking_extracted)
                self._current_chat_worker.memory_injected.disconnect(self._on_llm_memory_injected)
                self._current_chat_worker.response_ready.disconnect(self._on_llm_response)
                self._current_chat_worker.tool_call_requested.disconnect(self._on_tool_call_requested)
                self._current_chat_worker.request_failed.disconnect(self._on_chat_failed)
            except Exception:
                pass
            self._current_chat_worker = None

        if self._current_research_worker is not None:
            for cancel_name in ("abort", "cancel", "stop"):
                cancel_fn = getattr(self._current_research_worker, cancel_name, None)
                if callable(cancel_fn):
                    try:
                        cancel_fn()
                    except Exception:
                        pass
            try:
                self._current_research_worker.progress_updated.disconnect(self._on_deep_research_progress)
                self._current_research_worker.research_completed.disconnect(self._on_deep_research_finished)
                self._current_research_worker.research_failed.disconnect(self._on_deep_research_failed)
            except Exception:
                pass
            self._current_research_worker = None

        if self._current_thinking_worker is not None:
            try:
                self._current_thinking_worker.abort()
                self._current_thinking_worker.status_updated.disconnect(self._on_thinking_status_updated)
                self._current_thinking_worker.step_logged.disconnect(self._ensure_active_ai_steps_card)
                self._current_thinking_worker.token_streamed.disconnect(self._on_llm_token_streamed)
                self._current_thinking_worker.thinking_extracted.disconnect(self._on_llm_thinking_extracted)
                self._current_thinking_worker.token_usage_updated.disconnect(self._on_llm_token_usage_updated)
                self._current_thinking_worker.response_ready.disconnect(self._on_thinking_response_ready)
                self._current_thinking_worker.request_failed.disconnect(self._on_chat_failed)
            except Exception:
                pass
            self._current_thinking_worker = None

        if self._current_workspace_worker is not None:
            try:
                self._current_workspace_worker.abort()
                self._current_workspace_worker.status_updated.disconnect(self._on_workspace_status_updated)
                self._current_workspace_worker.step_logged.disconnect(self._ensure_active_ai_steps_card)
                self._current_workspace_worker.thinking_extracted.disconnect(self._on_llm_thinking_extracted)
                self._current_workspace_worker.token_usage_updated.disconnect(self._on_llm_token_usage_updated)
                self._current_workspace_worker.workspace_completed.disconnect(self._on_workspace_completed)
                self._current_workspace_worker.request_failed.disconnect(self._on_chat_failed)
            except Exception:
                pass
            self._current_workspace_worker = None

        self._cancel_pending_clarification_for_stop()
        steps_snapshot: List[Dict[str, str]] = self._finalize_active_ai_steps(auto_collapse=True)
        partial_text: str = str(self._streaming_text_buffer or "").strip()
        self._clear_streaming_bubble()
        self._turn_collected_image_paths = []

        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()
        self._active_request_session_id = ""

        if partial_text and not self._is_remote_mode():
            used_model: str = self._active_request_model or get_configured_main_model()
            target_session = self._load_target_session_without_switching_view(req_sid)
            assistant_record: Dict[str, Any] = {
                "role": "assistant",
                "model": used_model,
                "content": partial_text,
            }
            if steps_snapshot:
                assistant_record["ai_steps"] = steps_snapshot
            target_session["messages"].append(assistant_record)
            saved_idx: int = len(target_session["messages"]) - 1
            chat_session_manager.save_session(target_session)
            if viewing_same:
                self._add_message_bubble(
                    "assistant",
                    partial_text,
                    model_name=used_model,
                    msg_index=saved_idx,
                )

    def _on_chat_failed(self, error_msg: str) -> None:
        if self._user_stop_requested:
            return
        self._clear_streaming_bubble()
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self._finalize_active_ai_steps(auto_collapse=True)
        self._turn_collected_image_paths = []

        viewing_same: bool = self._is_viewing_request_session()
        self._active_request_session_id = ""
        used_model: str = self._active_request_model or get_configured_main_model()
        if viewing_same:
            self._add_message_bubble("assistant", f"Error: {error_msg}", model_name=used_model)
        notification_manager.notify(
            title="LLM Request Failed",
            message=error_msg,
            level="error",
            callback=self.bring_to_front,
        )
