from __future__ import annotations
import json
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QTimer
from core.chat import (
    OllamaChatWorker,
    _normalize_tool_arguments,
    chat_session_manager,
    save_chat_image_bytes,
    save_chat_pdf_bytes,
)
from core.deep_research import DeepResearchWorker
from core.llm.ollama_workers import resolve_vram_aware_num_ctx
from core.logger import logger
from core.memory import collect_injection_for_prompt
from core.mesh import MeshRpcWorker, mesh_manager
from core.notification import notification_manager
from core.searxng import searxng_manager
from core.settings import (
    get_configured_main_model,
    get_configured_slm_model,
    get_configured_tool_filter_model,
    load_settings,
)
from core.theme import get_colors
from core.toolextractor import SLMFilterWorker, ToolPruneWorker, tool_extractor
from core.ui.chat.clarification_form import ClarificationFormCard


class CenterPaneTurnControllerMixin:
    # Center Pane user submission, ReAct tool execution loop, Deep Research, and pruning

    def _set_send_button_running(self, running: bool) -> None:
        # Switches the action button between Run/Research (theme primary) and Stop (theme error) while active
        c: Dict[str, str] = get_colors()
        self.btn_send.setEnabled(True)
        if running:
            self.btn_send.setText("Stop")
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
        else:
            self.btn_send.setText("Research" if self._deep_research_mode else "Run")
            self.btn_send.setToolTip("Run prompt (Enter to submit, Shift+Enter for new line)")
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
        # Halts active SLM routing, LLM streaming, tool loops, or Deep Research immediately on user Stop click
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

    def _on_user_submit(self) -> None:
        # Handles user command submission: always passes user prompts to Main LLM first (VLM/PDF act as LLM tools)
        if self._is_processing:
            return
        self._user_stop_requested = False
        self._turn_start_ts = time.perf_counter()
        self._last_prompt_tokens = 0
        self._last_eval_tokens = 0

        user_text: str = self.input_field.text().strip()
        has_images: bool = len(self._pending_images) > 0
        has_pdfs: bool = len(self._pending_pdfs) > 0
        if not user_text and not has_images and not has_pdfs:
            return

        if not has_images and not has_pdfs and user_text.lower() in ("exit", "quit", ":q", "exit app"):
            logger.info(f"User requested exit via prompt: '{user_text}'")
            self.app_exit_requested.emit()
            return

        if has_images:
            checked_vlm: Optional[str] = self._ensure_vlm_configured()
            if checked_vlm is None:
                return
            if not user_text:
                user_text = "Describe and analyze this image."
        elif has_pdfs and not user_text:
            user_text = "Summarize and analyze this PDF document."

        saved_image_paths: List[str] = []
        if has_images:
            for item in self._pending_images:
                saved_path: str = save_chat_image_bytes(
                    item["bytes"],
                    ext=str(item.get("ext", "png")),
                )
                saved_image_paths.append(saved_path)

        saved_pdf_paths: List[str] = []
        if has_pdfs:
            for item in self._pending_pdfs:
                saved_pdf: str = save_chat_pdf_bytes(
                    item["bytes"],
                    original_name=str(item.get("label", "document.pdf")),
                )
                saved_pdf_paths.append(saved_pdf)

        if has_images or has_pdfs:
            self._clear_pending_attachments()

        was_debouncing: bool = self.slm_debounce_timer.isActive()
        cached_candidates: List[str] = list(self._candidate_tool_names)
        self.slm_debounce_timer.stop()

        self.input_field.blockSignals(True)
        self.input_field.clear()
        self.input_field.blockSignals(False)

        self._candidate_tool_names = []
        self._last_preview_tools = []
        self._turn_collected_image_paths = []
        self._update_tool_pills([])
        self._active_ai_steps_card = None
        self._active_tools_bar = None
        self._pending_user_msg_index = None

        self._add_message_bubble(
            "user",
            user_text,
            image_paths=saved_image_paths,
            pdf_paths=saved_pdf_paths,
        )

        if self._is_remote_mode():
            self._is_processing = True
            self._set_send_button_running(True)
            self._set_inline_processing_status(f"Running command on {self._target_machine_name} (encrypted RPC)...")
            remote_sess_id: str = ""
            if self._remote_state is not None:
                remote_sess_id = str(self._remote_state.get("active_session", {}).get("id", ""))
            r_worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "remote_chat",
                {"prompt": user_text, "session_id": remote_sess_id},
                timeout=100.0,
                parent=None,
            )
            self._register_worker(r_worker)
            r_worker.rpc_completed.connect(self._on_remote_chat_completed)
            r_worker.start()
            return

        active_session = chat_session_manager.get_or_create_active_session()
        self._active_request_session_id = str(active_session.get("id", "")).strip()
        self._last_submitted_user_prompt = user_text
        if len(active_session.get("messages", [])) <= 1:
            active_session["title"] = user_text[:28] + ("..." if len(user_text) > 28 else "")
            self.lbl_session_title.setText(active_session["title"])
            self._refresh_session_list()
        user_msg_record: Dict[str, Any] = {"role": "user", "content": user_text}
        if saved_image_paths:
            user_msg_record["image_paths"] = saved_image_paths
        if saved_pdf_paths:
            user_msg_record["pdf_paths"] = saved_pdf_paths
        active_session["messages"].append(user_msg_record)
        self._pending_user_msg_index = len(active_session["messages"]) - 1
        chat_session_manager.save_session(active_session)

        if not has_images and not has_pdfs and self._deep_research_mode:
            if not searxng_manager.is_available():
                self._set_deep_research_mode(False)
                notification_manager.notify(
                    title="SearXNG Unavailable",
                    message="Enable and approve a SearXNG instance to use Deep Research.",
                    level="warning",
                )
            else:
                self._execute_deep_research(user_text)
                return

        summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
        tier0_res: Dict[str, Any] = tool_extractor.evaluate_tier0_routing(
            prompt=user_text,
            tool_summaries=summaries,
        )
        t0_conf: str = str(tier0_res.get("confidence", "none"))
        t0_tools: List[str] = list(tier0_res.get("expanded_tools", []))
        t0_score: int = int(tier0_res.get("top_score", 0))

        logger.info(
            f"[Tier-0 Router] Submit evaluation: confidence='{t0_conf}' top_score={t0_score} "
            f"matched={tier0_res.get('matched_tools', [])} expanded={t0_tools}"
        )

        # Tier-0 High Confidence or Zero-Signal Pure Chat: bypass SLM completely (0ms overhead, no VRAM swap)
        if t0_conf in ("high", "none"):
            self.lbl_slm_status.setText("Tiered Routing: Ready")
            self._set_slm_status_dot("success")
            self._execute_main_llm_with_filtered_tools(user_text, t0_tools)
            return

        # Tier-1 Ambiguous Prompt: invoke SLM group router on submit only
        settings: Dict[str, Any] = load_settings()
        router_model: str = (
            get_configured_tool_filter_model(settings)
            or get_configured_slm_model(settings)
        )
        if not router_model:
            logger.info("[Tier-1 SLM Router] No SLM configured; using Tier-0 partial matches.")
            self._execute_main_llm_with_filtered_tools(user_text, t0_tools)
            return

        last_assistant_ctx: str = ""
        for prev_msg in reversed(active_session.get("messages", [])[:-1]):
            if str(prev_msg.get("role", "")).strip().lower() == "assistant":
                prev_txt: str = str(prev_msg.get("content", "")).strip()
                if prev_txt:
                    last_assistant_ctx = prev_txt
                    break

        self._is_processing = True
        self._set_send_button_running(True)
        self.lbl_slm_status.setText("Tier-1 SLM: Routing...")
        self._set_slm_status_dot("warning")
        self._set_inline_processing_status(f"Tier-1 SLM routing ambiguous prompt ({router_model})...")
        self._pending_user_prompt = user_text

        worker = SLMFilterWorker(
            prompt=user_text,
            tool_summaries=summaries,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=router_model,
            keep_alive="2m",
            recent_context=last_assistant_ctx,
            parent=None,
        )
        self._register_worker(worker)
        self._current_slm_worker = worker
        worker.filter_completed.connect(self._on_slm_filter_completed)
        worker.filter_failed.connect(self._on_slm_filter_failed)
        worker.start()

    def _on_deep_research_progress(self, status_msg: str) -> None:
        self._set_inline_processing_status(status_msg)
        if status_msg.strip():
            self._ensure_active_ai_steps_card("🔬 Deep Research", status_msg.strip())

    def _execute_deep_research(self, topic: str) -> None:
        self._is_processing = True
        self._set_send_button_running(True)
        if not self._active_request_session_id:
            self._active_request_session_id = str(
                chat_session_manager.get_or_create_active_session().get("id", "")
            ).strip()
        main_model: str = get_configured_main_model()
        self._active_request_model = f"{main_model or 'SLM'} · Deep Research"
        init_status: str = "Deep Research: Planning initial search queries..."
        self._set_inline_processing_status(init_status)
        self._ensure_active_ai_steps_card("🔬 Deep Research Started", init_status)

        r_worker: DeepResearchWorker = DeepResearchWorker(topic=topic, max_iterations=None, parent=None)
        self._register_worker(r_worker)
        self._current_research_worker = r_worker
        r_worker.progress_updated.connect(self._on_deep_research_progress)
        r_worker.research_completed.connect(self._on_deep_research_finished)
        r_worker.research_failed.connect(self._on_deep_research_failed)
        r_worker.start()

    def _on_deep_research_failed(self, err_msg: str) -> None:
        if self._user_stop_requested:
            return
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")
        self._finalize_active_ai_steps(auto_collapse=True)
        self._on_chat_failed(err_msg or "Deep Research failed.")

    def _on_deep_research_finished(self, result: Dict[str, Any]) -> None:
        if self._user_stop_requested:
            return
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")

        if str(result.get("status", "")).lower() != "success":
            self._finalize_active_ai_steps(auto_collapse=True)
            err_msg: str = str(result.get("message", "Deep Research failed."))
            self._on_chat_failed(err_msg)
            return

        steps_snapshot: List[Dict[str, str]] = self._finalize_active_ai_steps(auto_collapse=True)
        elapsed_sec: Optional[float] = None
        if self._turn_start_ts > 0.0:
            elapsed_sec = round(max(0.0, time.perf_counter() - self._turn_start_ts), 2)
            self._turn_start_ts = 0.0

        report_md: str = str(
            result.get("report_markdown") or result.get("report", "")
        ).strip() or "No findings produced."
        res_image_paths: List[str] = [
            str(p) for p in (result.get("image_paths", []) or []) if str(p).strip()
        ]
        used_model: str = self._active_request_model or get_configured_main_model()

        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()
        target_session = self._load_target_session_without_switching_view(req_sid)
        assistant_record: Dict[str, Any] = {
            "role": "assistant",
            "model": used_model,
            "content": report_md,
        }
        if elapsed_sec is not None:
            assistant_record["duration_sec"] = elapsed_sec
        if res_image_paths:
            assistant_record["image_paths"] = res_image_paths
        if steps_snapshot:
            assistant_record["ai_steps"] = steps_snapshot
        target_session["messages"].append(assistant_record)
        saved_idx: int = len(target_session["messages"]) - 1
        chat_session_manager.save_session(target_session)
        self._active_request_session_id = ""

        if viewing_same:
            self._add_message_bubble(
                "assistant",
                report_md,
                model_name=used_model,
                image_paths=res_image_paths,
                msg_index=saved_idx,
                duration_sec=elapsed_sec,
            )
        self._maybe_auto_rename_session_after_first_reply(target_session)

        if not self.isVisible() or not self.isActiveWindow():
            notification_manager.notify(
                title="Deep Research Completed",
                message=f"Finished report ({len(result.get('sources', []))} sources analyzed).",
                level="notify",
                callback=self.bring_to_front,
            )

    def _execute_main_llm_with_filtered_tools(self, prompt: str, tool_names: List[str]) -> None:
        self._is_processing = True
        self._set_send_button_running(True)
        self._tool_call_depth = 0
        self._executed_tools_in_turn = set()
        self._executed_call_signatures = set()
        self._react_nudge_count = 0
        self._pending_turn_saved_memories = []

        if not self._active_request_session_id:
            self._active_request_session_id = str(
                chat_session_manager.get_or_create_active_session().get("id", "")
            ).strip()
        active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
        viewing_same: bool = self._is_viewing_request_session()
        history_messages: List[Dict[str, Any]] = active_session.get("messages", [])
        session_has_images: bool = any(bool(m.get("image_paths")) for m in history_messages)
        session_has_pdfs: bool = any(bool(m.get("pdf_paths")) for m in history_messages)

        persisted_tools: List[str] = list(active_session.get("active_tools", []) or [])
        merged_raw_tools: List[str] = list(persisted_tools)
        for t_name in tool_names:
            if t_name not in merged_raw_tools:
                merged_raw_tools.append(t_name)
        if session_has_images and "analyze_image" not in merged_raw_tools:
            merged_raw_tools.append("analyze_image")
        if session_has_pdfs and "read_pdf" not in merged_raw_tools:
            merged_raw_tools.append("read_pdf")

        web_search_grounded: bool = bool(
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
        )
        if web_search_grounded:
            for ws_tool in ("web_search", "fetch_webpage"):
                if ws_tool not in merged_raw_tools:
                    merged_raw_tools.append(ws_tool)

        effective_tools: List[str] = tool_extractor.expand_tool_groups(merged_raw_tools)
        active_session["active_tools"] = list(effective_tools)

        self._turn_tool_names = list(effective_tools)
        if (
            self._pending_user_msg_index is not None
            and 0 <= self._pending_user_msg_index < len(history_messages)
            and history_messages[self._pending_user_msg_index].get("role") == "user"
        ):
            history_messages[self._pending_user_msg_index]["active_tools"] = list(effective_tools)
        chat_session_manager.save_session(active_session)

        if viewing_same:
            self._session_active_tools = list(effective_tools)
            self._active_tools_bar = self._insert_active_tools_bar(effective_tools)
            self._update_tool_pills([])

        prev_injected: Dict[str, str] = dict(active_session.get("injected_memories") or {})
        mem_pack: Dict[str, Any] = collect_injection_for_prompt(
            prompt=prompt,
            already_injected=prev_injected,
            max_items=4,
        )
        injected_list: List[Dict[str, Any]] = list(mem_pack.get("injected", []))
        injected_block: str = str(mem_pack.get("formatted_block", ""))
        if injected_list and injected_block:
            updated_inj_map: Dict[str, str] = dict(mem_pack.get("injected_map", {}))
            active_session["injected_memories"] = updated_inj_map
            if viewing_same:
                self._session_injected_memories = updated_inj_map
                self._memory_candidates = list(mem_pack.get("candidates", []))
                self._refresh_memory_candidates_ui(self._memory_candidates)
            self._append_collapsed_memory_card(
                titles=list(mem_pack.get("titles", [])),
                formatted_block=injected_block,
                persist=True,
            )
            active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
            history_messages = active_session.get("messages", [])

        settings: Dict[str, Any] = load_settings()
        selected_model: str = get_configured_main_model(settings)
        self._active_request_model = selected_model
        self._set_inline_processing_status(
            f"Generating response ({len(effective_tools)} filtered tools injected)..."
        )
        filtered_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(effective_tools)
        injected_schema_names: Set[str] = {
            str(s.get("function", {}).get("name", "")).strip()
            for s in filtered_schemas
            if isinstance(s, dict)
        }
        if "web_search" in effective_tools and "web_search" not in injected_schema_names:
            self._ensure_active_ai_steps_card(
                "⚠ Web Search Unavailable (SearXNG Offline)",
                "Enable or connect a SearXNG instance in Settings -> AI & Ollama to use web_search.",
            )

        active_session["model"] = selected_model
        worker_messages: List[Dict[str, Any]] = [
            dict(m) for m in history_messages if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        if injected_block:
            if worker_messages and str(worker_messages[0].get("role", "")).strip().lower() == "system":
                worker_messages[0]["content"] = f"{str(worker_messages[0].get('content', '')).rstrip()}\n\n{injected_block}"
            else:
                worker_messages.insert(0, {"role": "system", "content": injected_block})

        worker = OllamaChatWorker(
            messages=worker_messages,
            tools=filtered_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=not self._is_remote_mode(),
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

    @staticmethod
    def _should_enforce_web_search_for_prompt(prompt_low: str) -> bool:
        # Skips forced web search for trivial greetings, short acknowledgements, or simple arithmetic
        cleaned: str = re.sub(r"[^a-z0-9\s+\-*/=()]", " ", str(prompt_low or "").lower()).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if len(cleaned) < 4:
            return False
        trivial_exact: Set[str] = {
            "hi",
            "hey",
            "hello",
            "yo",
            "sup",
            "thanks",
            "thank you",
            "thx",
            "ok",
            "okay",
            "cool",
            "nice",
            "great",
            "bye",
            "goodbye",
            "good morning",
            "good afternoon",
            "good evening",
            "good night",
            "test",
            "testing",
            "ping",
        }
        if cleaned in trivial_exact:
            return False
        if re.fullmatch(r"[0-9\s+\-*/().=]+", cleaned):
            return False
        return True

    def _maybe_continue_incomplete_react_turn(self, _draft_reply: str) -> bool:
        # Forces unfulfilled multi-step tool requirements (e.g. analyze_image -> web_search) using isolated tool schemas & user-turn nudge
        if self._react_nudge_count >= 1:
            return False

        settings: Dict[str, Any] = load_settings()
        max_react_steps: int = max(1, min(25, int(settings.get("react_max_steps", 6) or 6)))
        if self._tool_call_depth >= max_react_steps:
            return False

        active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
        session_msgs: List[Dict[str, Any]] = list(active_session.get("messages", []) or [])
        has_any_image: bool = any(bool(m.get("image_paths")) for m in session_msgs)
        prompt_low: str = str(self._last_submitted_user_prompt or "").strip().lower()
        if not prompt_low:
            return False

        available_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(
            list(self._turn_tool_names)
        )
        available_names: Set[str] = {
            str(s.get("function", {}).get("name", "")).strip()
            for s in available_schemas
            if isinstance(s, dict)
        }

        missing_tool: str = ""
        nudge_user_msg: str = ""
        step_detail: str = ""

        # Case 1: Image is attached in session, but model tried to answer without calling analyze_image
        if (
            has_any_image
            and "analyze_image" in available_names
            and "analyze_image" not in self._executed_tools_in_turn
        ):
            missing_tool = "analyze_image"
            step_detail = "Attached image was not inspected yet; forcing 'analyze_image' first."
            nudge_user_msg = (
                "You have not inspected the attached image yet. Call the 'analyze_image' tool right now on the "
                "attached image path and ask for ALL visible text, account usernames/handles, names, and visual details."
            )
        # Case 2: Model ran analyze_image (or another step) and stopped without running requested web_search
        elif (
            "web_search" in available_names
            and "web_search" not in self._executed_tools_in_turn
            and (
                bool(
                    re.search(
                        r"\b(?:online\s+search|web\s+search|search\s+online|look\s+up|google|find\s+online|check\s+online|search\s+for|search\s+about|based\s+on\s+the\s+account)\b",
                        prompt_low,
                    )
                )
                or ("analyze_image" in self._executed_tools_in_turn and bool(re.search(r"\bsearch\b", prompt_low)))
            )
        ):
            missing_tool = "web_search"
            step_detail = "User prompt requested an online search ('web_search'); forcing 'web_search' on the discovered account/subject."
            nudge_user_msg = (
                "Do not answer yet — you still need to perform the online search requested in the prompt. "
                "Call the 'web_search' tool now using the account name, handle, or subject identified in the image "
                "(for example, searching the handle/username and keywords from the user's question)."
            )
        # Case 3: User explicitly asked to create a task, but model answered without calling a task creation tool
        elif (
            bool(available_names & {"create_folder_watch_task", "create_task"})
            and not (self._executed_tools_in_turn & {"create_folder_watch_task", "create_task"})
            and not self._executed_tools_in_turn
            and bool(re.search(r"\b(?:create|add|make|set\s+up|schedule)\s+(?:a\s+|an\s+|new\s+)?task\b", prompt_low))
        ):
            is_folder_watch_req: bool = bool(
                re.search(r"\b(?:new\s+file|watch|folder|directory|extension|\.[a-z0-9]{1,8})\b|[a-z]:[/\\]", prompt_low)
            )
            if is_folder_watch_req and "create_folder_watch_task" in available_names:
                missing_tool = "create_folder_watch_task"
                step_detail = "User requested a folder-watch task; enforcing flat 'create_folder_watch_task' tool call."
                nudge_user_msg = (
                    "Execute the request now by calling 'create_folder_watch_task' with flat parameters "
                    "(use forward slashes '/' in watch_path, set extensions, notify_message, prompt_question, launch_app/launch_args or move_to)."
                )
            else:
                missing_tool = "create_task"
                step_detail = "User explicitly requested creating a task; enforcing 'create_task' tool execution."
                nudge_user_msg = (
                    "Execute the request now by calling 'create_task' with valid JSON arguments "
                    "(use forward slashes '/' for Windows paths)."
                )
        # Case 4: AI Web Search Grounding mode is ON, but model answered from memory without calling web_search
        elif (
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
            and "web_search" in available_names
            and "web_search" not in self._executed_tools_in_turn
            and not self._executed_tools_in_turn
            and self._should_enforce_web_search_for_prompt(prompt_low)
        ):
            missing_tool = "web_search"
            step_detail = "AI Web Search mode is active; enforcing SearXNG 'web_search' lookup before answering."
            nudge_user_msg = (
                "AI Web Search mode is enabled. Do not answer from memory alone — call the 'web_search' tool right now "
                "using concise, high-signal search keywords distilled from the user's prompt so you can give an accurate, "
                "source-grounded answer."
            )

        if not missing_tool:
            return False

        focused_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names([missing_tool])
        if not focused_schemas:
            return False

        self._react_nudge_count += 1
        self._set_inline_processing_status(
            f"ReAct Completeness Check: Running required '{missing_tool}' step..."
        )
        self._ensure_active_ai_steps_card(
            f"🔎 ReAct Completeness Check ({missing_tool})",
            step_detail,
        )

        # Do NOT append the premature draft answer, and preserve strict role alternation (no user->user)
        next_messages: List[Dict[str, Any]] = [
            dict(m)
            for m in session_msgs
            if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        if next_messages and str(next_messages[-1].get("role", "")).strip().lower() == "user":
            next_messages[-1]["content"] = (
                f"{str(next_messages[-1].get('content', '')).rstrip()}\n\n[Execution Directive: {nudge_user_msg}]"
            )
        else:
            next_messages.append({"role": "user", "content": nudge_user_msg})

        selected_model: str = self._active_request_model or get_configured_main_model(settings)
        self._active_request_model = selected_model
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=focused_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            strict_tools_only=True,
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
        return True

    def _on_llm_response(self, text: str) -> None:
        # Receives conversational reply, attaches web images, collapses AI Steps, and triggers SLM auto-rename
        if self._user_stop_requested:
            return
        self._clear_streaming_bubble()
        if self._maybe_continue_incomplete_react_turn(text):
            return

        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")

        elapsed_sec: Optional[float] = None
        if self._turn_start_ts > 0.0:
            elapsed_sec = round(max(0.0, time.perf_counter() - self._turn_start_ts), 2)
            self._turn_start_ts = 0.0

        steps_snapshot: List[Dict[str, str]] = self._finalize_active_ai_steps(auto_collapse=True)
        assistant_image_paths: List[str] = self._collect_response_images(text)
        self._turn_collected_image_paths = []
        had_stream_bubble: bool = self._streaming_bubble is not None
        self._clear_streaming_bubble()
        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()
        if not str(text or "").strip():
            self._active_request_session_id = ""
            if viewing_same:
                used_m_low: str = str(self._active_request_model or "").lower()
                hint_suffix: str = (
                    " (Tip: for qwen3 in Ollama, set OLLAMA_GO_TEMPLATE=false and restart Ollama.)"
                    if "qwen3" in used_m_low
                    else ""
                )
                self._set_inline_processing_status(
                    f"Model returned an empty response; try again or rephrase.{hint_suffix}"
                )
            return

        settings: Dict[str, Any] = load_settings()
        used_model: str = self._active_request_model or get_configured_main_model(settings)

        target_session = self._load_target_session_without_switching_view(req_sid)
        target_session["model"] = used_model
        assistant_record: Dict[str, Any] = {
            "role": "assistant",
            "model": used_model,
            "content": text,
        }
        turn_prompt_tokens: Optional[int] = self._last_prompt_tokens if self._last_prompt_tokens > 0 else None
        turn_max_ctx: Optional[int] = (
            (self._last_max_ctx or resolve_vram_aware_num_ctx()) if turn_prompt_tokens is not None else None
        )
        if elapsed_sec is not None:
            assistant_record["duration_sec"] = elapsed_sec
        if turn_prompt_tokens is not None:
            assistant_record["prompt_tokens"] = turn_prompt_tokens
            if turn_max_ctx is not None:
                assistant_record["max_ctx"] = turn_max_ctx
        if assistant_image_paths:
            assistant_record["image_paths"] = assistant_image_paths
        if steps_snapshot:
            assistant_record["ai_steps"] = steps_snapshot
        target_session["messages"].append(assistant_record)
        saved_idx: int = len(target_session["messages"]) - 1
        chat_session_manager.save_session(target_session)
        self._active_request_session_id = ""

        if viewing_same:
            self._add_message_bubble(
                "assistant",
                text,
                model_name=used_model,
                image_paths=assistant_image_paths,
                msg_index=saved_idx,
                duration_sec=elapsed_sec,
                prompt_tokens=turn_prompt_tokens,
                max_ctx=turn_max_ctx,
            )
        self._maybe_auto_rename_session_after_first_reply(target_session)
        self._maybe_schedule_tool_pruning(target_session)

        queued_memories: List[Dict[str, Any]] = list(self._pending_turn_saved_memories)
        self._pending_turn_saved_memories.clear()
        for saved_mem_item in queued_memories:
            self._on_auto_memory_saved(req_sid, saved_mem_item)

        if not self.isVisible() or not self.isActiveWindow():
            preview: str = text.strip()
            if len(preview) > 120:
                preview = preview[:117] + "..."
            notification_manager.notify(
                title=f"{used_model} finished generating",
                message=preview,
                level="notify",
                callback=self.bring_to_front,
            )

    def _on_tool_call_requested(self, tool_name: str, arguments: Dict[str, Any]) -> None:
        if self._user_stop_requested:
            return
        self._clear_streaming_bubble()
        # Handles single or chained multi-step tool calls emitted by main LLM
        logger.info(f"LLM tool call requested: {tool_name} with arguments {arguments}")

        extra_calls: List[Dict[str, Any]] = []
        if self._current_chat_worker is not None and getattr(self._current_chat_worker, "extra_tool_calls", None):
            extra_calls = list(self._current_chat_worker.extra_tool_calls)
            self._current_chat_worker.extra_tool_calls = []

        calls_to_run: List[Tuple[str, Dict[str, Any]]] = [(tool_name, arguments)]
        for extra in extra_calls:
            fn_obj: Dict[str, Any] = extra.get("function", {})
            e_name: str = str(fn_obj.get("name", ""))
            e_args: Dict[str, Any] = _normalize_tool_arguments(
                fn_obj.get("arguments", fn_obj.get("parameters", {}))
            )
            if e_name:
                calls_to_run.append((e_name, e_args))

        settings: Dict[str, Any] = load_settings()
        max_react_steps: int = max(1, min(25, int(settings.get("react_max_steps", 6) or 6)))
        selected_model: str = self._active_request_model or get_configured_main_model(settings)
        active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
        should_keep_overlay: bool = True
        any_tool_error: bool = False
        last_error_msg: str = ""

        for current_tool_name, current_args in calls_to_run:
            if self._tool_call_depth >= max_react_steps:
                logger.info(f"[ReAct Loop] Reached configured react_max_steps={max_react_steps}; stopping further tool calls.")
                break

            call_sig: str = f"{current_tool_name}:{json.dumps(current_args, sort_keys=True, ensure_ascii=False)}"
            if call_sig in self._executed_call_signatures:
                logger.info(f"[ReAct Loop] Skipping identical duplicate tool call: {call_sig}")
                any_tool_error = True
                last_error_msg = f"Duplicate call to '{current_tool_name}' with identical arguments skipped; choose a different tool or query."
                continue

            if current_tool_name == "ask_user_clarification":
                self._ensure_active_ai_steps_card(
                    "❓ Clarification Requested",
                    str(current_args.get("title") or "Waiting for user form input..."),
                )
                active_session["messages"].append({
                    "role": "assistant",
                    "model": selected_model,
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": current_tool_name,
                                "arguments": current_args,
                            }
                        }
                    ],
                })
                chat_session_manager.save_session(active_session)
                self._pending_clarification_ctx = {
                    "session_id": self._active_request_session_id,
                    "tool_name": current_tool_name,
                    "arguments": dict(current_args),
                    "selected_model": selected_model,
                }
                if self._is_viewing_request_session():
                    self._mount_clarification_card(current_args)
                    self._set_inline_processing_status("Waiting for your clarification...")
                if not self.isVisible() or not self.isActiveWindow():
                    notification_manager.notify(
                        title=str(current_args.get("title") or "Clarification Needed"),
                        message=str(current_args.get("message") or "Ethorax needs a quick clarification to continue."),
                        level="notify",
                        callback=self.bring_to_front,
                    )
                return

            step_num: int = self._tool_call_depth + 1
            is_hidden_mem_tool: bool = current_tool_name == "save_memory"
            if is_hidden_mem_tool:
                self._set_inline_processing_status("Saving memory...")
            else:
                self._set_inline_processing_status(
                    f"ReAct Step {step_num}/{max_react_steps}: Executing '{current_tool_name}'..."
                )
                args_preview: str = json.dumps(current_args, ensure_ascii=False)
                self._ensure_active_ai_steps_card(
                    f"⚙ Tool Call: {current_tool_name}",
                    f"Arguments: {args_preview}",
                )

            result_data, persist_chat = tool_extractor.execute_tool(current_tool_name, current_args)
            self._executed_tools_in_turn.add(current_tool_name)
            self._executed_call_signatures.add(call_sig)
            self._tool_call_depth += 1

            if is_hidden_mem_tool and isinstance(result_data, dict) and result_data.get("status") == "success":
                mem_obj = dict(result_data.get("memory") or {})
                act_str = str(result_data.get("action", "created")).strip().lower()
                tags_joined = ", ".join(mem_obj.get("tags", [])) or "general"
                formatted_block = (
                    "<saved_memory>\n"
                    f"- Action: {act_str}\n"
                    f"- Summary: {mem_obj.get('summary', '')}\n"
                    f"- Details: {mem_obj.get('content', '')}\n"
                    f"- Tags: {tags_joined}\n"
                    "</saved_memory>"
                )
                self._pending_turn_saved_memories.append(
                    {
                        "action": act_str,
                        "memory": mem_obj,
                        "formatted_block": formatted_block,
                    }
                )

            if isinstance(result_data, dict) and str(result_data.get("status", "")).lower() == "error":
                any_tool_error = True
                last_error_msg = str(result_data.get("message", "Tool execution failed.")).strip()

            # Capture any downloaded web image paths returned by search_web_images or extension tools
            if isinstance(result_data, dict):
                tool_imgs = result_data.get("image_paths", [])
                if isinstance(tool_imgs, list):
                    for img_rel in tool_imgs:
                        clean_rel: str = str(img_rel or "").strip()
                        if clean_rel and clean_rel not in self._turn_collected_image_paths:
                            self._turn_collected_image_paths.append(clean_rel)

            if current_tool_name == "exit_app" or result_data.get("action") == "exit_app":
                self._is_processing = False
                self._set_send_button_running(False)
                self._set_inline_processing_status("")
                self._finalize_active_ai_steps(auto_collapse=True)
                self.app_exit_requested.emit()
                return

            if current_tool_name == "restart_app" or result_data.get("action") == "restart_app":
                self._is_processing = False
                self._set_send_button_running(False)
                self._set_inline_processing_status("")
                self._finalize_active_ai_steps(auto_collapse=True)
                self.app_restart_requested.emit()
                return

            action: str = str(result_data.get("action", ""))
            if action == "open_settings":
                focus_tab: str = str(result_data.get("focus_tab", "general"))
                QTimer.singleShot(100, lambda tab=focus_tab: self._open_settings_dialog(tab))
            elif action == "open_create_extension_wizard":
                QTimer.singleShot(100, self._open_create_extension_wizard)
            elif action == "reload_extensions":
                self.reload_extensions_requested.emit()
            elif action == "clear_chat_history":
                self._create_new_session()
                active_session = chat_session_manager.get_or_create_active_session()
                self._active_request_session_id = str(active_session.get("id", "")).strip()

            formatted_result: str = json.dumps(result_data, indent=4, ensure_ascii=False)
            if current_tool_name != "save_memory":
                self._ensure_active_ai_steps_card(
                    f"✓ Tool Output: {current_tool_name}",
                    formatted_result,
                )

            active_session["messages"].append({
                "role": "assistant",
                "model": selected_model,
                "content": "",
                "tool_calls": [
                    {
                        "function": {
                            "name": current_tool_name,
                            "arguments": current_args,
                        }
                    }
                ],
            })
            active_session["messages"].append({
                "role": "tool",
                "name": current_tool_name,
                "content": formatted_result,
            })

            if not persist_chat:
                should_keep_overlay = False

        chat_session_manager.save_session(active_session)
        if self._is_viewing_request_session():
            self._update_tool_pills(self._candidate_tool_names)

        if not should_keep_overlay:
            logger.info(f"Tool '{tool_name}' has persist_chat=False. Hiding chat window.")
            self._is_processing = False
            self._set_send_button_running(False)
            self._set_inline_processing_status("")
            self._finalize_active_ai_steps(auto_collapse=True)
            self.hide()
            return

        remaining_tool_names: List[str] = []
        if self._tool_call_depth < max_react_steps:
            remaining_tool_names = list(self._turn_tool_names)
        remaining_schemas: List[Dict[str, Any]] = tool_extractor.filter_schemas_by_names(remaining_tool_names)

        selected_model = get_configured_main_model(settings)
        self._active_request_model = selected_model
        if remaining_schemas:
            self._set_inline_processing_status(
                f"ReAct Step {self._tool_call_depth}/{max_react_steps}: Evaluating '{tool_name}' output..."
            )
        else:
            self._set_inline_processing_status(
                f"Reached ReAct step limit ({max_react_steps}); synthesizing final response..."
            )

        next_messages: List[Dict[str, Any]] = [
            m for m in active_session["messages"] if str(m.get("role", "")) not in ("memory_injection", "memory_saved", "clarification_form")
        ]
        if any_tool_error and remaining_schemas:
            recovery_hint: str = (
                f"[ReAct Observation Notice] The previous tool call returned an error ({last_error_msg}). "
                "Do NOT give up or ask the user to search manually. Reason about why it failed and immediately invoke "
                "'web_search' (with a clean search query) or another appropriate tool to fulfill the user's request."
            )
            next_messages.append({"role": "system", "content": recovery_hint})

        web_search_grounded: bool = bool(
            self._web_search_mode
            and searxng_manager.is_available()
            and not self._is_remote_mode()
        )
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=remaining_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=bool(self._tool_call_depth < max_react_steps and not self._is_remote_mode()),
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
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=remaining_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=bool(self._tool_call_depth < max_react_steps and not self._is_remote_mode()),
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

    def _on_remote_chat_completed(self, ok: bool, resp: Dict[str, Any], error: str) -> None:
        if self._user_stop_requested:
            return
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")

        if not ok or resp.get("status") != "success":
            err_msg: str = error or str(resp.get("message", "Remote chat execution failed."))
            self._add_message_bubble(
                "assistant",
                f"Remote Error ({self._target_machine_name}): {err_msg}",
                model_name=self._target_machine_name,
            )
            notification_manager.notify(
                title=f"Remote Command Failed ({self._target_machine_name})",
                message=err_msg,
                level="error",
                callback=self.bring_to_front,
            )
            return

        if self._remote_state is None:
            self._remote_state = {}
        if resp.get("session"):
            self._remote_state["active_session"] = resp["session"]
        if resp.get("sessions"):
            self._remote_state["sessions"] = resp["sessions"]

        self._candidate_tool_names = []
        self._update_tool_pills([])
        if resp.get("memories") is not None:
            self._remote_state["memories"] = list(resp.get("memories") or [])
        if self._remote_state.get("active_session"):
            self._session_injected_memories = dict(self._remote_state["active_session"].get("injected_memories") or {})
            self._render_transcript(self._remote_state["active_session"])
        self._refresh_memory_candidates_ui()
        self._refresh_session_list()

        if not self.isVisible() or not self.isActiveWindow():
            reply_preview: str = str(resp.get("reply", "")).strip()[:120]
            notification_manager.notify(
                title=f"{self._target_machine_name} finished",
                message=reply_preview or "Remote command completed.",
                level="notify",
                callback=self.bring_to_front,
            )

    def _maybe_schedule_tool_pruning(self, active_session: Dict[str, Any]) -> None:
        # Every N user messages (2N user+assistant messages), dispatches background SLM pruning of unreasonable tool groups
        if self._is_remote_mode():
            return
        session_id: str = str(active_session.get("id", "")).strip()
        if not session_id:
            return

        current_active: List[str] = tool_extractor.expand_tool_groups(
            list(active_session.get("active_tools", self._session_active_tools) or [])
        )
        if not current_active:
            return

        settings: Dict[str, Any] = load_settings()
        prune_interval: int = max(1, int(settings.get("tool_prune_interval", 3) or 3))
        messages: List[Dict[str, Any]] = list(active_session.get("messages", []) or [])
        user_msg_count: int = sum(
            1 for m in messages if str(m.get("role", "")).strip().lower() == "user"
        )
        last_pruned_count: int = int(active_session.get("last_pruned_user_count", 0) or 0)

        if (user_msg_count - last_pruned_count) < prune_interval:
            return

        # 1070 Ti VRAM Swap Guard: if <= 1 tool group is active, skip SLM swap and advance checkpoint
        tool_to_group, _ = tool_extractor.get_tool_group_mappings()
        active_groups: Set[str] = {
            tool_to_group.get(t, f"core:{t}") for t in current_active
        }
        if len(active_groups) <= 1:
            logger.debug(
                f"[Tier-2 SLM Pruner] Skipping VRAM model swap for session '{session_id}' at "
                f"user_turn={user_msg_count}: only {len(active_groups)} active group ({sorted(active_groups)})."
            )
            chat_session_manager.update_session_active_tools(
                session_id=session_id,
                active_tools=current_active,
                last_pruned_user_count=user_msg_count,
            )
            active_session["last_pruned_user_count"] = user_msg_count
            return

        # Collect the last N user messages and N assistant responses (up to 2N conversational messages)
        convo_messages: List[Dict[str, Any]] = [
            m
            for m in messages
            if str(m.get("role", "")).strip().lower() in ("user", "assistant")
            and str(m.get("content", "")).strip()
        ]
        chunk_size: int = prune_interval * 2
        message_chunk: List[Dict[str, Any]] = convo_messages[-chunk_size:]
        if not message_chunk:
            return

        slm_model: str = get_configured_slm_model(settings) or get_configured_main_model(settings)
        if not slm_model:
            return

        logger.debug(
            f"Scheduling background SLM tool pruning for session '{session_id}' at user_msg_count={user_msg_count} "
            f"(interval={prune_interval}, chunk_messages={len(message_chunk)}, active_tools={current_active})"
        )
        p_worker: ToolPruneWorker = ToolPruneWorker(
            session_id=session_id,
            message_chunk=message_chunk,
            active_tools=current_active,
            processed_user_count=user_msg_count,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=slm_model,
            parent=None,
        )
        self._register_worker(p_worker)
        self._current_prune_worker = p_worker
        p_worker.prune_completed.connect(self._on_tool_prune_completed)
        p_worker.start()

    def _on_tool_prune_completed(
        self,
        session_id: str,
        remaining_tools: List[str],
        dropped_tools: List[str],
        processed_user_count: int,
    ) -> None:
        # Persists pruned active_tools to disk and refreshes Right Pane pills if still on that session
        preserved_raw: List[str] = list(remaining_tools or [])
        keep_web_mode: bool = (
            not self._is_remote_mode()
            and chat_session_manager.active_session_id == session_id
            and self._web_search_mode
        )
        if not keep_web_mode and not self._is_remote_mode():
            disk_sess: Optional[Dict[str, Any]] = self._load_target_session_without_switching_view(session_id)
            keep_web_mode = bool(disk_sess and disk_sess.get("web_search_mode", False))
        if keep_web_mode and searxng_manager.is_available():
            for ws_tool in ("web_search", "fetch_webpage"):
                if ws_tool not in preserved_raw:
                    preserved_raw.append(ws_tool)
        clean_remaining: List[str] = tool_extractor.expand_tool_groups(preserved_raw)
        chat_session_manager.update_session_active_tools(
            session_id=session_id,
            active_tools=clean_remaining,
            last_pruned_user_count=processed_user_count,
        )
        if not self._is_remote_mode() and chat_session_manager.active_session_id == session_id:
            self._session_active_tools = list(clean_remaining)
            self._update_tool_pills(self._candidate_tool_names)
            if dropped_tools:
                logger.info(
                    f"Session '{session_id}' pruned unreasonable tools: {dropped_tools} -> active: {clean_remaining}"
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
