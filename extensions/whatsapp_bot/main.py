from __future__ import annotations
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core.chat import (
    _extract_text_tool_calls,
    _normalize_single_tool_call,
    _normalize_tool_arguments,
    format_system_date_context,
    resolve_ethorax_path,
    save_chat_image_bytes,
    save_chat_pdf_bytes,
)
from core.deep_research import deep_research_engine
from core.dependencies import notify_missing_dependency
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager
from core.searxng import searxng_manager
from core.settings import (
    get_configured_main_model,
    get_configured_tool_filter_model,
    get_configured_vlm_model,
    load_settings,
)
from core.toolextractor import (
    _extract_semantic_keyword_tools,
    is_ui_bound_tool,
    tool_extractor,
)


# Default persistent configuration schema for whatsapp_bot
DEFAULT_CONFIG: Dict[str, Any] = {
    "pair_phone_number": "",
    "command_prefix": "!",
    "allow_dm": True,
    "allow_groups": False,
    "allowed_group_jids": [],
    "admin_jids": [],
    "member_jids": [],
    "max_history_turns": 10,
    "auto_start_on_active": True,
}

# Access-denied reply for unauthorized users
ACCESS_DENIED_MESSAGE: str = "Access denied: You do not have permission to use Ethorax resources."

# Maximum ReAct tool-chaining steps per WhatsApp turn
MAX_TOOL_CHAIN_STEPS: int = 4

# Safe WhatsApp message chunk size
WHATSAPP_MAX_CHUNK_LEN: int = 3500


def get_userdata_dir() -> Path:
    return get_userdata_path("whatsapp_bot")


def get_config_path() -> Path:
    return get_userdata_dir() / "config.json"


def get_session_db_path() -> Path:
    return get_userdata_dir() / "session.db"


def _normalize_identifier(raw: Any) -> str:
    # Normalizes phone numbers or WhatsApp JIDs cleanly for RBAC comparison
    text: str = str(raw or "").strip().lower()
    if not text:
        return ""
    if "@" in text:
        user_part, server_part = text.split("@", 1)
        # Strip device suffix like :12 from multi-device JIDs
        user_part = user_part.split(":", 1)[0].strip()
        return f"{user_part}@{server_part.strip()}"
    digits: str = re.sub(r"[^0-9]", "", text)
    return digits or text


def _extract_digits(raw: Any) -> str:
    user_part: str = str(raw or "").split("@", 1)[0].split(":", 1)[0]
    return re.sub(r"[^0-9]", "", user_part)


def _normalize_id_list(raw_list: Any) -> List[str]:
    cleaned: List[str] = []
    seen: Set[str] = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            val: str = _normalize_identifier(item)
            if val and val not in seen:
                seen.add(val)
                cleaned.append(val)
    return cleaned


def load_bot_config() -> Dict[str, Any]:
    # Loads config.json from userdata/extensions/whatsapp_bot/ with default fallback
    cfg_path: Path = get_config_path()
    merged: Dict[str, Any] = dict(DEFAULT_CONFIG)
    if cfg_path.is_file():
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                disk_data: Any = json.load(fh)
            if isinstance(disk_data, dict):
                merged.update(disk_data)
        except Exception as exc:
            logger.error(f"[whatsapp_bot] Failed reading config.json: {exc}", exc_info=True)
    else:
        save_bot_config(merged)

    merged["pair_phone_number"] = re.sub(r"[^0-9]", "", str(merged.get("pair_phone_number", "")))
    merged["command_prefix"] = str(merged.get("command_prefix", "!")).strip() or "!"
    merged["allow_dm"] = bool(merged.get("allow_dm", True))
    merged["allow_groups"] = bool(merged.get("allow_groups", False))
    merged["allowed_group_jids"] = _normalize_id_list(merged.get("allowed_group_jids", []))
    merged["admin_jids"] = _normalize_id_list(merged.get("admin_jids", []))
    merged["member_jids"] = _normalize_id_list(merged.get("member_jids", []))
    try:
        merged["max_history_turns"] = max(1, min(40, int(merged.get("max_history_turns", 10))))
    except Exception:
        merged["max_history_turns"] = 10
    merged["auto_start_on_active"] = bool(merged.get("auto_start_on_active", True))
    return merged


def save_bot_config(config: Dict[str, Any]) -> bool:
    # Persists config.json with 4-space JSON indentation
    cfg_path: Path = get_config_path()
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload: Dict[str, Any] = dict(DEFAULT_CONFIG)
        payload.update(config)
        payload["pair_phone_number"] = re.sub(r"[^0-9]", "", str(payload.get("pair_phone_number", "")))
        payload["command_prefix"] = str(payload.get("command_prefix", "!")).strip() or "!"
        payload["allow_dm"] = bool(payload.get("allow_dm", True))
        payload["allow_groups"] = bool(payload.get("allow_groups", False))
        payload["allowed_group_jids"] = _normalize_id_list(payload.get("allowed_group_jids", []))
        payload["admin_jids"] = _normalize_id_list(payload.get("admin_jids", []))
        payload["member_jids"] = _normalize_id_list(payload.get("member_jids", []))
        payload["max_history_turns"] = max(1, min(40, int(payload.get("max_history_turns", 10))))
        payload["auto_start_on_active"] = bool(payload.get("auto_start_on_active", True))
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=4)
        logger.info(
            f"[whatsapp_bot] Saved config.json (admins={len(payload['admin_jids'])}, "
            f"members={len(payload['member_jids'])}, groups={len(payload['allowed_group_jids'])})"
        )
        return True
    except Exception as exc:
        logger.error(f"[whatsapp_bot] Failed saving config.json: {exc}", exc_info=True)
        return False


