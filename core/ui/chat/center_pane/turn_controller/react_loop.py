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
    fix_mermaid_blocks,
)
from core.llm.ollama_workers import resolve_vram_aware_num_ctx
from core.logger import logger
from core.memory import collect_injection_for_prompt
from core.notification import notification_manager
from core.searxng import searxng_manager
from core.settings import get_configured_main_model, load_settings
from core.toolextractor import tool_extractor


class TurnReactLoopMixin:
    # Main LLM execution, ReAct completeness nudges, tool call dispatch, and response persistence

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
        latest_user_msg: Optional[Dict[str, Any]] = next(
            (m for m in reversed(history_messages) if str(m.get("role", "")).strip().lower() == "user"),
            None,
        )
        current_turn_has_images: bool = bool(latest_user_msg and latest_user_msg.get("image_paths"))
        current_turn_has_pdfs: bool = bool(latest_user_msg and latest_user_msg.get("pdf_paths"))

        persisted_tools: List[str] = list(active_session.get("active_tools", []) or [])
        merged_raw_tools: List[str] = list(persisted_tools)
        for t_name in tool_names:
            if t_name not in merged_raw_tools:
                merged_raw_tools.append(t_name)
        if current_turn_has_images:
            if "analyze_image" not in merged_raw_tools:
                merged_raw_tools.append("analyze_image")
        else:
            merged_raw_tools = [t for t in merged_raw_tools if t != "analyze_image"]
        if current_turn_has_pdfs:
            if "read_pdf" not in merged_raw_tools:
                merged_raw_tools.append("read_pdf")
        else:
            merged_raw_tools = [t for t in merged_raw_tools if t != "read_pdf"]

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
        selected_model: str = str(get_configured_main_model(settings) or "").strip()
        if not selected_model:
            self._on_chat_failed("No Main LLM model is configured in Settings -> AI & Ollama.")
            return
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

        active_effort: str = str(getattr(self, "_thinking_effort", "low") or "low").strip().lower()
        worker = OllamaChatWorker(
            messages=worker_messages,
            tools=filtered_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=not self._is_remote_mode(),
            think_mode=(active_effort != "off"),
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
        if self._react_nudge_count >= 1:
            return False

        settings: Dict[str, Any] = load_settings()
        max_react_steps: int = max(1, min(25, int(settings.get("react_max_steps", 6) or 6)))
        if self._tool_call_depth >= max_react_steps:
            return False

        active_session = self._load_target_session_without_switching_view(self._active_request_session_id)
        session_msgs: List[Dict[str, Any]] = list(active_session.get("messages", []) or [])
        latest_user_entry: Optional[Dict[str, Any]] = next(
            (m for m in reversed(session_msgs) if str(m.get("role", "")).strip().lower() == "user"),
            None,
        )
        has_any_image: bool = bool(latest_user_entry and latest_user_entry.get("image_paths"))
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
        active_effort_nudge: str = str(getattr(self, "_thinking_effort", "low") or "low").strip().lower()
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=focused_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            strict_tools_only=True,
            think_mode=(active_effort_nudge != "off"),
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
        fixed_text: str = fix_mermaid_blocks(text)
        assistant_image_paths, img_url_map = self._collect_response_images_with_map(fixed_text)
        for remote_u, local_rel in img_url_map.items():
            if remote_u and local_rel and remote_u in fixed_text:
                fixed_text = fixed_text.replace(remote_u, local_rel)
        self._turn_collected_image_paths = []
        self._clear_streaming_bubble()
        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()
        if not str(fixed_text or "").strip():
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
            "content": fixed_text,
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
                fixed_text,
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

            result_data, _ = tool_extractor.execute_tool(current_tool_name, current_args)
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

        chat_session_manager.save_session(active_session)
        if self._is_viewing_request_session():
            self._update_tool_pills(self._candidate_tool_names)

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
        active_effort_tool: str = str(getattr(self, "_thinking_effort", "low") or "low").strip().lower()
        worker = OllamaChatWorker(
            messages=next_messages,
            tools=remaining_schemas,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=selected_model,
            web_search_grounded=web_search_grounded,
            enable_ask_user=bool(self._tool_call_depth < max_react_steps and not self._is_remote_mode()),
            think_mode=(active_effort_tool != "off"),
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
