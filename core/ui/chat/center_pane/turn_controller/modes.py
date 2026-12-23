from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from core.chat import ThinkingEffortWorker, chat_session_manager, fix_mermaid_blocks
from core.deep_research import DeepResearchWorker
from core.notification import notification_manager
from core.settings import get_configured_main_model, load_settings
from core.workspace.worker import WorkspaceAgentWorker


class TurnModesMixin:
    # Deep Research, Thinking Effort, Workspace RAD, and remote chat completion handlers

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

    def _on_thinking_status_updated(self, status_msg: str) -> None:
        self._set_inline_processing_status(status_msg)

    def _execute_thinking_effort(
        self,
        prompt: str,
        effort: str,
        active_session: Dict[str, Any],
    ) -> None:
        from core.chat import read_code_attachment_text

        self._is_processing = True
        self._set_send_button_running(True)
        settings: Dict[str, Any] = load_settings()
        main_model: str = str(get_configured_main_model(settings) or "").strip()
        if not main_model:
            self._on_chat_failed("No Main LLM model is configured in Settings -> AI & Ollama.")
            return
        self._active_request_model = f"{main_model} · {effort.upper()}"
        init_status: str = f"Thinking ({effort.upper()}): Starting stateful cycle pipeline..."
        self._set_inline_processing_status(init_status)
        self._ensure_active_ai_steps_card(f"🧠 Thinking Effort ({effort.upper()})", init_status)

        history_msgs: List[Dict[str, Any]] = []
        raw_msgs: List[Dict[str, Any]] = list(active_session.get("messages", []) or [])
        for m in raw_msgs:
            role_s: str = str(m.get("role", "")).strip().lower()
            if role_s in ("memory_injection", "memory_saved", "clarification_form"):
                continue
            item: Dict[str, Any] = dict(m)
            if role_s == "user" and m.get("code_paths"):
                blocks: List[str] = []
                for c_path in list(m.get("code_paths") or []):
                    code_txt, lang_tag, fname = read_code_attachment_text(str(c_path))
                    if code_txt:
                        blocks.append(f"Attached File `{fname}`:\n```{lang_tag}\n{code_txt}\n```")
                if blocks:
                    item["content"] = f"{str(item.get('content', '')).rstrip()}\n\n" + "\n\n".join(blocks)
            history_msgs.append(item)

        t_worker: ThinkingEffortWorker = ThinkingEffortWorker(
            prompt=prompt,
            effort=effort,
            conversation_messages=history_msgs,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=main_model,
            parent=None,
        )
        self._register_worker(t_worker)
        self._current_thinking_worker = t_worker
        t_worker.status_updated.connect(self._on_thinking_status_updated)
        t_worker.step_logged.connect(self._ensure_active_ai_steps_card)
        t_worker.token_streamed.connect(self._on_llm_token_streamed)
        t_worker.thinking_extracted.connect(self._on_llm_thinking_extracted)
        t_worker.token_usage_updated.connect(self._on_llm_token_usage_updated)
        t_worker.response_ready.connect(self._on_thinking_response_ready)
        t_worker.request_failed.connect(self._on_chat_failed)
        t_worker.start()

    def _on_thinking_response_ready(self, text: str) -> None:
        if self._user_stop_requested:
            return
        if self._current_thinking_worker is not None:
            for extra_p in self._current_thinking_worker.get_collected_image_paths():
                if extra_p not in self._turn_collected_image_paths:
                    self._turn_collected_image_paths.append(extra_p)
        self._react_nudge_count = 99
        self._on_llm_response(text)

    def _on_workspace_status_updated(self, status_msg: str) -> None:
        self._set_inline_processing_status(status_msg)

    def _execute_workspace_rad(self, prompt: str, workspace_dir: str) -> None:
        self._is_processing = True
        self._set_send_button_running(True)
        settings: Dict[str, Any] = load_settings()
        main_model: str = get_configured_main_model(settings)
        self._active_request_model = f"{main_model or 'qwen3:8b'} · Workspace"
        init_status: str = "Workspace Step 1/6 · Scanning workspace tree..."
        self._set_inline_processing_status(init_status)
        self._ensure_active_ai_steps_card("🛠️ Workspace RAD Started", f"Target: {workspace_dir}")

        w_worker: WorkspaceAgentWorker = WorkspaceAgentWorker(
            workspace_dir=workspace_dir,
            requirement_prompt=prompt,
            host=str(settings.get("ollama_host", "127.0.0.1")),
            port=int(settings.get("ollama_port", 11434)),
            model_name=main_model,
            parent=None,
        )
        self._register_worker(w_worker)
        self._current_workspace_worker = w_worker
        w_worker.status_updated.connect(self._on_workspace_status_updated)
        w_worker.step_logged.connect(self._ensure_active_ai_steps_card)
        w_worker.thinking_extracted.connect(self._on_llm_thinking_extracted)
        w_worker.token_usage_updated.connect(self._on_llm_token_usage_updated)
        w_worker.workspace_completed.connect(self._on_workspace_completed)
        w_worker.request_failed.connect(self._on_chat_failed)
        w_worker.start()

    def _on_workspace_completed(
        self,
        final_status: str,
        report_markdown: str,
        _meta: Dict[str, Any],
    ) -> None:
        if self._user_stop_requested:
            return
        self._is_processing = False
        self._set_send_button_running(False)
        self._set_inline_processing_status("")

        elapsed_sec: Optional[float] = None
        if self._turn_start_ts > 0.0:
            elapsed_sec = round(max(0.0, time.perf_counter() - self._turn_start_ts), 2)
            self._turn_start_ts = 0.0

        steps_snapshot: List[Dict[str, str]] = self._finalize_active_ai_steps(auto_collapse=True)
        fixed_report: str = fix_mermaid_blocks(str(report_markdown or "").strip() or f"Workspace finished: {final_status}")
        used_model: str = self._active_request_model or get_configured_main_model()
        req_sid: str = self._active_request_session_id
        viewing_same: bool = self._is_viewing_request_session()

        target_session = self._load_target_session_without_switching_view(req_sid)
        assistant_record: Dict[str, Any] = {
            "role": "assistant",
            "model": used_model,
            "content": fixed_report,
        }
        if elapsed_sec is not None:
            assistant_record["duration_sec"] = elapsed_sec
        if steps_snapshot:
            assistant_record["ai_steps"] = steps_snapshot
        target_session["messages"].append(assistant_record)
        saved_idx: int = len(target_session["messages"]) - 1
        chat_session_manager.save_session(target_session)
        self._active_request_session_id = ""

        if viewing_same:
            self._add_message_bubble(
                "assistant",
                fixed_report,
                model_name=used_model,
                msg_index=saved_idx,
                duration_sec=elapsed_sec,
            )
        self._maybe_auto_rename_session_after_first_reply(target_session)

        lvl: str = "notify" if final_status == "SUCCESS" else "warning"
        notification_manager.notify(
            title=f"Workspace RAD: {final_status}",
            message=f"Finished workspace run ({final_status}).",
            level=lvl,
            callback=self.bring_to_front,
        )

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