def split_whatsapp_message(text: str, max_len: int = WHATSAPP_MAX_CHUNK_LEN) -> List[str]:
    clean: str = str(text or "").strip()
    if not clean:
        return ["(empty response)"]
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


def _ollama_post_json(url: str, payload: Dict[str, Any], timeout: float = 120.0) -> Dict[str, Any]:
    raw_bytes: bytes = json.dumps(payload).encode("utf-8")
    req: urllib.request.Request = urllib.request.Request(
        url,
        data=raw_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return dict(json.loads(resp.read().decode("utf-8")))
    except urllib.error.HTTPError as http_err:
        if http_err.code == 400 and "think" in payload:
            retry_payload: Dict[str, Any] = dict(payload)
            retry_payload.pop("think", None)
            retry_req: urllib.request.Request = urllib.request.Request(
                url,
                data=json.dumps(retry_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(retry_req, timeout=timeout) as retry_resp:
                return dict(json.loads(retry_resp.read().decode("utf-8")))
        raise


def _execute_ethorax_tool_threadsafe(tool_name: str, arguments: Dict[str, Any]) -> Any:
    # Runs pure backend tools directly on the worker thread and marshals only UI-bound tools onto Qt main thread
    if not is_ui_bound_tool(tool_name):
        result_data, _persist = tool_extractor.execute_tool(tool_name, arguments)
        return result_data

    try:
        from PySide6.QtCore import QCoreApplication, QThread, QTimer

        app = QCoreApplication.instance()
        if app is None or QThread.currentThread() == app.thread():
            result_data, _persist = tool_extractor.execute_tool(tool_name, arguments)
            return result_data

        done_event: threading.Event = threading.Event()
        result_box: Dict[str, Any] = {"result": None, "error": None}

        def _invoke_on_qt() -> None:
            try:
                res, _persist = tool_extractor.execute_tool(tool_name, arguments)
                result_box["result"] = res
            except Exception as exc:
                result_box["error"] = str(exc)
            finally:
                done_event.set()

        QTimer.singleShot(0, _invoke_on_qt)
        if not done_event.wait(timeout=45.0):
            return {"status": "error", "message": f"UI tool '{tool_name}' timed out."}
        if result_box["error"] is not None:
            return {"status": "error", "message": str(result_box["error"])}
        return result_box["result"]
    except Exception as exc:
        logger.error(f"[whatsapp_bot] Tool dispatch error for '{tool_name}': {exc}")
        return {"status": "error", "message": str(exc)}


def _filter_candidate_tools_for_prompt(prompt: str, settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    # Uses semantic keywords + lightweight tool_filter_model to select candidate schemas
    summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
    if not summaries:
        return []

    keyword_hits: List[str] = _extract_semantic_keyword_tools(prompt, summaries)
    valid_names: Set[str] = {t["name"] for t in summaries}
    slm_hits: List[str] = []

    filter_model: str = get_configured_tool_filter_model(settings)
    if filter_model:
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        tools_text: str = "\n".join(f"- {t['name']}: {t['description']}" for t in summaries)
        payload: Dict[str, Any] = {
            "model": filter_model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a fast tool router. Return ONLY a JSON array of tool names relevant to the prompt. "
                        "Return [] if no tools apply."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Tools:\n{tools_text}\n\nPrompt: {prompt}\nJSON array:",
                },
            ],
            "stream": False,
            "keep_alive": "10m",
            "options": {"temperature": 0.0, "num_ctx": 2048},
        }
        try:
            resp: Dict[str, Any] = _ollama_post_json(f"http://{host}:{port}/api/chat", payload, timeout=15.0)
            raw_txt: str = str(resp.get("message", {}).get("content", "")).strip()
            arr_m = re.search(r"\[[\s\S]*\]", raw_txt)
            if arr_m:
                parsed = json.loads(arr_m.group(0))
                if isinstance(parsed, list):
                    for item in parsed:
                        s_item: str = str(item).strip()
                        if s_item in valid_names and s_item not in slm_hits:
                            slm_hits.append(s_item)
        except Exception as exc:
            logger.debug(f"[whatsapp_bot] Tool filter SLM skipped: {exc}")

    merged_names: List[str] = []
    for name in keyword_hits + slm_hits:
        if name in valid_names and name not in merged_names:
            merged_names.append(name)

    return tool_extractor.filter_schemas_by_names(merged_names) if merged_names else []


def _format_jid_string(jid_obj: Any) -> str:
    # Converts a Neonize JID protobuf object or string into user@server format
    if jid_obj is None:
        return ""
    if isinstance(jid_obj, str):
        return _normalize_identifier(jid_obj)
    user_attr: str = str(getattr(jid_obj, "User", "") or "").strip()
    server_attr: str = str(getattr(jid_obj, "Server", "") or "").strip()
    if user_attr and server_attr:
        return f"{user_attr.lower()}@{server_attr.lower()}"
    return _normalize_identifier(str(jid_obj))


def _detect_image_ext(raw_bytes: bytes, mimetype: str = "") -> str:
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP":
        return "webp"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    mt: str = str(mimetype or "").lower()
    if "png" in mt:
        return "png"
    if "webp" in mt:
        return "webp"
    if "gif" in mt:
        return "gif"
    return "jpg"


class WhatsAppBotService:
    # Background daemon running Neonize WhatsApp client with RBAC, QR/Phone pairing, and Ethorax LLM integration
    def __init__(self) -> None:
        self._lock: threading.RLock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._client: Any = None
        self._running: bool = False
        self._connected: bool = False
        self._paired_jid: str = ""
        self._latest_qr: str = ""
        self._pair_code: str = ""
        self._last_error: str = ""
        self._history_map: Dict[str, List[Dict[str, Any]]] = {}

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def get_status(self) -> Dict[str, Any]:
        cfg: Dict[str, Any] = load_bot_config()
        with self._lock:
            return {
                "status": "success",
                "running": self._running,
                "connected": self._connected,
                "paired_jid": self._paired_jid,
                "has_qr": bool(self._latest_qr),
                "latest_qr": self._latest_qr,
                "pair_code": self._pair_code,
                "last_error": self._last_error,
                "session_db_exists": get_session_db_path().is_file(),
                "admin_count": len(cfg.get("admin_jids", [])),
                "member_count": len(cfg.get("member_jids", [])),
                "allowed_group_count": len(cfg.get("allowed_group_jids", [])),
                "command_prefix": cfg.get("command_prefix", "!"),
            }

    def resolve_user_role(self, sender_jid: str, cfg: Dict[str, Any]) -> str:
        # Matches sender against configured Admin and Member phone numbers or full JIDs
        norm_sender: str = _normalize_identifier(sender_jid)
        sender_digits: str = _extract_digits(sender_jid)

        for entry in cfg.get("admin_jids", []):
            norm_e: str = _normalize_identifier(entry)
            if norm_e == norm_sender or (sender_digits and _extract_digits(norm_e) == sender_digits):
                return "Admin"

        for entry in cfg.get("member_jids", []):
            norm_e = _normalize_identifier(entry)
            if norm_e == norm_sender or (sender_digits and _extract_digits(norm_e) == sender_digits):
                return "Member"

        return "Guest"

    def start(self) -> Tuple[bool, str]:
        with self._lock:
            if self._running:
                return True, "WhatsApp Bot is already running."

        try:
            import neonize
            from neonize.client import NewClient
        except ImportError:
            err_msg: str = "Missing Python library 'neonize'. Run: pip install neonize"
            notify_missing_dependency("neonize", feature_name="WhatsApp Bot extension")
            with self._lock:
                self._last_error = err_msg
            return False, err_msg

        with self._lock:
            self._running = True
            self._connected = False
            self._last_error = ""
            self._latest_qr = ""
            self._pair_code = ""

        self._thread = threading.Thread(
            target=self._run_neonize_client,
            args=(NewClient,),
            name="Ethorax-WhatsAppBot",
            daemon=True,
        )
        self._thread.start()
        logger.info("[whatsapp_bot] Background Neonize client thread started.")
        return True, "WhatsApp Bot starting (scan QR in Setup Wizard if not yet paired)."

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
                logger.debug(f"[whatsapp_bot] Disconnect notice: {exc}")

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=4.0)

        with self._lock:
            self._client = None
            self._thread = None

        if was_running:
            logger.info("[whatsapp_bot] Stopped WhatsApp Bot service.")
            return True, "WhatsApp Bot stopped."
        return True, "WhatsApp Bot was already stopped."

    def restart(self) -> Tuple[bool, str]:
        self.stop()
        return self.start()

    def reset_session_for_qr(self) -> Tuple[bool, str]:
        # Clears existing Neonize session database files and restarts client to generate a fresh QR code
        self.stop()
        db_path: Path = get_session_db_path()
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate: Path = Path(f"{db_path}{suffix}")
            if candidate.is_file():
                try:
                    candidate.unlink()
                    logger.info(f"[whatsapp_bot] Removed session file '{candidate.name}' for fresh QR pairing.")
                except Exception as exc:
                    logger.warning(f"[whatsapp_bot] Could not remove '{candidate}': {exc}")
        with self._lock:
            self._paired_jid = ""
            self._latest_qr = ""
            self._pair_code = ""
            self._last_error = ""
        return self.start()

    def request_phone_pairing_code(self, phone_number: str) -> Dict[str, Any]:
        # Requests a WhatsApp multi-device phone linking code via Neonize PairPhone
        digits: str = re.sub(r"[^0-9]", "", str(phone_number or ""))
        if not digits:
            return {"status": "error", "message": "Enter a valid phone number with country code (digits only)."}
        with self._lock:
            client = self._client
            running = self._running
        if not running or client is None:
            return {"status": "error", "message": "Start the WhatsApp Bot first before requesting a phone pair code."}
        try:
            code: Any = client.PairPhone(digits, show_push_notification=True)
            code_str: str = str(code or "").strip()
            with self._lock:
                self._pair_code = code_str
            logger.info(f"[whatsapp_bot] Generated phone pairing code for +{digits}.")
            return {"status": "success", "pair_code": code_str, "phone": digits}
        except Exception as exc:
            logger.error(f"[whatsapp_bot] PairPhone failed for +{digits}: {exc}")
            return {"status": "error", "message": f"Phone pairing failed: {exc}"}

    def _build_target_jid(self, target_jid: str) -> Any:
        from neonize.utils.jid import build_jid

        clean: str = str(target_jid or "").strip()
        if "@" in clean:
            user_part, server_part = clean.split("@", 1)
            return build_jid(user_part.strip(), server=server_part.strip())
        digits: str = re.sub(r"[^0-9]", "", clean)
        return build_jid(digits)

    def send_message_sync(self, target_jid: str, message_text: str) -> Dict[str, Any]:
        # Sends text message chunks via active Neonize client
        clean_target: str = str(target_jid or "").strip()
        if not clean_target:
            return {"status": "error", "message": "target_jid is required."}

        with self._lock:
            client = self._client
            connected = self._connected

        if not connected or client is None:
            return {"status": "error", "message": "WhatsApp Bot is currently offline or unpaired."}

        try:
            jid_obj = self._build_target_jid(clean_target)
            chunks: List[str] = split_whatsapp_message(message_text)
            for chunk in chunks:
                client.send_message(jid_obj, chunk)
            return {
                "status": "success",
                "message": f"Sent {len(chunks)} WhatsApp message chunk(s) to {clean_target}.",
            }
        except Exception as exc:
            logger.error(f"[whatsapp_bot] Failed sending message to '{clean_target}': {exc}")
            return {"status": "error", "message": f"Failed sending WhatsApp message: {exc}"}

    def _run_neonize_client(self, new_client_cls: Any) -> None:
        # Runs the Neonize Go-backed event client inside a dedicated daemon thread
        try:
            from neonize.events import ConnectedEv, DisconnectedEv, MessageEv, PairStatusEv
        except Exception as exc:
            with self._lock:
                self._last_error = f"Neonize event import failed: {exc}"
                self._running = False
            logger.error(f"[whatsapp_bot] {self._last_error}")
            return

        db_path: Path = get_session_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        client = new_client_cls(str(db_path))
        service = self

        with self._lock:
            self._client = client

        def _on_qr(_client_ref: Any, data_qr: bytes) -> None:
            qr_text: str = data_qr.decode("utf-8", errors="ignore") if isinstance(data_qr, (bytes, bytearray)) else str(data_qr)
            with service._lock:
                service._latest_qr = qr_text
                service._connected = False
            logger.info("[whatsapp_bot] New WhatsApp pairing QR code received. Open WhatsApp Bot Setup Wizard to scan.")
            notification_manager.notify(
                title="WhatsApp QR Ready",
                message="Open the WhatsApp Bot Setup Wizard to scan the QR code and pair.",
                level="notify",
            )

        try:
            client.event.qr(_on_qr)
        except Exception as qr_exc:
            logger.debug(f"[whatsapp_bot] QR hook registration notice: {qr_exc}")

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
                service._pair_code = ""
                service._paired_jid = me_jid
                service._last_error = ""
            logger.info(f"[whatsapp_bot] Connected to WhatsApp ({me_jid}).")

        @client.event(PairStatusEv)
        def on_pair_status(_c: Any, ev: Any) -> None:
            paired_id: str = _format_jid_string(getattr(ev, "ID", None))
            with service._lock:
                if paired_id:
                    service._paired_jid = paired_id
                service._latest_qr = ""
            logger.info(f"[whatsapp_bot] Paired device JID: {paired_id}")

        @client.event(DisconnectedEv)
        def on_disconnected(_c: Any, _ev: Any) -> None:
            with service._lock:
                service._connected = False
            logger.warning("[whatsapp_bot] Disconnected from WhatsApp.")

        @client.event(MessageEv)
        def on_message(_c: Any, ev: Any) -> None:
            # Handle each incoming message in its own worker thread so Neonize callbacks never stall
            threading.Thread(
                target=service._handle_incoming_message,
                args=(_c, ev),
                name="Ethorax-WAMsg",
                daemon=True,
            ).start()

        try:
            client.connect()
        except Exception as exc:
            err_msg: str = f"WhatsApp Neonize connection error: {exc}"
            with self._lock:
                self._last_error = err_msg
            logger.error(f"[whatsapp_bot] {err_msg}")
        finally:
            with self._lock:
                self._connected = False
                self._running = False
                self._client = None

    def _extract_message_text_and_media(
        self,
        client: Any,
        ev: Any,
    ) -> Tuple[str, List[str], List[str]]:
        # Extracts message text/caption plus attached images & PDFs via Neonize download_any
        msg_obj = getattr(ev, "Message", None)
        if msg_obj is None:
            return "", [], []

        text_body: str = ""
        saved_images: List[str] = []
        saved_pdfs: List[str] = []

        if getattr(msg_obj, "conversation", ""):
            text_body = str(msg_obj.conversation).strip()
        elif hasattr(msg_obj, "extendedTextMessage") and getattr(msg_obj.extendedTextMessage, "text", ""):
            text_body = str(msg_obj.extendedTextMessage.text).strip()

        # Check ImageMessage
        has_image: bool = False
        img_mime: str = "image/jpeg"
        try:
            if hasattr(msg_obj, "HasField") and msg_obj.HasField("imageMessage"):
                has_image = True
                img_msg = msg_obj.imageMessage
                img_mime = str(getattr(img_msg, "mimetype", "image/jpeg") or "image/jpeg")
                if not text_body and getattr(img_msg, "caption", ""):
                    text_body = str(img_msg.caption).strip()
        except Exception:
            has_image = False

        if has_image:
            try:
                raw_bytes: bytes = bytes(client.download_any(msg_obj) or b"")
                if raw_bytes:
                    ext: str = _detect_image_ext(raw_bytes, mimetype=img_mime)
                    rel_path: str = save_chat_image_bytes(raw_bytes, ext=ext)
                    saved_images.append(rel_path)
                    logger.info(f"[whatsapp_bot] Saved WhatsApp image ({len(raw_bytes)} bytes) -> '{rel_path}'")
            except Exception as dl_exc:
                logger.error(f"[whatsapp_bot] Failed downloading WhatsApp image: {dl_exc}")

        # Check DocumentMessage (PDF support)
        has_doc: bool = False
        doc_mime: str = ""
        doc_name: str = "document.pdf"
        try:
            if hasattr(msg_obj, "HasField") and msg_obj.HasField("documentMessage"):
                doc_msg = msg_obj.documentMessage
                doc_mime = str(getattr(doc_msg, "mimetype", "") or "").lower()
                doc_name = str(getattr(doc_msg, "fileName", "document.pdf") or "document.pdf")
                if "pdf" in doc_mime or doc_name.lower().endswith(".pdf"):
                    has_doc = True
                    if not text_body and getattr(doc_msg, "caption", ""):
                        text_body = str(doc_msg.caption).strip()
        except Exception:
            has_doc = False

        if has_doc:
            try:
                raw_pdf: bytes = bytes(client.download_any(msg_obj) or b"")
                if raw_pdf:
                    rel_pdf: str = save_chat_pdf_bytes(raw_pdf, original_name=doc_name)
                    saved_pdfs.append(rel_pdf)
                    logger.info(f"[whatsapp_bot] Saved WhatsApp PDF '{doc_name}' ({len(raw_pdf)} bytes) -> '{rel_pdf}'")
            except Exception as pdf_exc:
                logger.error(f"[whatsapp_bot] Failed downloading WhatsApp PDF: {pdf_exc}")

        return text_body, saved_images, saved_pdfs

    def _reply_to_chat(self, client: Any, chat_jid_obj: Any, text: str) -> None:
        for chunk in split_whatsapp_message(text):
            try:
                client.send_message(chat_jid_obj, chunk)
            except Exception as exc:
                logger.error(f"[whatsapp_bot] Failed sending reply chunk: {exc}")

    def _handle_incoming_message(self, client: Any, ev: Any) -> None:
        # Enforces DM/group filtering, RBAC roles, prefix commands, and local Ollama ReAct turns
        try:
            info = getattr(ev, "Info", None)
            if info is None:
                return
            source = getattr(info, "MessageSource", None)
            if source is None:
                return
            if bool(getattr(source, "IsFromMe", False)):
                return

            chat_jid_obj = getattr(source, "Chat", None)
            sender_jid_obj = getattr(source, "Sender", None) or chat_jid_obj
            is_group: bool = bool(getattr(source, "IsGroup", False))
            chat_jid_str: str = _format_jid_string(chat_jid_obj)
            sender_jid_str: str = _format_jid_string(sender_jid_obj)

            cfg: Dict[str, Any] = load_bot_config()
            if is_group:
                if not bool(cfg.get("allow_groups", False)):
                    return
                allowed_groups: List[str] = list(cfg.get("allowed_group_jids", []))
                if allowed_groups and chat_jid_str not in allowed_groups:
                    return
            else:
                if not bool(cfg.get("allow_dm", True)):
                    return

            text_body, image_paths, pdf_paths = self._extract_message_text_and_media(client, ev)
            if not text_body and not image_paths and not pdf_paths:
                return

            role: str = self.resolve_user_role(sender_jid_str, cfg)
            prefix: str = str(cfg.get("command_prefix", "!")).strip() or "!"
            context_key: str = f"{chat_jid_str}:{sender_jid_str}"
            is_prefix_cmd: bool = text_body.startswith(prefix)
            body: str = text_body[len(prefix) :].strip() if is_prefix_cmd else text_body

            logger.info(
                f"[whatsapp_bot] Incoming {'command' if is_prefix_cmd else 'message'} from "
                f"{sender_jid_str} (role={role}, group={is_group}, images={len(image_paths)}, pdfs={len(pdf_paths)})"
            )

            if is_prefix_cmd:
                parts: List[str] = body.split(maxsplit=1)
                cmd_name: str = parts[0].lower() if parts else ""
                cmd_rest: str = parts[1].strip() if len(parts) > 1 else ""

                if cmd_name == "whoami":
                    self._reply_to_chat(
                        client,
                        chat_jid_obj,
                        f"WhatsApp JID: `{sender_jid_str}`\nPhone: `{_extract_digits(sender_jid_str)}`\nEthorax Role: *{role}*",
                    )
                    return

                if role == "Guest":
                    self._reply_to_chat(client, chat_jid_obj, ACCESS_DENIED_MESSAGE)
                    return

                if cmd_name == "clear":
                    self._history_map.pop(context_key, None)
                    self._reply_to_chat(client, chat_jid_obj, "Conversation context cleared.")
                    return

                if cmd_name == "tools":
                    if role != "Admin":
                        self._reply_to_chat(client, chat_jid_obj, "Access denied: Only Admins may list Ethorax tools.")
                        return
                    summaries = tool_extractor.get_tool_summaries()
                    lines = [f"*Enabled Ethorax Tools ({len(summaries)}):*"]
                    for t_item in summaries:
                        lines.append(f"- `{t_item['name']}`: {t_item['description']}")
                    self._reply_to_chat(client, chat_jid_obj, "\n".join(lines))
                    return

                if cmd_name == "run":
                    if role != "Admin":
                        self._reply_to_chat(client, chat_jid_obj, "Access denied: Only Admins may execute tools.")
                        return
                    if not cmd_rest:
                        self._reply_to_chat(client, chat_jid_obj, f"Usage: `{prefix}run <tool_name> [json_args]`")
                        return
                    run_parts = cmd_rest.split(maxsplit=1)
                    t_name = run_parts[0].strip()
                    t_args: Dict[str, Any] = {}
                    if len(run_parts) > 1 and run_parts[1].strip():
                        try:
                            parsed_a = json.loads(run_parts[1].strip())
                            if isinstance(parsed_a, dict):
                                t_args = parsed_a
                        except Exception as exc:
                            self._reply_to_chat(client, chat_jid_obj, f"Invalid JSON args: `{exc}`")
                            return
                    res_data = _execute_ethorax_tool_threadsafe(t_name, t_args)
                    self._reply_to_chat(
                        client,
                        chat_jid_obj,
                        f"*Tool `{t_name}` result:*\n```\n{json.dumps(res_data, indent=4, default=str)}\n```",
                    )
                    return

                if cmd_name == "research":
                    if role != "Admin":
                        self._reply_to_chat(client, chat_jid_obj, "Access denied: Only Admins may run Deep Research.")
                        return
                    if not searxng_manager.is_available():
                        self._reply_to_chat(client, chat_jid_obj, "Deep Research requires an active SearXNG instance.")
                        return
                    if not cmd_rest:
                        self._reply_to_chat(client, chat_jid_obj, f"Usage: `{prefix}research <topic>`")
                        return
                    res_obj = deep_research_engine.run_research(cmd_rest)
                    if str(res_obj.get("status", "")).lower() != "success":
                        self._reply_to_chat(
                            client,
                            chat_jid_obj,
                            f"Deep Research failed: {res_obj.get('message', 'Unknown error')}",
                        )
                        return
                    self._reply_to_chat(
                        client,
                        chat_jid_obj,
                        str(res_obj.get("report_markdown") or res_obj.get("report", "")),
                    )
                    for rel_img in list(res_obj.get("image_paths", []) or [])[:3]:
                        abs_img: Path = resolve_ethorax_path(rel_img)
                        if abs_img.is_file() and hasattr(client, "send_image"):
                            try:
                                client.send_image(chat_jid_obj, str(abs_img))
                            except Exception as send_img_exc:
                                logger.debug(f"[whatsapp_bot] send_image skipped: {send_img_exc}")
                    return

            if role == "Guest":
                self._reply_to_chat(client, chat_jid_obj, ACCESS_DENIED_MESSAGE)
                return

            if image_paths and not get_configured_vlm_model(load_settings()):
                self._reply_to_chat(
                    client,
                    chat_jid_obj,
                    "Image input requires a Vision Language Model (VLM) such as `moondream:latest` in Ethorax Settings -> AI & Ollama.",
                )
                return

            prompt_text: str = body if body else (
                "Describe and analyze this image." if image_paths else "Summarize this attached PDF document."
            )
            reply_text: str = self._run_llm_turn_sync(
                context_key=context_key,
                user_prompt=prompt_text,
                role=role,
                max_history_turns=int(cfg.get("max_history_turns", 10)),
                image_rel_paths=image_paths,
                pdf_rel_paths=pdf_paths,
            )
            self._reply_to_chat(client, chat_jid_obj, reply_text)
        except Exception as exc:
            logger.error(f"[whatsapp_bot] Error handling incoming WhatsApp message: {exc}", exc_info=True)

    def _run_llm_turn_sync(
        self,
        context_key: str,
        user_prompt: str,
        role: str,
        max_history_turns: int,
        image_rel_paths: Optional[List[str]] = None,
        pdf_rel_paths: Optional[List[str]] = None,
    ) -> str:
        # Runs Main-LLM-first + RBAC filtered tools + VLM/PDF tools + Memory recall loop
        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        active_model: str = get_configured_main_model(settings)
        endpoint: str = f"http://{host}:{port}/api/chat"

        has_images: bool = bool(image_rel_paths)
        has_pdfs: bool = bool(pdf_rel_paths)

        history: List[Dict[str, Any]] = list(self._history_map.get(context_key, []))
        clean_prompt: str = str(user_prompt or "").strip()
        parts: List[str] = [clean_prompt]
        if has_images and image_rel_paths:
            parts.append(
                f"[Attached image(s): {', '.join(image_rel_paths)} — use the 'analyze_image' tool if you need to inspect them]"
            )
        if has_pdfs and pdf_rel_paths:
            parts.append(
                f"[Attached PDF(s): {', '.join(pdf_rel_paths)} — use the 'read_pdf' tool to extract and read them]"
            )
        history.append({"role": "user", "content": "\n".join(parts)})
        max_entries: int = max(2, max_history_turns * 2)
        if len(history) > max_entries:
            history = history[-max_entries:]

        candidate_schemas: List[Dict[str, Any]] = []
        if role == "Admin":
            candidate_schemas = _filter_candidate_tools_for_prompt(clean_prompt, settings)
            existing_names: Set[str] = {
                str(s.get("function", {}).get("name", "")).strip()
                for s in candidate_schemas
                if isinstance(s, dict)
            }
            if has_images and "analyze_image" not in existing_names:
                candidate_schemas.extend(tool_extractor.filter_schemas_by_names(["analyze_image"]))
            if has_pdfs and "read_pdf" not in existing_names:
                candidate_schemas.extend(tool_extractor.filter_schemas_by_names(["read_pdf"]))
        else:
            media_tools: List[str] = []
            if has_images:
                media_tools.append("analyze_image")
            if has_pdfs:
                media_tools.append("read_pdf")
            if media_tools:
                candidate_schemas = tool_extractor.filter_schemas_by_names(media_tools)

        allow_tools: bool = len(candidate_schemas) > 0
        valid_tool_names: Set[str] = {
            str(s.get("function", {}).get("name", "")).strip()
            for s in candidate_schemas
            if isinstance(s, dict) and s.get("function", {}).get("name")
        }

        date_context: str = format_system_date_context()
        owner_name: str = str(settings.get("username", "")).strip() or "the user"
        system_prompt: str = (
            f"Your name is Ethorax, a local desktop AI assistant responding via WhatsApp. "
            f"The Ethorax workstation owner's name is '{owner_name}'. "
            "Never confuse your assistant name (Ethorax) with the user's personal name. "
            "Be concise, helpful, and direct. "
            f"{date_context}"
        )
        if allow_tools:
            system_prompt += " Use provided tools when needed to answer the user accurately."

        try:
            from core.memory import memory_engine

            mem_ctx: str = memory_engine.build_memory_context_for_prompt(clean_prompt)
            if mem_ctx:
                system_prompt = f"{system_prompt}\n\n{mem_ctx}"
        except Exception as mem_exc:
            logger.debug(f"[whatsapp_bot] Memory recall skipped: {mem_exc}")

        working_messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}] + list(history)
        final_reply: str = ""

        for step_idx in range(MAX_TOOL_CHAIN_STEPS + 1):
            payload: Dict[str, Any] = {
                "model": active_model,
                "messages": working_messages,
                "stream": False,
                "think": False,
                "keep_alive": "10m",
                "options": {"temperature": 0.2, "num_ctx": 4096},
            }
            if allow_tools and candidate_schemas and step_idx < MAX_TOOL_CHAIN_STEPS:
                payload["tools"] = candidate_schemas

            try:
                resp_json: Dict[str, Any] = _ollama_post_json(endpoint, payload, timeout=120.0)
            except Exception as exc:
                logger.error(f"[whatsapp_bot] Ollama /api/chat failed: {exc}")
                return f"Could not reach local Ollama ({host}:{port}): {exc}"

            msg_obj: Dict[str, Any] = resp_json.get("message", {})
            raw_content: str = str(msg_obj.get("content", "")).strip()
            tool_calls: List[Dict[str, Any]] = []

            if allow_tools and step_idx < MAX_TOOL_CHAIN_STEPS:
                for raw_tc in list(msg_obj.get("tool_calls", []) or []):
                    norm_tc = _normalize_single_tool_call(raw_tc)
                    if norm_tc is not None:
                        tc_name: str = str(norm_tc.get("function", {}).get("name", "")).strip()
                        if tc_name in valid_tool_names:
                            tool_calls.append(norm_tc)
                if not tool_calls and raw_content:
                    extracted = _extract_text_tool_calls(raw_content)
                    tool_calls = [
                        tc
                        for tc in extracted
                        if str(tc.get("function", {}).get("name", "")).strip() in valid_tool_names
                    ]

            if tool_calls:
                working_messages.append(
                    {
                        "role": "assistant",
                        "content": raw_content,
                        "tool_calls": tool_calls,
                    }
                )
                for tc in tool_calls:
                    fn_obj: Dict[str, Any] = tc.get("function", {})
                    t_name: str = str(fn_obj.get("name", "")).strip()
                    t_args: Dict[str, Any] = _normalize_tool_arguments(
                        fn_obj.get("arguments", fn_obj.get("parameters", {}))
                    )
                    logger.info(f"[whatsapp_bot] Tool call '{t_name}' args={t_args}")
                    tool_res: Any = _execute_ethorax_tool_threadsafe(t_name, t_args)
                    working_messages.append(
                        {
                            "role": "tool",
                            "name": t_name,
                            "content": json.dumps(tool_res, ensure_ascii=False, default=str)[:4000],
                        }
                    )
                continue

            cleaned_reply: str = re.sub(
                r"<think>[\s\S]*?</think>",
                "",
                raw_content,
                flags=re.IGNORECASE,
            ).strip()
            final_reply = cleaned_reply or "Done."
            break

        history.append({"role": "assistant", "content": final_reply})
        if len(history) > max_entries:
            history = history[-max_entries:]
        self._history_map[context_key] = history
        return final_reply


