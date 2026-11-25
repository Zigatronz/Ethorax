from __future__ import annotations
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from core.llm.attachments import ATTACHMENTS_DIR, HISTORY_DIR, to_ethorax_relative_path
from core.llm.ollama_workers import build_default_system_prompt
from core.logger import logger
from core.ui.settings.config_store import get_configured_main_model, load_settings


class ChatSessionManager:
    def __init__(self) -> None:
        self.active_session_id: Optional[str] = None
        self.current_messages: List[Dict[str, Any]] = []

    def get_or_create_active_session(self) -> Dict[str, Any]:
        # Guarantees that active_session_id is always valid and loaded
        if self.active_session_id and self.active_session_id.strip():
            target_file: Path = HISTORY_DIR / f"{self.active_session_id}.json"
            if target_file.is_file():
                loaded = self.load_session(self.active_session_id)
                if loaded is not None:
                    return loaded

        sessions: List[Dict[str, Any]] = self.list_sessions()
        if sessions:
            first_id: str = str(sessions[0]["id"])
            loaded = self.load_session(first_id)
            if loaded is not None:
                self.active_session_id = first_id
                return loaded

        return self.create_new_session()

    def create_new_session(self) -> Dict[str, Any]:
        # Generates a brand new chat session with a unique UUID and current model
        session_id: str = f"session_{uuid.uuid4().hex[:8]}"
        now_iso: str = datetime.now().isoformat()
        settings: Dict[str, Any] = load_settings()
        current_model: str = get_configured_main_model(settings)
        session_data: Dict[str, Any] = {
            "id": session_id,
            "title": "New Conversation",
            "model": current_model,
            "created_at": now_iso,
            "updated_at": now_iso,
            "active_tools": [],
            "last_pruned_user_count": 0,
            "web_search_mode": False,
            "last_prompt_tokens": 0,
            "last_max_ctx": 0,
            "messages": [
                {
                    "role": "system",
                    "content": build_default_system_prompt(),
                }
            ],
        }
        self.active_session_id = session_id
        self.current_messages = session_data["messages"]
        self.save_session(session_data)
        logger.info(f"Created new session '{session_id}' (model: {current_model})")
        return session_data

    def load_session(self, session_id: Optional[str]) -> Optional[Dict[str, Any]]:
        # Guard against empty, None, or whitespace-only session IDs
        if not session_id or not str(session_id).strip():
            logger.debug("load_session called with empty session_id; resolving or creating active session")
            return self.get_or_create_active_session()

        clean_id: str = str(session_id).strip()
        file_path: Path = HISTORY_DIR / f"{clean_id}.json"

        if not file_path.is_file():
            logger.warning(f"Session file not found on disk: {file_path}")
            return None

        try:
            with open(file_path, "r", encoding="utf-8") as file_handle:
                data: Dict[str, Any] = json.load(file_handle)
                data.setdefault("active_tools", [])
                data.setdefault("last_pruned_user_count", 0)
                data.setdefault("web_search_mode", False)
                data.setdefault("last_prompt_tokens", 0)
                data.setdefault("last_max_ctx", 0)
                self.active_session_id = clean_id
                self.current_messages = data.get("messages", [])
                logger.info(f"Loaded session '{clean_id}' ({len(self.current_messages)} messages)")
                return data
        except Exception as exc:
            logger.error(f"Failed to load session '{clean_id}': {exc}")
            return None

    def is_session_unused_empty(self, session_data: Dict[str, Any]) -> bool:
        # Returns True if a session has no user, assistant, or tool messages yet
        messages: List[Dict[str, Any]] = list(session_data.get("messages", []) or [])
        non_system: List[Dict[str, Any]] = [
            m for m in messages if str(m.get("role", "")).strip().lower() != "system"
        ]
        return len(non_system) == 0

    def get_or_create_fresh_empty_session(self) -> Dict[str, Any]:
        # Reuses an existing unused empty session so 'new_chat_on_open' never spams duplicate empty sessions
        if self.active_session_id and self.active_session_id.strip():
            current = self.load_session(self.active_session_id)
            if current is not None and self.is_session_unused_empty(current):
                logger.debug(
                    f"Reusing already active empty session '{current.get('id')}' instead of creating a duplicate."
                )
                return current

        for meta in self.list_sessions():
            s_id: str = str(meta.get("id", "")).strip()
            if not s_id:
                continue
            file_path: Path = HISTORY_DIR / f"{s_id}.json"
            if not file_path.is_file():
                continue
            try:
                with open(file_path, "r", encoding="utf-8") as fh:
                    disk_data: Dict[str, Any] = json.load(fh)
                if self.is_session_unused_empty(disk_data):
                    self.active_session_id = s_id
                    self.current_messages = disk_data.get("messages", [])
                    logger.debug(
                        f"Reusing existing unused empty session '{s_id}' for new_chat_on_open."
                    )
                    return disk_data
            except Exception:
                continue

        return self.create_new_session()

    def save_session(self, session_data: Dict[str, Any]) -> None:
        # Writes the conversation session to disk in userdata/history/ with strictly relative image paths
        session_id: str = str(session_data.get("id", "")).strip()
        if not session_id or session_id == "session_unnamed":
            session_id = f"session_{uuid.uuid4().hex[:8]}"
            session_data["id"] = session_id
            self.active_session_id = session_id

        # Enforce strictly relative paths within Ethorax folder scope before writing JSON
        for msg in session_data.get("messages", []):
            if isinstance(msg, dict) and isinstance(msg.get("image_paths"), list):
                msg["image_paths"] = [
                    to_ethorax_relative_path(p_item)
                    for p_item in msg["image_paths"]
                    if str(p_item or "").strip()
                ]
            if isinstance(msg, dict) and isinstance(msg.get("pdf_paths"), list):
                msg["pdf_paths"] = [
                    to_ethorax_relative_path(p_item)
                    for p_item in msg["pdf_paths"]
                    if str(p_item or "").strip()
                ]

        file_path: Path = HISTORY_DIR / f"{session_id}.json"
        try:
            session_data["updated_at"] = datetime.now().isoformat()
            with open(file_path, "w", encoding="utf-8") as file_handle:
                json.dump(session_data, file_handle, indent=4)
            logger.debug(f"Saved session '{session_id}' to {to_ethorax_relative_path(file_path)}")
        except Exception as exc:
            logger.error(f"Failed to save session '{session_id}': {exc}")

    def rename_session(self, session_id: str, new_title: str) -> bool:
        # Renames an existing session and saves it to disk
        clean_title: str = new_title.strip()
        if not session_id or not clean_title:
            return False
        data: Optional[Dict[str, Any]] = self.load_session(session_id)
        if data is None:
            return False
        data["title"] = clean_title
        self.save_session(data)
        logger.info(f"Renamed session '{session_id}' to '{clean_title}'")
        return True

    def list_sessions(self) -> List[Dict[str, Any]]:
        # Returns metadata for all saved history sessions sorted by most recent
        sessions: List[Dict[str, Any]] = []
        if not HISTORY_DIR.is_dir():
            return sessions

        for json_file in HISTORY_DIR.glob("*.json"):
            if not json_file.stem or json_file.stem == "":
                continue
            try:
                with open(json_file, "r", encoding="utf-8") as file_handle:
                    data: Dict[str, Any] = json.load(file_handle)
                    s_id: str = str(data.get("id", json_file.stem))
                    messages: List[Dict[str, Any]] = list(data.get("messages", []) or [])
                    sessions.append({
                        "id": s_id,
                        "title": data.get("title", "Untitled Session"),
                        "model": data.get("model", ""),
                        "created_at": data.get("created_at", ""),
                        "updated_at": data.get("updated_at", ""),
                        "message_count": len(messages),
                        "is_active": s_id == self.active_session_id,
                    })
            except Exception:
                continue

        sessions.sort(key=lambda s: str(s.get("updated_at", "")), reverse=True)
        return sessions

    def get_session_info(self, session_id: str = "") -> Optional[Dict[str, Any]]:
        # Returns detailed metadata and summary statistics for a specific session (or active session)
        target_id: str = str(session_id or "").strip() or str(self.active_session_id or "").strip()
        if not target_id:
            active_data: Dict[str, Any] = self.get_or_create_active_session()
            target_id = str(active_data.get("id", ""))
        file_path: Path = HISTORY_DIR / f"{target_id}.json"
        if not file_path.is_file():
            return None
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                data: Dict[str, Any] = json.load(fh)
            messages: List[Dict[str, Any]] = list(data.get("messages", []) or [])
            user_count: int = sum(1 for m in messages if m.get("role") == "user")
            assistant_count: int = sum(
                1 for m in messages if m.get("role") == "assistant" and str(m.get("content", "")).strip()
            )
            tool_count: int = sum(1 for m in messages if m.get("role") == "tool")
            image_paths: List[str] = []
            for m in messages:
                for img_p in list(m.get("image_paths", []) or []):
                    rel_p: str = to_ethorax_relative_path(img_p)
                    if rel_p:
                        image_paths.append(rel_p)
            return {
                "id": str(data.get("id", target_id)),
                "title": str(data.get("title", "Untitled Session")),
                "model": str(data.get("model", "")),
                "created_at": str(data.get("created_at", "")),
                "updated_at": str(data.get("updated_at", "")),
                "is_active": str(data.get("id", target_id)) == self.active_session_id,
                "message_count": len(messages),
                "user_message_count": user_count,
                "assistant_message_count": assistant_count,
                "tool_message_count": tool_count,
                "image_count": len(image_paths),
                "image_paths": image_paths,
                "history_file": to_ethorax_relative_path(file_path),
            }
        except Exception as exc:
            logger.error(f"Failed to read session info for '{target_id}': {exc}")
            return None

    def cleanup_unused_attachments(self) -> int:
        # Deletes files in userdata/history/attachments/ that are no longer referenced by any saved session
        if not ATTACHMENTS_DIR.is_dir():
            return 0

        referenced_names: Set[str] = set()
        referenced_rel_paths: Set[str] = set()
        if HISTORY_DIR.is_dir():
            for json_file in HISTORY_DIR.glob("*.json"):
                try:
                    with open(json_file, "r", encoding="utf-8") as fh:
                        data: Dict[str, Any] = json.load(fh)
                    for msg in list(data.get("messages", []) or []):
                        if not isinstance(msg, dict):
                            continue
                        for raw_p in list(msg.get("image_paths", []) or []):
                            rel_p: str = to_ethorax_relative_path(raw_p)
                            if rel_p:
                                referenced_rel_paths.add(rel_p)
                                referenced_names.add(Path(rel_p).name)
                        for raw_pdf in list(msg.get("pdf_paths", []) or []):
                            rel_pdf: str = to_ethorax_relative_path(raw_pdf)
                            if rel_pdf:
                                referenced_rel_paths.add(rel_pdf)
                                referenced_names.add(Path(rel_pdf).name)
                except Exception as exc:
                    logger.debug(
                        f"Skipping unreadable session file during attachment cleanup '{json_file.name}': {exc}"
                    )
                    continue

        removed_count: int = 0
        for item in ATTACHMENTS_DIR.iterdir():
            if not item.is_file():
                continue
            item_rel: str = to_ethorax_relative_path(item)
            if item_rel in referenced_rel_paths or item.name in referenced_names:
                continue
            try:
                item.unlink()
                removed_count += 1
                logger.info(f"Removed orphaned chat attachment: {item_rel}")
            except Exception as exc:
                logger.warning(f"Failed to delete unused attachment '{item_rel}': {exc}")

        if removed_count > 0:
            logger.info(f"Cleaned up {removed_count} unused attachment file(s) from userdata/history/attachments/.")
        return removed_count

    def branch_session(
        self,
        source_session_id: str,
        up_to_message_index: int,
    ) -> Optional[Dict[str, Any]]:
        # Creates a forked conversation session containing messages [0..up_to_message_index] inclusive
        clean_src: str = str(source_session_id or "").strip()
        if not clean_src:
            return None
        file_path: Path = HISTORY_DIR / f"{clean_src}.json"
        if not file_path.is_file():
            return None
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                src_data: Dict[str, Any] = json.load(fh)
        except Exception as exc:
            logger.error(f"Failed reading source session '{clean_src}' for branching: {exc}")
            return None

        src_messages: List[Dict[str, Any]] = list(src_data.get("messages", []) or [])
        if not src_messages:
            return None

        clamped_end: int = max(0, min(len(src_messages) - 1, int(up_to_message_index)))
        branched_messages: List[Dict[str, Any]] = json.loads(
            json.dumps(src_messages[: clamped_end + 1])
        )
        orig_title: str = str(src_data.get("title", "Conversation")).strip() or "Conversation"
        base_title: str = re.sub(r"\s*\(Branch(?:\s+\d+)?\)$", "", orig_title).strip() or orig_title
        new_id: str = f"session_{uuid.uuid4().hex[:8]}"
        now_iso: str = datetime.now().isoformat()

        branched_data: Dict[str, Any] = {
            "id": new_id,
            "title": f"{base_title} (Branch)",
            "model": str(src_data.get("model", "") or get_configured_main_model(load_settings())),
            "created_at": now_iso,
            "updated_at": now_iso,
            "branched_from": clean_src,
            "active_tools": list(src_data.get("active_tools", []) or []),
            "last_pruned_user_count": int(src_data.get("last_pruned_user_count", 0) or 0),
            "web_search_mode": bool(src_data.get("web_search_mode", False)),
            "last_prompt_tokens": int(src_data.get("last_prompt_tokens", 0) or 0),
            "last_max_ctx": int(src_data.get("last_max_ctx", 0) or 0),
            "messages": branched_messages,
        }
        self.active_session_id = new_id
        self.current_messages = branched_data["messages"]
        self.save_session(branched_data)
        logger.info(
            f"Branched session '{clean_src}' at message index {clamped_end} -> new session '{new_id}'"
        )
        return branched_data

    def update_session_active_tools(
        self,
        session_id: str,
        active_tools: List[str],
        last_pruned_user_count: Optional[int] = None,
    ) -> bool:
        # Atomically updates a session's persisted active_tools list on disk without changing active_session_id
        clean_id: str = str(session_id or "").strip()
        if not clean_id:
            return False
        file_path: Path = HISTORY_DIR / f"{clean_id}.json"
        if not file_path.is_file():
            return False
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                data: Dict[str, Any] = json.load(fh)
            data["active_tools"] = [str(t).strip() for t in (active_tools or []) if str(t).strip()]
            if last_pruned_user_count is not None:
                data["last_pruned_user_count"] = int(last_pruned_user_count)
            self.save_session(data)
            return True
        except Exception as exc:
            logger.error(f"Failed to update active_tools for session '{clean_id}': {exc}")
            return False

    def update_session_web_search_mode(
        self,
        session_id: str,
        enabled: bool,
    ) -> bool:
        # Persists the AI Web Search (SearXNG) grounding toggle for the given session on disk
        clean_id: str = str(session_id or "").strip()
        if not clean_id:
            return False
        file_path: Path = HISTORY_DIR / f"{clean_id}.json"
        if not file_path.is_file():
            return False
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                data: Dict[str, Any] = json.load(fh)
            data["web_search_mode"] = bool(enabled)
            self.save_session(data)
            return True
        except Exception as exc:
            logger.error(f"Failed to update web_search_mode for session '{clean_id}': {exc}")
            return False

    def delete_session(self, session_id: str) -> bool:
        # Removes a session file from disk, cleans up orphaned attachments, and switches active session if needed
        if not session_id or not str(session_id).strip():
            return False
        file_path: Path = HISTORY_DIR / f"{session_id}.json"
        if file_path.is_file():
            try:
                file_path.unlink()
                logger.info(f"Deleted session '{session_id}'")
                self.cleanup_unused_attachments()
                if self.active_session_id == session_id:
                    self.active_session_id = None
                    self.get_or_create_active_session()
                return True
            except Exception as exc:
                logger.error(f"Failed to delete session '{session_id}': {exc}")
        return False


# Global singleton session manager instance
chat_session_manager: ChatSessionManager = ChatSessionManager()
