from __future__ import annotations
import json
import re
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.dependencies import notify_missing_dependency
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager
from core.settings import (
    get_configured_main_model,
    get_configured_slm_model,
    load_settings,
)


# Default persistent configuration schema for whatsapp_assist
DEFAULT_CONFIG: Dict[str, Any] = {
    "auto_start_on_active": True,
    "max_messages_per_chat": 150,
    "max_cached_chats": 120,
}

# Safe WhatsApp message chunk length
WHATSAPP_MAX_CHUNK_LEN: int = 3500


def get_userdata_dir() -> Path:
    return get_userdata_path("whatsapp_assist")


def get_config_path() -> Path:
    return get_userdata_dir() / "config.json"


def get_session_db_path() -> Path:
    return get_userdata_dir() / "session.db"


def get_messages_cache_path() -> Path:
    return get_userdata_dir() / "messages_cache.json"


def _normalize_identifier(raw: Any) -> str:
    text: str = str(raw or "").strip().lower()
    if not text:
        return ""
    if "@" in text:
        user_part, server_part = text.split("@", 1)
        user_part = user_part.split(":", 1)[0].strip()
        return f"{user_part}@{server_part.strip()}"
    digits: str = re.sub(r"[^0-9]", "", text)
    return digits or text


def _extract_digits(raw: Any) -> str:
    user_part: str = str(raw or "").split("@", 1)[0].split(":", 1)[0]
    return re.sub(r"[^0-9]", "", user_part)


def _format_jid_string(jid_obj: Any) -> str:
    if jid_obj is None:
        return ""
    if isinstance(jid_obj, str):
        return _normalize_identifier(jid_obj)
    user_attr: str = str(getattr(jid_obj, "User", "") or "").strip()
    server_attr: str = str(getattr(jid_obj, "Server", "") or "").strip()
    if user_attr and server_attr:
        return f"{user_attr.lower()}@{server_attr.lower()}"
    return _normalize_identifier(str(jid_obj))


def load_assist_config() -> Dict[str, Any]:
    cfg_path: Path = get_config_path()
    merged: Dict[str, Any] = dict(DEFAULT_CONFIG)
    if cfg_path.is_file():
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                disk_data: Any = json.load(fh)
            if isinstance(disk_data, dict):
                merged.update(disk_data)
        except Exception as exc:
            logger.error(f"[whatsapp_assist] Failed reading config.json: {exc}")
    else:
        save_assist_config(merged)

    merged["auto_start_on_active"] = bool(merged.get("auto_start_on_active", True))
    try:
        merged["max_messages_per_chat"] = max(20, min(500, int(merged.get("max_messages_per_chat", 150))))
    except Exception:
        merged["max_messages_per_chat"] = 150
    try:
        merged["max_cached_chats"] = max(10, min(500, int(merged.get("max_cached_chats", 120))))
    except Exception:
        merged["max_cached_chats"] = 120
    return merged


def save_assist_config(config: Dict[str, Any]) -> bool:
    cfg_path: Path = get_config_path()
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload: Dict[str, Any] = dict(DEFAULT_CONFIG)
        payload.update(config)
        payload["auto_start_on_active"] = bool(payload.get("auto_start_on_active", True))
        payload["max_messages_per_chat"] = max(20, min(500, int(payload.get("max_messages_per_chat", 150))))
        payload["max_cached_chats"] = max(10, min(500, int(payload.get("max_cached_chats", 120))))
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=4)
        return True
    except Exception as exc:
        logger.error(f"[whatsapp_assist] Failed saving config.json: {exc}")
        return False