# Global singleton WhatsApp Bot service and active wizard window reference
whatsapp_bot_service: WhatsAppBotService = WhatsAppBotService()
_wizard_dialog: Optional[Any] = None


def on_active() -> None:
    # Lifecycle hook executed when whatsapp_bot extension is enabled or on startup
    cfg: Dict[str, Any] = load_bot_config()
    logger.info("[whatsapp_bot] Extension activated.")
    if cfg.get("auto_start_on_active", True) and get_session_db_path().is_file():
        ok, msg = whatsapp_bot_service.start()
        logger.info(f"[whatsapp_bot] Auto-start result: ok={ok} ({msg})")


def on_deactive() -> None:
    # Lifecycle hook executed when whatsapp_bot is disabled, reloaded, or on app exit
    global _wizard_dialog
    whatsapp_bot_service.stop()
    if _wizard_dialog is not None:
        try:
            _wizard_dialog.close()
        except Exception:
            _wizard_dialog = None
        _wizard_dialog = None
    logger.info("[whatsapp_bot] Extension deactivated.")


def whatsapp_bot_status() -> Dict[str, Any]:
    return whatsapp_bot_service.get_status()


def whatsapp_bot_control(action: str = "start") -> Dict[str, Any]:
    clean_action: str = str(action or "start").strip().lower()
    if clean_action == "start":
        ok, msg = whatsapp_bot_service.start()
    elif clean_action == "stop":
        ok, msg = whatsapp_bot_service.stop()
    elif clean_action == "restart":
        ok, msg = whatsapp_bot_service.restart()
    else:
        return {"status": "error", "message": f"Invalid action '{action}'. Use start, stop, or restart."}
    return {"status": "success" if ok else "error", "action": clean_action, "message": msg}


