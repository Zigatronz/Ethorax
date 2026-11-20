from __future__ import annotations
import base64
import json
import re
import time
import uuid
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from PySide6.QtCore import QObject, QThread, Signal
from core.logger import logger
from core.settings import (
    get_configured_main_model,
    get_configured_slm_model,
    load_settings,
)


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Path to the persistent history folder
HISTORY_DIR: Path = BASE_DIR / "userdata" / "history"

# Directory for persisted chat image attachments
ATTACHMENTS_DIR: Path = HISTORY_DIR / "attachments"

# Ensure history and attachments directories exist
HISTORY_DIR.mkdir(parents=True, exist_ok=True)
ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)

# Global pool of background threads to prevent premature C++ QThread destruction while running
_ACTIVE_KEEP_ALIVE_THREADS: Set[QThread] = set()

# Base system instruction template for desktop Ethorax sessions
DEFAULT_SYSTEM_BASE_PROMPT: str = (
    "You are Ethorax, a desktop AI command launcher. "
    "Provide concise, direct answers formatted in clean standard Markdown "
    "(headings, bullet lists, tables, bold text, inline code, and fenced code blocks where helpful), "
    "and use provided tools when appropriate. "
    "For conditional requests (such as checking the current time before sending a notification), "
    "first call the check tool (e.g. get_current_datetime), inspect its returned output, "
    "and then call the action tool (e.g. send_notification) if and only if the condition is met."
)


def save_chat_image_bytes(image_bytes: bytes, ext: str = "png") -> str:
    # Persists attached/pasted/dropped image bytes under userdata/history/attachments and returns its path
    clean_ext: str = re.sub(r"[^a-z0-9]", "", str(ext or "png").lower()) or "png"
    if clean_ext == "jpeg":
        clean_ext = "jpg"
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    filename: str = f"img_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.{clean_ext}"
    target: Path = ATTACHMENTS_DIR / filename
    with open(target, "wb") as fh:
        fh.write(image_bytes)
    logger.debug(f"Saved chat image attachment ({len(image_bytes)} bytes) to {target}")
    return str(target)


def encode_image_path_to_base64(path_str: str) -> Optional[str]:
    # Reads an image file from disk and encodes it as raw base64 for Ollama VLM /api/chat payloads
    try:
        img_path: Path = Path(str(path_str or "").strip())
        if not img_path.is_file():
            logger.warning(f"Chat image attachment not found on disk: {img_path}")
            return None
        raw_bytes: bytes = img_path.read_bytes()
        if not raw_bytes:
            return None
        return base64.b64encode(raw_bytes).decode("ascii")
    except Exception as exc:
        logger.error(f"Failed to encode image '{path_str}' to base64: {exc}")
        return None


def format_system_date_context(now: Optional[datetime] = None) -> str:
    # Returns day-only date context for the system prompt so Ollama's prefix KV cache stays valid all day
    dt: datetime = now if now is not None else datetime.now()
    return f"Current date: {dt.strftime('%A, %d/%m/%Y')}."


def sync_system_message_date(content: str, now: Optional[datetime] = None) -> str:
    # Injects or updates only the day-level 'Current date: ...' line while preserving byte-identical prefix within a day
    date_line: str = format_system_date_context(now)
    if date_line in content:
        return content
    pattern: re.Pattern[str] = re.compile(r"Current date:\s*[^\n.]+?\.")
    if pattern.search(content):
        return pattern.sub(date_line, content, count=1)
    stripped: str = content.rstrip()
    if not stripped:
        return date_line
    return f"{stripped}\n{date_line}"


def build_default_system_prompt(now: Optional[datetime] = None) -> str:
    # Builds the default desktop system prompt including stable current date and day of week
    return sync_system_message_date(DEFAULT_SYSTEM_BASE_PROMPT, now=now)


def format_timestamped_user_message(prompt_text: str, now: Optional[datetime] = None) -> str:
    # Prefixes an incoming user prompt with [DD/MM/YYYY HH:MM] before appending it to history
    clean_prompt: str = str(prompt_text or "").strip()
    if not clean_prompt:
        return ""
    if re.match(r"^\[\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}\]\s+", clean_prompt):
        return clean_prompt
    dt: datetime = now if now is not None else datetime.now()
    return f"[{dt.strftime('%d/%m/%Y %H:%M')}] {clean_prompt}"