def split_whatsapp_message(text: str, max_len: int = WHATSAPP_MAX_CHUNK_LEN) -> List[str]:
    clean: str = str(text or "").strip()
    if not clean:
        return ["(empty message)"]
    if len(clean) <= max_len:
        return [clean]
    chunks: List[str] = []
    remaining: str = clean
    while len(remaining) > max_len:
        split_at: int = remaining.rfind("\n", 0, max_len)
        if split_at < int(max_len * 0.4):
            split_at = remaining.rfind(" ", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def _extract_plain_message_text(ev: Any) -> str:
    # Extracts readable text, caption, or media indicator from a Neonize MessageEv payload
    msg_obj = getattr(ev, "Message", None)
    if msg_obj is None:
        return ""
    if getattr(msg_obj, "conversation", ""):
        return str(msg_obj.conversation).strip()
    if hasattr(msg_obj, "extendedTextMessage") and getattr(msg_obj.extendedTextMessage, "text", ""):
        return str(msg_obj.extendedTextMessage.text).strip()
    try:
        if hasattr(msg_obj, "HasField"):
            if msg_obj.HasField("imageMessage"):
                cap: str = str(getattr(msg_obj.imageMessage, "caption", "") or "").strip()
                return f"[Image] {cap}".strip()
            if msg_obj.HasField("videoMessage"):
                cap = str(getattr(msg_obj.videoMessage, "caption", "") or "").strip()
                return f"[Video] {cap}".strip()
            if msg_obj.HasField("documentMessage"):
                fname: str = str(getattr(msg_obj.documentMessage, "fileName", "document") or "document")
                cap = str(getattr(msg_obj.documentMessage, "caption", "") or "").strip()
                return f"[Document: {fname}] {cap}".strip()
            if msg_obj.HasField("audioMessage"):
                return "[Audio / Voice Note]"
            if msg_obj.HasField("stickerMessage"):
                return "[Sticker]"
    except Exception:
        return ""
    return ""


class WhatsAppAssistService:
    # Passive Neonize personal WhatsApp client caching chats & messages for on-command LLM actions
    def __init__(self) -> None:
        self._lock: threading.RLock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._client: Any = None
        self._running: bool = False
        self._connected: bool = False
        self._paired_jid: str = ""
        self._latest_qr: str = ""
        self._last_error: str = ""
        self._chats: Dict[str, Dict[str, Any]] = {}
        self._load_cache_from_disk()

    def _load_cache_from_disk(self) -> None:
        cache_path: Path = get_messages_cache_path()
        if not cache_path.is_file():
            return
        try:
            with open(cache_path, "r", encoding="utf-8") as fh:
                data: Any = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("chats"), dict):
                with self._lock:
                    self._chats = dict(data["chats"])
        except Exception as exc:
            logger.warning(f"[whatsapp_assist] Could not load messages_cache.json: {exc}")

    def _save_cache_to_disk(self) -> None:
        cache_path: Path = get_messages_cache_path()
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                payload: Dict[str, Any] = {
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                    "chats": self._chats,
                }
            tmp_path: Path = cache_path.with_suffix(".tmp")
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=4, ensure_ascii=False)
            tmp_path.replace(cache_path)
        except Exception as exc:
            logger.error(f"[whatsapp_assist] Failed saving messages_cache.json: {exc}")

    def record_message(
        self,
        chat_jid: str,
        chat_name: str,
        is_group: bool,
        sender_jid: str,
        sender_name: str,
        text: str,
        from_me: bool,
        timestamp: Optional[str] = None,
    ) -> None:
        # Records an incoming or outgoing WhatsApp message into the bounded local cache
        norm_chat: str = _normalize_identifier(chat_jid)
        clean_text: str = str(text or "").strip()
        if not norm_chat or not clean_text:
            return
        cfg: Dict[str, Any] = load_assist_config()
        max_per_chat: int = int(cfg.get("max_messages_per_chat", 150))
        max_chats: int = int(cfg.get("max_cached_chats", 120))
        now_ts: str = timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with self._lock:
            entry: Dict[str, Any] = self._chats.get(norm_chat, {})
            existing_name: str = str(entry.get("name", "")).strip()
            resolved_name: str = str(chat_name or "").strip() or existing_name or norm_chat
            messages: List[Dict[str, Any]] = list(entry.get("messages", []))
            messages.append(
                {
                    "timestamp": now_ts,
                    "sender_jid": _normalize_identifier(sender_jid),
                    "sender_name": str(sender_name or ("Me" if from_me else sender_jid)).strip(),
                    "from_me": bool(from_me),
                    "text": clean_text,
                }
            )
            if len(messages) > max_per_chat:
                messages = messages[-max_per_chat:]

            self._chats[norm_chat] = {
                "jid": norm_chat,
                "name": resolved_name,
                "is_group": bool(is_group),
                "last_updated": now_ts,
                "last_ts": time.time(),
                "messages": messages,
            }

            if len(self._chats) > max_chats:
                sorted_keys: List[str] = sorted(
                    self._chats.keys(),
                    key=lambda k: float(self._chats[k].get("last_ts", 0.0)),
                    reverse=True,
                )
                for stale_key in sorted_keys[max_chats:]:
                    self._chats.pop(stale_key, None)

        self._save_cache_to_disk()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            total_chats: int = len(self._chats)
            total_messages: int = sum(len(c.get("messages", [])) for c in self._chats.values())
            return {
                "status": "success",
                "running": self._running,
                "connected": self._connected,
                "paired_jid": self._paired_jid,
                "has_qr": bool(self._latest_qr),
                "latest_qr": self._latest_qr,
                "last_error": self._last_error,
                "session_db_exists": get_session_db_path().is_file(),
                "cached_chats": total_chats,
                "cached_messages": total_messages,
            }

    def start(self) -> Tuple[bool, str]:
        with self._lock:
            if self._running:
                return True, "WhatsApp Assistant is already running."

        try:
            from neonize.client import NewClient
        except ImportError:
            err_msg: str = "Missing Python library 'neonize'. Run: pip install neonize"
            notify_missing_dependency("neonize", feature_name="WhatsApp Assistant extension")
            with self._lock:
                self._last_error = err_msg
            return False, err_msg

        with self._lock:
            self._running = True
            self._connected = False
            self._last_error = ""
            self._latest_qr = ""

        self._thread = threading.Thread(
            target=self._run_neonize_client,
            args=(NewClient,),
            name="Ethorax-WhatsAppAssist",
            daemon=True,
        )
        self._thread.start()
        logger.info("[whatsapp_assist] Background Neonize assistant thread started.")
        return True, "WhatsApp Assistant starting (open Setup Wizard to scan QR if unpaired)."

    def stop(self) -> Tuple[bool, str]:
        with self._lock:
            client = self._client
            was_running: bool = self._running
            self._running = False
            self._connected = False
            self._latest_qr = ""

        if client is not None:
            try:
                if hasattr(client, "disconnect"):
                    client.disconnect()
            except Exception as exc:
                logger.debug(f"[whatsapp_assist] Disconnect notice: {exc}")

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=4.0)

        with self._lock:
            self._client = None
            self._thread = None

        if was_running:
            logger.info("[whatsapp_assist] Stopped WhatsApp Assistant service.")
            return True, "WhatsApp Assistant stopped."
        return True, "WhatsApp Assistant was already stopped."

    def restart(self) -> Tuple[bool, str]:
        self.stop()
        return self.start()

    def reset_session_for_qr(self) -> Tuple[bool, str]:
        # Clears session.db files and restarts Neonize so a fresh QR code is generated
        self.stop()
        db_path: Path = get_session_db_path()
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate: Path = Path(f"{db_path}{suffix}")
            if candidate.is_file():
                try:
                    candidate.unlink()
                    logger.info(f"[whatsapp_assist] Removed session file '{candidate.name}' for QR reset.")
                except Exception as exc:
                    logger.warning(f"[whatsapp_assist] Could not remove '{candidate}': {exc}")
        with self._lock:
            self._paired_jid = ""
            self._latest_qr = ""
            self._last_error = ""
        return self.start()

    def _run_neonize_client(self, new_client_cls: Any) -> None:
        try:
            from neonize.events import ConnectedEv, DisconnectedEv, MessageEv, PairStatusEv
        except Exception as exc:
            with self._lock:
                self._last_error = f"Neonize event import failed: {exc}"
                self._running = False
            logger.error(f"[whatsapp_assist] {self._last_error}")
            return

        db_path: Path = get_session_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        client = new_client_cls(str(db_path))
        service = self

        with self._lock:
            self._client = client

        def _on_qr(_client_ref: Any, data_qr: bytes) -> None:
            qr_text: str = (
                data_qr.decode("utf-8", errors="ignore")
                if isinstance(data_qr, (bytes, bytearray))
                else str(data_qr)
            )
            with service._lock:
                service._latest_qr = qr_text
                service._connected = False
            logger.info("[whatsapp_assist] New WhatsApp Assistant QR code received.")
            notification_manager.notify(
                title="WhatsApp Assistant QR Ready",
                message="Open WhatsApp Assistant Setup Wizard to scan the QR code.",
                level="notify",
            )

        try:
            client.event.qr(_on_qr)
        except Exception as qr_exc:
            logger.debug(f"[whatsapp_assist] QR hook notice: {qr_exc}")

        @client.event(ConnectedEv)
        def on_connected(_c: Any, _ev: Any) -> None:
            me_jid: str = ""
            try:
                me_info = _c.get_me()
                me_jid = _format_jid_string(getattr(me_info, "JID", None))
            except Exception:
                me_jid = "paired"
            with service._lock:
                service._connected = True
                service._latest_qr = ""
                service._paired_jid = me_jid
                service._last_error = ""
            logger.info(f"[whatsapp_assist] Connected as personal WhatsApp Assistant ({me_jid}).")

        @client.event(PairStatusEv)
        def on_pair_status(_c: Any, ev: Any) -> None:
            paired_id: str = _format_jid_string(getattr(ev, "ID", None))
            with service._lock:
                if paired_id:
                    service._paired_jid = paired_id
                service._latest_qr = ""
            logger.info(f"[whatsapp_assist] Paired personal WhatsApp account: {paired_id}")

        @client.event(DisconnectedEv)
        def on_disconnected(_c: Any, _ev: Any) -> None:
            with service._lock:
                service._connected = False
            logger.warning("[whatsapp_assist] Disconnected from WhatsApp.")

        @client.event(MessageEv)
        def on_message(_c: Any, ev: Any) -> None:
            # Passively capture both incoming and outgoing messages without auto-replying
            try:
                info = getattr(ev, "Info", None)
                if info is None:
                    return
                source = getattr(info, "MessageSource", None)
                if source is None:
                    return
                chat_jid: str = _format_jid_string(getattr(source, "Chat", None))
                sender_jid: str = _format_jid_string(getattr(source, "Sender", None) or getattr(source, "Chat", None))
                is_group: bool = bool(getattr(source, "IsGroup", False))
                from_me: bool = bool(getattr(source, "IsFromMe", False))
                push_name: str = str(getattr(info, "Pushname", "") or "").strip()
                text_body: str = _extract_plain_message_text(ev)
                if not text_body:
                    return

                chat_display: str = ""
                if is_group:
                    try:
                        grp_info = _c.get_group_info(getattr(source, "Chat", None))
                        chat_display = str(getattr(getattr(grp_info, "GroupName", None), "Name", "") or "").strip()
                    except Exception:
                        chat_display = ""
                elif not from_me and push_name:
                    chat_display = push_name

                sender_display: str = "Me" if from_me else (push_name or sender_jid)
                service.record_message(
                    chat_jid=chat_jid,
                    chat_name=chat_display,
                    is_group=is_group,
                    sender_jid=sender_jid,
                    sender_name=sender_display,
                    text=text_body,
                    from_me=from_me,
                )
            except Exception as exc:
                logger.debug(f"[whatsapp_assist] Passive message capture warning: {exc}")

        try:
            client.connect()
        except Exception as exc:
            err_msg: str = f"WhatsApp Assistant Neonize error: {exc}"
            with self._lock:
                self._last_error = err_msg
            logger.error(f"[whatsapp_assist] {err_msg}")
        finally:
            with self._lock:
                self._connected = False
                self._running = False
                self._client = None

    def _resolve_chat_entry(self, chat_query: str) -> Optional[Dict[str, Any]]:
        # Matches a cached chat by exact JID, phone digits, or fuzzy substring on display name
        q_raw: str = str(chat_query or "").strip()
        if not q_raw:
            return None
        q_low: str = q_raw.lower()
        q_norm: str = _normalize_identifier(q_raw)
        q_digits: str = _extract_digits(q_raw)

        with self._lock:
            if q_norm in self._chats:
                return dict(self._chats[q_norm])
            for chat_key, entry in self._chats.items():
                if q_digits and _extract_digits(chat_key) == q_digits:
                    return dict(entry)
            for entry in self._chats.values():
                if q_low == str(entry.get("name", "")).strip().lower():
                    return dict(entry)
            for entry in self._chats.values():
                name_low: str = str(entry.get("name", "")).lower()
                if q_low in name_low or q_low in str(entry.get("jid", "")).lower():
                    return dict(entry)
        return None

    def list_chats(self, limit: int = 20, search: str = "") -> Dict[str, Any]:
        safe_limit: int = max(1, min(100, int(limit or 20)))
        q_low: str = str(search or "").strip().lower()
        with self._lock:
            all_entries: List[Dict[str, Any]] = list(self._chats.values())

        all_entries.sort(key=lambda c: float(c.get("last_ts", 0.0)), reverse=True)
        out: List[Dict[str, Any]] = []
        for entry in all_entries:
            name_str: str = str(entry.get("name", ""))
            jid_str: str = str(entry.get("jid", ""))
            if q_low and q_low not in name_str.lower() and q_low not in jid_str.lower():
                continue
            msgs: List[Dict[str, Any]] = list(entry.get("messages", []))
            last_preview: str = str(msgs[-1].get("text", ""))[:120] if msgs else ""
            out.append(
                {
                    "jid": jid_str,
                    "name": name_str,
                    "is_group": bool(entry.get("is_group", False)),
                    "message_count": len(msgs),
                    "last_updated": str(entry.get("last_updated", "")),
                    "last_message": last_preview,
                }
            )
            if len(out) >= safe_limit:
                break

        return {
            "status": "success",
            "count": len(out),
            "chats": out,
        }

    def read_messages(self, chat_query: str, limit: int = 20) -> Dict[str, Any]:
        safe_limit: int = max(1, min(100, int(limit or 20)))
        entry: Optional[Dict[str, Any]] = self._resolve_chat_entry(chat_query)
        if entry is None:
            return {
                "status": "error",
                "message": f"No cached WhatsApp chat matched '{chat_query}'. Call wa_assist_list_chats to see available chats.",
            }
        msgs: List[Dict[str, Any]] = list(entry.get("messages", []))[-safe_limit:]
        return {
            "status": "success",
            "chat_jid": entry.get("jid", ""),
            "chat_name": entry.get("name", ""),
            "is_group": bool(entry.get("is_group", False)),
            "count": len(msgs),
            "messages": msgs,
        }

    def search_messages(self, query: str, chat_query: str = "", limit: int = 20) -> Dict[str, Any]:
        q_low: str = str(query or "").strip().lower()
        if not q_low:
            return {"status": "error", "message": "A search 'query' is required."}
        safe_limit: int = max(1, min(50, int(limit or 20)))

        target_chats: List[Dict[str, Any]] = []
        if str(chat_query or "").strip():
            matched = self._resolve_chat_entry(chat_query)
            if matched is None:
                return {"status": "error", "message": f"No cached WhatsApp chat matched '{chat_query}'."}
            target_chats = [matched]
        else:
            with self._lock:
                target_chats = list(self._chats.values())

        matches: List[Dict[str, Any]] = []
        for entry in target_chats:
            chat_name: str = str(entry.get("name", ""))
            chat_jid: str = str(entry.get("jid", ""))
            for msg in reversed(list(entry.get("messages", []))):
                text_str: str = str(msg.get("text", ""))
                sender_str: str = str(msg.get("sender_name", ""))
                if q_low in text_str.lower() or q_low in sender_str.lower():
                    matches.append(
                        {
                            "chat_jid": chat_jid,
                            "chat_name": chat_name,
                            "timestamp": msg.get("timestamp", ""),
                            "sender_name": sender_str,
                            "from_me": bool(msg.get("from_me", False)),
                            "text": text_str,
                        }
                    )
                    if len(matches) >= safe_limit:
                        break
            if len(matches) >= safe_limit:
                break

        return {
            "status": "success",
            "query": query,
            "count": len(matches),
            "matches": matches,
        }

    def summarize_chat(self, chat_query: str, limit: int = 30, focus: str = "") -> Dict[str, Any]:
        # Summarizes recent messages from a matched WhatsApp chat using Ethorax's configured SLM or Main LLM
        read_res: Dict[str, Any] = self.read_messages(chat_query=chat_query, limit=limit)
        if read_res.get("status") != "success":
            return read_res

        messages: List[Dict[str, Any]] = list(read_res.get("messages", []))
        if not messages:
            return {
                "status": "success",
                "chat_name": read_res.get("chat_name", ""),
                "summary": "No messages found in this chat yet.",
            }

        transcript_lines: List[str] = [
            f"[{m.get('timestamp', '')}] {m.get('sender_name', 'Unknown')}: {m.get('text', '')}"
            for m in messages
        ]
        transcript: str = "\n".join(transcript_lines)[-12000:]

        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        model_name: str = get_configured_slm_model(settings) or get_configured_main_model(settings)
        if not model_name:
            return {
                "status": "success",
                "chat_name": read_res.get("chat_name", ""),
                "message_count": len(messages),
                "transcript_excerpt": transcript,
                "summary": "No Ollama SLM/Main model configured; returning transcript excerpt.",
            }

        focus_hint: str = f"\nFocus specifically on: {focus.strip()}" if str(focus or "").strip() else ""
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Summarize this WhatsApp conversation clearly and concisely in Markdown with:\n"
                        "- Key Topics\n- Decisions / Action Items\n- Unanswered Questions (if any)"
                        + focus_hint
                    ),
                },
                {
                    "role": "user",
                    "content": f"Chat: {read_res.get('chat_name', '')}\n\n{transcript}",
                },
            ],
            "stream": False,
            "keep_alive": "5m",
            "options": {"temperature": 0.2, "num_ctx": 4096},
        }
        try:
            req = urllib.request.Request(
                f"http://{host}:{port}/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=60.0) as resp:
                parsed: Dict[str, Any] = dict(json.loads(resp.read().decode("utf-8")))
            summary_txt: str = str(parsed.get("message", {}).get("content", "")).strip()
            summary_txt = re.sub(r"<think>[\s\S]*?</think>", "", summary_txt, flags=re.IGNORECASE).strip()
            return {
                "status": "success",
                "chat_jid": read_res.get("chat_jid", ""),
                "chat_name": read_res.get("chat_name", ""),
                "message_count": len(messages),
                "model_used": model_name,
                "summary": summary_txt or "Could not generate summary.",
            }
        except Exception as exc:
            logger.warning(f"[whatsapp_assist] SLM summary failed ({exc}); returning raw transcript.")
            return {
                "status": "success",
                "chat_jid": read_res.get("chat_jid", ""),
                "chat_name": read_res.get("chat_name", ""),
                "message_count": len(messages),
                "summary": f"SLM summary unavailable ({exc}). Raw recent messages included.",
                "messages": messages,
            }

    def _build_target_jid(self, target: str) -> Tuple[Any, str, str, bool]:
        from neonize.utils.jid import build_jid

        resolved_entry: Optional[Dict[str, Any]] = self._resolve_chat_entry(target)
        if resolved_entry is not None:
            target_str: str = str(resolved_entry.get("jid", target))
            chat_name: str = str(resolved_entry.get("name", target_str))
            is_group: bool = bool(resolved_entry.get("is_group", target_str.endswith("@g.us")))
        else:
            target_str = str(target or "").strip()
            chat_name = target_str
            is_group = target_str.endswith("@g.us")

        if "@" in target_str:
            user_part, server_part = target_str.split("@", 1)
            return build_jid(user_part.strip(), server=server_part.strip()), target_str, chat_name, is_group
        digits: str = re.sub(r"[^0-9]", "", target_str)
        if not digits:
            raise ValueError(f"Could not resolve '{target}' to a valid phone number, JID, or cached chat name.")
        return build_jid(digits), f"{digits}@s.whatsapp.net", chat_name, False

    def send_message_sync(self, target: str, message_text: str) -> Dict[str, Any]:
        clean_target: str = str(target or "").strip()
        clean_msg: str = str(message_text or "").strip()
        if not clean_target or not clean_msg:
            return {"status": "error", "message": "Both 'target' and 'message' are required."}

        with self._lock:
            client = self._client
            connected = self._connected
            me_jid = self._paired_jid

        if not connected or client is None:
            return {
                "status": "error",
                "message": "WhatsApp Assistant is offline or unpaired. Open WhatsApp Assistant Setup Wizard to scan QR.",
            }

        try:
            jid_obj, norm_jid, chat_name, is_group = self._build_target_jid(clean_target)
            chunks: List[str] = split_whatsapp_message(clean_msg)
            for chunk in chunks:
                client.send_message(jid_obj, chunk)
            self.record_message(
                chat_jid=norm_jid,
                chat_name=chat_name,
                is_group=is_group,
                sender_jid=me_jid or "me",
                sender_name="Me",
                text=clean_msg,
                from_me=True,
            )
            return {
                "status": "success",
                "target_jid": norm_jid,
                "chat_name": chat_name,
                "message": f"Sent {len(chunks)} WhatsApp message chunk(s) to '{chat_name}' ({norm_jid}).",
            }
        except Exception as exc:
            logger.error(f"[whatsapp_assist] Failed sending message to '{clean_target}': {exc}")
            return {"status": "error", "message": f"Failed sending WhatsApp message: {exc}"}


# Global singleton WhatsApp Assistant service and active wizard window reference
whatsapp_assist_service: WhatsAppAssistService = WhatsAppAssistService()
_wizard_dialog: Optional[Any] = None


def on_active() -> None:
    cfg: Dict[str, Any] = load_assist_config()
    logger.info("[whatsapp_assist] Extension activated.")
    if cfg.get("auto_start_on_active", True) and get_session_db_path().is_file():
        ok, msg = whatsapp_assist_service.start()
        logger.info(f"[whatsapp_assist] Auto-start result: ok={ok} ({msg})")


def on_deactive() -> None:
    global _wizard_dialog
    whatsapp_assist_service.stop()
    if _wizard_dialog is not None:
        try:
            _wizard_dialog.close()
        except Exception:
            _wizard_dialog = None
        _wizard_dialog = None
    logger.info("[whatsapp_assist] Extension deactivated.")


def wa_assist_status(**_kwargs: Any) -> Dict[str, Any]:
    return whatsapp_assist_service.get_status()


def wa_assist_control(action: str = "start", **_kwargs: Any) -> Dict[str, Any]:
    clean_action: str = str(action or "start").strip().lower()
    if clean_action == "start":
        ok, msg = whatsapp_assist_service.start()
    elif clean_action == "stop":
        ok, msg = whatsapp_assist_service.stop()
    elif clean_action == "restart":
        ok, msg = whatsapp_assist_service.restart()
    elif clean_action == "reset_qr":
        ok, msg = whatsapp_assist_service.reset_session_for_qr()
    else:
        return {
            "status": "error",
            "message": f"Invalid action '{action}'. Use start, stop, restart, or reset_qr.",
        }
    return {"status": "success" if ok else "error", "action": clean_action, "message": msg}


def wa_assist_list_chats(limit: int = 20, search: str = "", **_kwargs: Any) -> Dict[str, Any]:
    return whatsapp_assist_service.list_chats(limit=limit, search=search)


def wa_assist_read_messages(chat_query: str = "", limit: int = 20, **_kwargs: Any) -> Dict[str, Any]:
    return whatsapp_assist_service.read_messages(chat_query=chat_query, limit=limit)


def wa_assist_summarize_chat(
    chat_query: str = "",
    limit: int = 30,
    focus: str = "",
    **_kwargs: Any,
) -> Dict[str, Any]:
    return whatsapp_assist_service.summarize_chat(chat_query=chat_query, limit=limit, focus=focus)


def wa_assist_search_messages(
    query: str = "",
    chat_query: str = "",
    limit: int = 20,
    **_kwargs: Any,
) -> Dict[str, Any]:
    return whatsapp_assist_service.search_messages(query=query, chat_query=chat_query, limit=limit)


def wa_assist_send_message(target: str = "", message: str = "", **_kwargs: Any) -> Dict[str, Any]:
    return whatsapp_assist_service.send_message_sync(target=target, message_text=message)


def open_whatsapp_assist_wizard(**_kwargs: Any) -> Dict[str, Any]:
    global _wizard_dialog
    try:
        from extensions.whatsapp_assist.gui import WhatsAppAssistWizardDialog

        if _wizard_dialog is None:
            _wizard_dialog = WhatsAppAssistWizardDialog(whatsapp_assist_service)
        _wizard_dialog.show()
        _wizard_dialog.raise_()
        _wizard_dialog.activateWindow()
        return {"status": "success", "message": "Opened WhatsApp Assistant Setup Wizard."}
    except Exception as exc:
        logger.error(f"[whatsapp_assist] Failed opening wizard GUI: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed opening WhatsApp Assistant Setup Wizard: {exc}"}


def execute(tool_name: str = "wa_assist_status", **kwargs: Any) -> Dict[str, Any]:
    dispatch_map: Dict[str, Callable[..., Dict[str, Any]]] = {
        "wa_assist_status": wa_assist_status,
        "wa_assist_control": wa_assist_control,
        "wa_assist_list_chats": wa_assist_list_chats,
        "wa_assist_read_messages": wa_assist_read_messages,
        "wa_assist_summarize_chat": wa_assist_summarize_chat,
        "wa_assist_search_messages": wa_assist_search_messages,
        "wa_assist_send_message": wa_assist_send_message,
        "open_whatsapp_assist_wizard": open_whatsapp_assist_wizard,
    }
    handler = dispatch_map.get(str(tool_name).strip(), wa_assist_status)
    return handler(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