def whatsapp_send_message(target_jid: str = "", message: str = "") -> Dict[str, Any]:
    return whatsapp_bot_service.send_message_sync(target_jid=target_jid, message_text=message)


def open_whatsapp_bot_wizard() -> Dict[str, Any]:
    global _wizard_dialog
    try:
        from extensions.whatsapp_bot.gui import WhatsAppBotWizardDialog

        if _wizard_dialog is None:
            _wizard_dialog = WhatsAppBotWizardDialog(whatsapp_bot_service)
        _wizard_dialog.show()
        _wizard_dialog.raise_()
        _wizard_dialog.activateWindow()
        return {"status": "success", "message": "Opened WhatsApp Bot Setup Wizard."}
    except Exception as exc:
        logger.error(f"[whatsapp_bot] Failed opening wizard GUI: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed opening WhatsApp Bot Setup Wizard: {exc}"}


def execute(**kwargs: Any) -> Dict[str, Any]:
    if "action" in kwargs:
        return whatsapp_bot_control(action=str(kwargs.get("action", "start")))
    if "target_jid" in kwargs and "message" in kwargs:
        return whatsapp_send_message(
            target_jid=str(kwargs.get("target_jid", "")),
            message=str(kwargs.get("message", "")),
        )
    return whatsapp_bot_status()


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
