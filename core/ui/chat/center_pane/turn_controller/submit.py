from __future__ import annotations

import base64
import time
from typing import Any, Dict, List, Optional

from core.chat import (
    chat_session_manager,
    save_chat_code_bytes,
    save_chat_image_bytes,
    save_chat_pdf_bytes,
)
from core.logger import logger
from core.mesh.manager import mesh_manager
from core.mesh.workers import MeshRpcWorker
from core.notification import notification_manager
from core.searxng import searxng_manager
from core.settings import (
    get_configured_slm_model,
    get_configured_tool_filter_model,
    load_settings,
)
from core.toolextractor import SLMFilterWorker, tool_extractor


class TurnSubmitMixin:
    # User prompt submission, attachment handling, remote mesh dispatch, and Tier-0/Tier-1 routing

    def _on_user_submit(self) -> None:
        if self._is_processing:
            return
        self._user_stop_requested = False
        self._turn_start_ts = time.perf_counter()
        self._last_prompt_tokens = 0
        self._last_eval_tokens = 0

        user_text: str = self.input_field.text().strip()
        has_images: bool = len(self._pending_images) > 0
        has_pdfs: bool = len(self._pending_pdfs) > 0
        has_code: bool = len(self._pending_code_files) > 0

        if not user_text and not has_images and not has_pdfs and not has_code:
            logger.debug("[Submit] Ignored empty submission.")
            return

        logger.info(
            f"[Submit] New request: prompt_length={len(user_text)}, "
            f"images={len(self._pending_images)}, "
            f"pdfs={len(self._pending_pdfs)}, "
            f"code_files={len(self._pending_code_files)}, "
            f"remote={self._is_remote_mode()}, "
            f"workspace={self._workspace_mode}, "
            f"deep_research={self._deep_research_mode}"
        )

        if not has_images and not has_pdfs and not has_code and user_text.lower() in ("exit", "quit", ":q", "exit app"):
            logger.info(f"User requested exit via prompt: '{user_text}'")
            self.app_exit_requested.emit()
            return

        if has_images:
            logger.info("[Submit] Image attachments detected; validating VLM configuration.")
            checked_vlm: Optional[str] = self._ensure_vlm_configured()
            if checked_vlm is None:
                logger.warning("[Submit] Image submission cancelled: VLM is not configured.")
                return
            if not user_text:
                user_text = "Describe and analyze this image."
        elif has_pdfs and not user_text:
            user_text = "Summarize and analyze this PDF document."
        elif has_code and not user_text:
            user_text = "Review and analyze the attached code or text file(s)."

        remote_attachments: List[Dict[str, Any]] = []
        if self._is_remote_mode():
            for item in self._pending_images:
                raw_b: bytes = bytes(item.get("bytes", b"") or b"")
                if raw_b:
                    remote_attachments.append({
                        "kind": "image",
                        "label": str(item.get("label", "image.png")),
                        "ext": str(item.get("ext", "png")),
                        "data_b64": base64.b64encode(raw_b).decode("ascii"),
                    })
            for item in self._pending_pdfs:
                raw_b = bytes(item.get("bytes", b"") or b"")
                if raw_b:
                    remote_attachments.append({
                        "kind": "pdf",
                        "label": str(item.get("label", "document.pdf")),
                        "data_b64": base64.b64encode(raw_b).decode("ascii"),
                    })
            for item in self._pending_code_files:
                raw_b = bytes(item.get("bytes", b"") or b"")
                remote_attachments.append({
                    "kind": "code",
                    "label": str(item.get("label", "snippet.txt")),
                    "data_b64": base64.b64encode(raw_b).decode("ascii"),
                })

            logger.info(f"[Submit] Prepared {len(remote_attachments)} remote attachment(s).")

        saved_image_paths: List[str] = []
        if has_images and not self._is_remote_mode():
            for item in self._pending_images:
                saved_path: str = save_chat_image_bytes(
                    item["bytes"],
                    ext=str(item.get("ext", "png")),
                )
                saved_image_paths.append(saved_path)
            logger.info(f"[Submit] Saved {len(saved_image_paths)} local image attachment(s).")

        saved_pdf_paths: List[str] = []
        if has_pdfs and not self._is_remote_mode():
            for item in self._pending_pdfs:
                saved_pdf: str = save_chat_pdf_bytes(
                    item["bytes"],
                    original_name=str(item.get("label", "document.pdf")),
                )
                saved_pdf_paths.append(saved_pdf)
            logger.info(f"[Submit] Saved {len(saved_pdf_paths)} local PDF attachment(s).")

        saved_code_paths: List[str] = []
        if has_code and not self._is_remote_mode():
            for item in self._pending_code_files:
                saved_code: str = save_chat_code_bytes(
                    item["bytes"],
                    original_name=str(item.get("label", "snippet.txt")),
                )
                saved_code_paths.append(saved_code)
            logger.info(f"[Submit] Saved {len(saved_code_paths)} local code attachment(s).")

        if has_images or has_pdfs or has_code:
            self._clear_pending_attachments()
            logger.debug("[Submit] Cleared pending attachments.")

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
            code_paths=saved_code_paths,
        )

        if self._is_remote_mode():
            self._is_processing = True
            self._set_send_button_running(True)
            self._set_inline_processing_status(f"Running command on {self._target_machine_name} (encrypted RPC)...")

            remote_sess_id: str = ""
            if self._remote_state is not None:
                remote_sess_id = str(self._remote_state.get("active_session", {}).get("id", ""))

            remote_timeout: float = max(60.0, float(load_settings().get("mesh_rpc_timeout_sec", 600) or 600))

            logger.info(
                f"[Remote Chat] Dispatching request to '{self._target_machine_name}' "
                f"(session={remote_sess_id or 'new'}, attachments={len(remote_attachments)}, "
                f"timeout={remote_timeout}s)."
            )

            r_worker = MeshRpcWorker(
                mesh_manager,
                self._target_machine_id,
                "remote_chat",
                {
                    "prompt": user_text,
                    "session_id": remote_sess_id,
                    "attachments": remote_attachments,
                    "web_search": bool(self._web_search_mode),
                    "deep_research": bool(self._deep_research_mode),
                    "thinking_effort": str(getattr(self, "_thinking_effort", "low") or "low"),
                    "workspace_dir": str(self._workspace_dir or "") if self._workspace_mode else "",
                },
                timeout=remote_timeout,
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
        if saved_code_paths:
            user_msg_record["code_paths"] = saved_code_paths

        active_session["messages"].append(user_msg_record)
        self._pending_user_msg_index = len(active_session["messages"]) - 1
        chat_session_manager.save_session(active_session)

        logger.info(
            f"[Submit] Local session updated: session_id={self._active_request_session_id}, "
            f"message_index={self._pending_user_msg_index}."
        )

        if not has_images and not has_pdfs and self._workspace_mode:
            if not self._workspace_dir:
                logger.warning("[Workspace RAD] Request cancelled: no workspace directory selected.")
                notification_manager.notify(
                    title="Workspace Folder Required",
                    message="Select a workspace directory from the '+' menu before running Workspace RAD.",
                    level="warning",
                )
                return

            logger.info(f"[Workspace RAD] Dispatching request for workspace: {self._workspace_dir}")
            self._execute_workspace_rad(user_text, self._workspace_dir)
            return

        if not has_images and not has_pdfs and self._deep_research_mode:
            if not searxng_manager.is_available():
                logger.warning("[Deep Research] SearXNG unavailable; disabling Deep Research mode.")
                self._set_deep_research_mode(False)
                notification_manager.notify(
                    title="SearXNG Unavailable",
                    message="Enable and approve a SearXNG instance to use Deep Research.",
                    level="warning",
                )
            else:
                logger.info("[Deep Research] Dispatching research request.")
                self._execute_deep_research(user_text)
                return

        active_effort: str = str(getattr(self, "_thinking_effort", "low") or "low").strip().lower()
        if not has_images and not has_pdfs and active_effort in ("medium", "high", "xhigh"):
            logger.info(f"[Thinking Effort] Dispatching request with '{active_effort}' effort.")
            self._execute_thinking_effort(user_text, active_effort, active_session)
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

        if t0_conf in ("high", "none"):
            self.lbl_slm_status.setText("Tiered Routing: Ready")
            self._set_slm_status_dot("success")
            logger.info(
                f"[Tier-0 Router] Bypassing SLM; executing Main LLM with {len(t0_tools)} filtered tool(s)."
            )
            self._execute_main_llm_with_filtered_tools(user_text, t0_tools)
            return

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

        logger.info(
            f"[Tier-1 SLM Router] Starting router: model={router_model}, "
            f"context_length={len(last_assistant_ctx)}, "
            f"available_tools={len(summaries)}, partial_matches={len(t0_tools)}."
        )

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