def _normalize_tool_arguments(raw_args: Any) -> Dict[str, Any]:
    # Normalizes runtime tool arguments from dict or JSON string while ignoring echoed schema definitions
    parsed: Dict[str, Any] = {}
    if isinstance(raw_args, str):
        stripped: str = raw_args.strip()
        if not stripped:
            return {}
        try:
            decoded: Any = json.loads(stripped)
            if isinstance(decoded, dict):
                parsed = dict(decoded)
            else:
                return {}
        except Exception:
            return {}
    elif isinstance(raw_args, dict):
        parsed = dict(raw_args)
    else:
        return {}

    # Reject echoed JSON-schema definitions (e.g. {"type": "object", "properties": {...}})
    if parsed.get("type") == "object" and isinstance(parsed.get("properties"), dict):
        return {}
    return parsed


def _normalize_single_tool_call(item: Any) -> Optional[Dict[str, Any]]:
    # Normalizes either {"type": "function", "function": {...}} or flat {"name": "...", ...} into Ollama format
    if not isinstance(item, dict):
        return None

    func_obj: Any = item.get("function")
    if isinstance(func_obj, dict):
        source: Dict[str, Any] = func_obj
    elif isinstance(item.get("name"), str):
        source = item
    else:
        return None

    func_name: str = str(source.get("name", "")).strip()
    if not func_name:
        return None

    # Prefer standard "arguments", falling back to phi4-mini's "parameters"
    if "arguments" in source and source.get("arguments") is not None:
        raw_args: Any = source.get("arguments")
    elif "parameters" in source and source.get("parameters") is not None:
        raw_args = source.get("parameters")
    else:
        raw_args = {}

    norm_args: Dict[str, Any] = _normalize_tool_arguments(raw_args)
    return {
        "function": {
            "name": func_name,
            "arguments": norm_args,
        }
    }


def _extract_text_tool_calls(content: str) -> List[Dict[str, Any]]:
    # Fallback parser for models like phi4-mini that emit raw JSON tool calls inside message.content
    if not content or not content.strip():
        return []

    cleaned: str = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL | re.IGNORECASE).strip()
    if "<think>" in cleaned and "</think>" in cleaned:
        think_end: int = cleaned.rfind("</think>")
        cleaned = cleaned[think_end + len("</think>"):].strip()

    # Strip optional markdown code fences (```json ... ``` or ``` ... ```)
    fence_match = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    candidate_texts: List[str] = []
    if fence_match is not None:
        candidate_texts.append(fence_match.group(1).strip())
    candidate_texts.append(cleaned)

    parsed_payloads: List[Any] = []
    decoder: json.JSONDecoder = json.JSONDecoder()

    for text_block in candidate_texts:
        if not text_block:
            continue
        try:
            parsed_payloads.append(json.loads(text_block))
            break
        except Exception:
            # Scan for embedded JSON array or object blocks inside surrounding text
            found_any: bool = False
            idx: int = 0
            length: int = len(text_block)
            while idx < length:
                ch: str = text_block[idx]
                if ch in ("[", "{"):
                    try:
                        obj, end_idx = decoder.raw_decode(text_block, idx)
                        parsed_payloads.append(obj)
                        idx = end_idx
                        found_any = True
                        continue
                    except Exception:
                        idx += 1
                        continue
                idx += 1
            if found_any:
                break

    normalized_calls: List[Dict[str, Any]] = []
    for payload in parsed_payloads:
        if isinstance(payload, list):
            for elem in payload:
                norm = _normalize_single_tool_call(elem)
                if norm is not None:
                    normalized_calls.append(norm)
        elif isinstance(payload, dict):
            # Support wrapper {"tool_calls": [...]} if emitted by a model
            if isinstance(payload.get("tool_calls"), list):
                for elem in payload["tool_calls"]:
                    norm = _normalize_single_tool_call(elem)
                    if norm is not None:
                        normalized_calls.append(norm)
            else:
                norm = _normalize_single_tool_call(payload)
                if norm is not None:
                    normalized_calls.append(norm)

    return normalized_calls


