from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from core.chat import chat_session_manager
from core.logger import logger
from core.searxng import searxng_manager
from core.settings import get_configured_main_model, get_configured_slm_model, load_settings
from core.toolextractor import ToolPruneWorker, tool_extractor


class TurnPruningMixin:
    # Background SLM pruning of inactive session tool groups

    def _maybe_schedule_tool_pruning(self, active_session: Dict[str, Any]) -> None:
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