class OllamaKeepAliveWorker(QThread):
    # Emits (success, model_name, message)
    keep_alive_finished: Signal = Signal(bool, str, str)

    def __init__(
        self,
        host: str,
        port: int,
        model_name: str,
        keep_alive: str = "10m",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self.keep_alive: str = keep_alive

    def run(self) -> None:
        # Sends empty token prompt with keep_alive to lock model into GPU VRAM
        endpoint: str = f"http://{self.host}:{self.port}/api/generate"
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "prompt": "",
            "keep_alive": self.keep_alive,
        }
        logger.debug(f"Pre-warming model '{self.model_name}' with keep_alive={self.keep_alive} at {endpoint}")

        try:
            raw_data: bytes = json.dumps(payload).encode("utf-8")
            req: urllib.request.Request = urllib.request.Request(
                endpoint,
                data=raw_data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                resp.read()
                logger.info(
                    f"Model '{self.model_name}' successfully pre-warmed and kept alive in VRAM for {self.keep_alive}."
                )
                self.keep_alive_finished.emit(True, self.model_name, "Model kept alive in VRAM")
        except Exception as exc:
            logger.debug(f"Keep-alive ping for '{self.model_name}' returned: {exc}")
            self.keep_alive_finished.emit(False, self.model_name, str(exc))


def warm_up_both_models(keep_alive: str = "10m") -> None:
    # Pre-warms both the Speculative SLM and the Main LLM in Ollama VRAM for 10 minutes
    settings: Dict[str, Any] = load_settings()
    host: str = str(settings.get("ollama_host", "127.0.0.1"))
    port: int = int(settings.get("ollama_port", 11434))
    slm_model: str = get_configured_slm_model(settings)
    main_model: str = get_configured_main_model(settings)

    for model_name in {slm_model, main_model}:
        if not model_name.strip():
            continue
        worker = OllamaKeepAliveWorker(
            host=host,
            port=port,
            model_name=model_name,
            keep_alive=keep_alive,
            parent=None,
        )
        _ACTIVE_KEEP_ALIVE_THREADS.add(worker)

        def _cleanup(w: QThread = worker) -> None:
            _ACTIVE_KEEP_ALIVE_THREADS.discard(w)
            w.deleteLater()

        worker.finished.connect(_cleanup)
        worker.start()


class OllamaHealthCheckWorker(QThread):
    # Emits (is_online, installed_models, error_message)
    health_checked: Signal = Signal(bool, list, str)

    def __init__(
        self,
        host: str,
        port: int,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.host: str = host
        self.port: int = port

    def run(self) -> None:
        # Pings the Ollama daemon tags endpoint to check connectivity
        url: str = f"http://{self.host}:{self.port}/api/tags"
        logger.debug(f"Checking Ollama connectivity at {url}...")
        try:
            req: urllib.request.Request = urllib.request.Request(
                url,
                headers={"User-Agent": "Ethorax-Launcher/1.0"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data_bytes: bytes = resp.read()
                data_json: Dict[str, Any] = json.loads(data_bytes.decode("utf-8"))
                models_list: List[Dict[str, Any]] = data_json.get("models", [])
                model_names: List[str] = [m.get("name", "") for m in models_list if "name" in m]
                logger.debug(f"Ollama online. Discovered {len(model_names)} models: {model_names}")
                self.health_checked.emit(True, model_names, "")
        except Exception as exc:
            logger.warning(f"Ollama health check failed: {exc}")
            self.health_checked.emit(False, [], str(exc))


class OllamaChatWorker(QThread):
    # Emits full assistant response string upon normal text completion
    response_ready: Signal = Signal(str)
    # Emits (tool_name, tool_arguments_dict) when model requests tool execution
    tool_call_requested: Signal = Signal(str, dict)
    # Emits failure details on network or timeout error
    request_failed: Signal = Signal(str)

    def __init__(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        host: str,
        port: int,
        model_name: str,
        keep_alive: str = "10m",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.messages: List[Dict[str, Any]] = messages
        self.tools: List[Dict[str, Any]] = tools
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self.keep_alive: str = keep_alive
        self._is_aborted: bool = False
        self.extra_tool_calls: List[Dict[str, Any]] = []

    def abort(self) -> None:
        # Aborts the current network request
        self._is_aborted = True

    def _send_chat_request(self, endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Sends HTTP POST to Ollama /api/chat with 120s timeout and fallback if server does not support think parameter
        raw_data: bytes = json.dumps(payload).encode("utf-8")
        req: urllib.request.Request = urllib.request.Request(
            endpoint,
            data=raw_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120.0) as response:
                resp_bytes: bytes = response.read()
                return dict(json.loads(resp_bytes.decode("utf-8")))
        except urllib.error.HTTPError as http_err:
            if http_err.code == 400 and "think" in payload:
                fallback_payload: Dict[str, Any] = dict(payload)
                fallback_payload.pop("think", None)
                retry_data: bytes = json.dumps(fallback_payload).encode("utf-8")
                retry_req: urllib.request.Request = urllib.request.Request(
                    endpoint,
                    data=retry_data,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(retry_req, timeout=120.0) as retry_resp:
                    retry_bytes: bytes = retry_resp.read()
                    return dict(json.loads(retry_bytes.decode("utf-8")))
            raise

    def run(self) -> None:
        # Executes non-blocking API chat call to Ollama with keep_alive="10m" and think=False for low latency
        endpoint: str = f"http://{self.host}:{self.port}/api/chat"
        tool_names = [t.get("function", {}).get("name") for t in self.tools]

        logger.debug(
            f"Dispatching chat request to {self.model_name} at {endpoint} "
            f"with {len(self.messages)} context messages and {len(self.tools)} tool schemas: {tool_names}"
        )

        # Normalize messages for Ollama /api/chat compatibility while keeping system date KV-cache friendly
        clean_messages: List[Dict[str, Any]] = []
        has_system: bool = False
        for msg in self.messages:
            role: str = str(msg.get("role", "user"))
            content_str: str = str(msg.get("content", ""))
            if role == "system":
                has_system = True
                content_str = sync_system_message_date(content_str)
            entry: Dict[str, Any] = {
                "role": role,
                "content": content_str,
            }
            if role == "assistant" and msg.get("tool_calls"):
                entry["tool_calls"] = msg["tool_calls"]
            # Attach base64 images for VLM requests when image_paths or raw base64 images are present
            encoded_images: List[str] = []
            raw_imgs = msg.get("images")
            if isinstance(raw_imgs, list):
                for b64_item in raw_imgs:
                    s_item: str = str(b64_item or "").strip()
                    if s_item:
                        encoded_images.append(s_item)
            raw_paths = msg.get("image_paths")
            if isinstance(raw_paths, list):
                for p_item in raw_paths:
                    b64_str: Optional[str] = encode_image_path_to_base64(str(p_item))
                    if b64_str:
                        encoded_images.append(b64_str)
            if encoded_images:
                entry["images"] = encoded_images
            clean_messages.append(entry)

        if not has_system:
            clean_messages.insert(0, {"role": "system", "content": build_default_system_prompt()})

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": clean_messages,
            "stream": False,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.2,
                "num_ctx": 4096,
            },
        }

        # Include tool schemas only if any were passed from the compulsory filter
        if self.tools:
            payload["tools"] = self.tools

        start_time: float = time.time()
        try:
            resp_json: Dict[str, Any] = self._send_chat_request(endpoint, payload)
            if self._is_aborted:
                logger.debug("Chat request was aborted before response processing.")
                return

            elapsed_ms: float = (time.time() - start_time) * 1000.0
            logger.debug(f"Ollama chat response received in {elapsed_ms:.1f}ms")

            message_obj: Dict[str, Any] = resp_json.get("message", {})
            raw_tool_calls: List[Dict[str, Any]] = list(message_obj.get("tool_calls", []) or [])
            content: str = str(message_obj.get("content", "")).strip()

            # Normalize native tool calls if present
            tool_calls: List[Dict[str, Any]] = []
            for raw_tc in raw_tool_calls:
                norm_tc = _normalize_single_tool_call(raw_tc)
                if norm_tc is not None:
                    tool_calls.append(norm_tc)

            # Fallback parser for models like phi4-mini that output JSON tool calls in message.content
            if not tool_calls and content and self.tools:
                valid_tool_names: Set[str] = {
                    str(t.get("function", {}).get("name", "")).strip()
                    for t in self.tools
                    if isinstance(t, dict) and t.get("function", {}).get("name")
                }
                extracted_calls: List[Dict[str, Any]] = _extract_text_tool_calls(content)
                filtered_calls: List[Dict[str, Any]] = [
                    tc
                    for tc in extracted_calls
                    if str(tc.get("function", {}).get("name", "")).strip() in valid_tool_names
                ]
                if filtered_calls:
                    tool_calls = filtered_calls
                    logger.info(
                        f"Fallback text-JSON parser extracted {len(tool_calls)} valid tool call(s) "
                        f"from '{self.model_name}' content."
                    )

            # Check if LLM requested a function execution
            if tool_calls:
                first_call: Dict[str, Any] = tool_calls[0]
                function_data: Dict[str, Any] = first_call.get("function", {})
                func_name: str = str(function_data.get("name", ""))
                func_args: Dict[str, Any] = _normalize_tool_arguments(
                    function_data.get("arguments", function_data.get("parameters", {}))
                )

                if len(tool_calls) > 1:
                    self.extra_tool_calls = tool_calls[1:]

                logger.info(f"LLM decided to call tool: '{func_name}' with args {func_args}")
                self.tool_call_requested.emit(func_name, func_args)
            else:
                if "<think>" in content and "</think>" in content:
                    think_end: int = content.rfind("</think>")
                    content = content[think_end + len("</think>"):].strip()
                logger.debug(f"LLM generated textual response ({len(content)} chars): {content[:80]}...")
                self.response_ready.emit(content)

        except urllib.error.URLError as url_err:
            logger.error(f"Ollama network error during chat request: {url_err}")
            if not self._is_aborted:
                self.request_failed.emit(f"Could not reach Ollama at {self.host}:{self.port}. Is Ollama running?")
        except Exception as exc:
            logger.error(f"Ollama chat execution exception: {exc}")
            if not self._is_aborted:
                self.request_failed.emit(f"Chat request failed: {str(exc)}")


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

        # If current active_session_id was invalid or missing, check existing files
        sessions: List[Dict[str, Any]] = self.list_sessions()
        if sessions:
            first_id: str = str(sessions[0]["id"])
            loaded = self.load_session(first_id)
            if loaded is not None:
                self.active_session_id = first_id
                return loaded

        # Fallback: create fresh session with a valid UUID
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
                self.active_session_id = clean_id
                self.current_messages = data.get("messages", [])
                logger.info(f"Loaded session '{clean_id}' ({len(self.current_messages)} messages)")
                return data
        except Exception as exc:
            logger.error(f"Failed to load session '{clean_id}': {exc}")
            return None

    def save_session(self, session_data: Dict[str, Any]) -> None:
        # Writes the conversation session to disk in userdata/history/ using 4-space indent
        session_id: str = str(session_data.get("id", "")).strip()
        if not session_id or session_id == "session_unnamed":
            session_id = f"session_{uuid.uuid4().hex[:8]}"
            session_data["id"] = session_id
            self.active_session_id = session_id

        file_path: Path = HISTORY_DIR / f"{session_id}.json"
        try:
            session_data["updated_at"] = datetime.now().isoformat()
            with open(file_path, "w", encoding="utf-8") as file_handle:
                json.dump(session_data, file_handle, indent=4)
            logger.debug(f"Saved session '{session_id}' to {file_path}")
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
                    sessions.append({
                        "id": data.get("id", json_file.stem),
                        "title": data.get("title", "Untitled Session"),
                        "updated_at": data.get("updated_at", ""),
                        "message_count": len(data.get("messages", [])),
                    })
            except Exception:
                continue

        # Sort descending by updated timestamp
        sessions.sort(key=lambda s: str(s.get("updated_at", "")), reverse=True)
        return sessions

    def delete_session(self, session_id: str) -> bool:
        # Removes a session file from disk and switches active session if needed
        if not session_id or not str(session_id).strip():
            return False
        file_path: Path = HISTORY_DIR / f"{session_id}.json"
        if file_path.is_file():
            try:
                file_path.unlink()
                logger.info(f"Deleted session '{session_id}'")
                if self.active_session_id == session_id:
                    self.active_session_id = None
                    self.get_or_create_active_session()
                return True
            except Exception as exc:
                logger.error(f"Failed to delete session '{session_id}': {exc}")
        return False


# Global singleton session manager instance
chat_session_manager: ChatSessionManager = ChatSessionManager()
