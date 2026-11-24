from __future__ import annotations
import asyncio
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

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

# Supported Discord image attachment extensions for VLM queries
DISCORD_IMAGE_EXTENSIONS: Set[str] = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


# Default persistent configuration schema for discord_bot
DEFAULT_CONFIG: Dict[str, Any] = {
    "bot_token": "",
    "command_prefix": "!",
    "allow_dm": True,
    "mention_only_in_guilds": True,
    "allowed_channel_ids": [],
    "admin_user_ids": [],
    "member_user_ids": [],
    "max_history_turns": 10,
    "auto_start_on_active": True,
}

# Access-denied reply for unauthorized users
ACCESS_DENIED_MESSAGE: str = "Access denied: You do not have permission to use Ethorax resources."

# Maximum tool-chaining iterations per Discord turn
MAX_TOOL_CHAIN_STEPS: int = 4

# Safe Discord message chunk size below the 2000-character limit
DISCORD_MAX_CHUNK_LEN: int = 1950


def get_config_path() -> Path:
    # Resolves isolated extension userdata path: userdata/extensions/discord_bot/config.json
    return get_userdata_path("discord_bot") / "config.json"


def _normalize_id_list(raw_list: Any) -> List[str]:
    # Normalizes Discord snowflake ID lists into clean deduplicated string entries
    cleaned: List[str] = []
    seen: Set[str] = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            val: str = str(item).strip()
            if val and val not in seen:
                seen.add(val)
                cleaned.append(val)
    return cleaned


def _mask_token(token: str) -> str:
    # Returns a safe redacted preview of the bot token for debug logging
    clean: str = str(token or "").strip()
    if not clean:
        return "<empty>"
    if len(clean) <= 10:
        return f"<set:{len(clean)}chars>"
    return f"{clean[:4]}...{clean[-4:]} ({len(clean)} chars)"


def load_bot_config() -> Dict[str, Any]:
    # Loads config.json from userdata/extensions/discord_bot/ with default fallback
    cfg_path: Path = get_config_path()
    merged: Dict[str, Any] = dict(DEFAULT_CONFIG)
    if cfg_path.is_file():
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                disk_data: Any = json.load(fh)
            if isinstance(disk_data, dict):
                merged.update(disk_data)
        except Exception as exc:
            logger.error(f"[discord_bot] Failed to read config.json: {exc}", exc_info=True)
    else:
        logger.debug(f"[discord_bot] config.json not found at {cfg_path}; creating defaults.")
        save_bot_config(merged)

    merged["bot_token"] = str(merged.get("bot_token", "")).strip()
    merged["command_prefix"] = str(merged.get("command_prefix", "!")).strip() or "!"
    merged["allow_dm"] = bool(merged.get("allow_dm", True))
    merged["mention_only_in_guilds"] = bool(merged.get("mention_only_in_guilds", True))
    merged["allowed_channel_ids"] = _normalize_id_list(merged.get("allowed_channel_ids", []))
    merged["admin_user_ids"] = _normalize_id_list(merged.get("admin_user_ids", []))
    merged["member_user_ids"] = _normalize_id_list(merged.get("member_user_ids", []))
    try:
        merged["max_history_turns"] = max(1, min(40, int(merged.get("max_history_turns", 10))))
    except Exception:
        merged["max_history_turns"] = 10
    merged["auto_start_on_active"] = bool(merged.get("auto_start_on_active", True))
    logger.debug(
        f"[discord_bot] Loaded config: token={_mask_token(merged['bot_token'])}, "
        f"prefix='{merged['command_prefix']}', allow_dm={merged['allow_dm']}, "
        f"mention_only={merged['mention_only_in_guilds']}, "
        f"allowed_channels={len(merged['allowed_channel_ids'])}, "
        f"admins={len(merged['admin_user_ids'])}, members={len(merged['member_user_ids'])}, "
        f"max_history_turns={merged['max_history_turns']}"
    )
    return merged


def save_bot_config(config: Dict[str, Any]) -> bool:
    # Persists config.json with 4-space JSON indentation
    cfg_path: Path = get_config_path()
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload: Dict[str, Any] = dict(DEFAULT_CONFIG)
        payload.update(config)
        payload["bot_token"] = str(payload.get("bot_token", "")).strip()
        payload["command_prefix"] = str(payload.get("command_prefix", "!")).strip() or "!"
        payload["allow_dm"] = bool(payload.get("allow_dm", True))
        payload["mention_only_in_guilds"] = bool(payload.get("mention_only_in_guilds", True))
        payload["allowed_channel_ids"] = _normalize_id_list(payload.get("allowed_channel_ids", []))
        payload["admin_user_ids"] = _normalize_id_list(payload.get("admin_user_ids", []))
        payload["member_user_ids"] = _normalize_id_list(payload.get("member_user_ids", []))
        payload["max_history_turns"] = max(1, min(40, int(payload.get("max_history_turns", 10))))
        payload["auto_start_on_active"] = bool(payload.get("auto_start_on_active", True))
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=4)
        logger.info(
            f"[discord_bot] Saved config.json (token={_mask_token(payload['bot_token'])}, "
            f"admins={len(payload['admin_user_ids'])}, members={len(payload['member_user_ids'])}, "
            f"channels={len(payload['allowed_channel_ids'])})"
        )
        return True
    except Exception as exc:
        logger.error(f"[discord_bot] Failed to save config.json: {exc}", exc_info=True)
        return False


def split_discord_message(text: str, max_len: int = DISCORD_MAX_CHUNK_LEN) -> List[str]:
    # Splits long Markdown responses under Discord's 2000-char limit while keeping fenced code blocks intact
    clean: str = str(text or "").strip()
    if not clean:
        return ["(empty response)"]
    if len(clean) <= max_len:
        return [clean]

    # Reserve room for closing/reopening a fenced code block if a split lands inside ```...```
    safe_budget: int = max(200, max_len - 24)
    chunks: List[str] = []
    remaining: str = clean
    open_fence_header: str = ""

    while len(remaining) > safe_budget:
        effective_budget: int = safe_budget - len(open_fence_header)
        split_at: int = remaining.rfind("\n", 0, effective_budget)
        if split_at < int(effective_budget * 0.4):
            split_at = remaining.rfind(" ", 0, effective_budget)
        if split_at <= 0:
            split_at = effective_budget

        piece: str = remaining[:split_at].rstrip()
        remaining = remaining[split_at:].lstrip("\n")

        if open_fence_header:
            piece = f"{open_fence_header}\n{piece}"

        # Track whether a fenced code block remains open at the end of this chunk
        active_fence: str = ""
        for line in piece.splitlines():
            stripped_ln: str = line.strip()
            if stripped_ln.startswith("```"):
                if active_fence:
                    active_fence = ""
                else:
                    active_fence = stripped_ln

        if active_fence:
            piece = f"{piece}\n```"
            open_fence_header = active_fence
        else:
            open_fence_header = ""

        chunks.append(piece)

    if remaining:
        final_piece: str = f"{open_fence_header}\n{remaining}" if open_fence_header else remaining
        chunks.append(final_piece)
    return chunks


def _is_image_attachment(attachment: Any) -> bool:
    # Returns True if a Discord Attachment object represents an image file
    content_type: str = str(getattr(attachment, "content_type", "") or "").lower()
    if content_type.startswith("image/"):
        return True
    filename: str = str(getattr(attachment, "filename", "") or "").lower()
    if Path(filename).suffix in DISCORD_IMAGE_EXTENSIONS:
        return True
    url_str: str = str(getattr(attachment, "url", "") or getattr(attachment, "proxy_url", "") or "")
    if url_str:
        url_path: str = urllib.parse.urlparse(url_str).path.lower()
        if Path(url_path).suffix in DISCORD_IMAGE_EXTENSIONS:
            return True
    return False


def _is_pdf_attachment(attachment: Any) -> bool:
    # Returns True if a Discord Attachment object represents a PDF document
    content_type: str = str(getattr(attachment, "content_type", "") or "").lower()
    if "pdf" in content_type:
        return True
    filename: str = str(getattr(attachment, "filename", "") or "").lower()
    if filename.endswith(".pdf"):
        return True
    url_str: str = str(getattr(attachment, "url", "") or "")
    if url_str and urllib.parse.urlparse(url_str).path.lower().endswith(".pdf"):
        return True
    return False


def _detect_discord_image_ext(raw_bytes: bytes, filename: str = "", content_type: str = "") -> str:
    # Detects accurate image extension from magic bytes, content-type, or filename
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP":
        return "webp"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    ct_low: str = str(content_type or "").lower()
    if "png" in ct_low:
        return "png"
    if "jpeg" in ct_low or "jpg" in ct_low:
        return "jpg"
    if "webp" in ct_low:
        return "webp"
    if "gif" in ct_low:
        return "gif"
    suffix: str = Path(str(filename or "image.png")).suffix.lstrip(".").lower()
    return suffix if suffix in ("png", "jpg", "jpeg", "webp", "gif", "bmp") else "png"


def _download_url_bytes_sync(url: str, timeout: float = 20.0) -> bytes:
    # Fallback synchronous downloader for Discord CDN URLs if att.read() fails
    clean_url: str = str(url or "").strip()
    if not clean_url.lower().startswith(("http://", "https://")):
        return b""
    req = urllib.request.Request(
        clean_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(20 * 1024 * 1024)


def _ollama_post_json(url: str, payload: Dict[str, Any], timeout: float = 120.0) -> Dict[str, Any]:
    # Synchronous stdlib HTTP POST helper executed off the asyncio loop via run_in_executor
    start_ts: float = time.time()
    model_name: str = str(payload.get("model", ""))
    raw_bytes: bytes = json.dumps(payload).encode("utf-8")
    logger.debug(
        f"[discord_bot] Ollama POST {url} model='{model_name}' payload_bytes={len(raw_bytes)} timeout={timeout}s"
    )
    req: urllib.request.Request = urllib.request.Request(
        url,
        data=raw_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parsed: Dict[str, Any] = dict(json.loads(resp.read().decode("utf-8")))
            elapsed_ms: float = (time.time() - start_ts) * 1000.0
            logger.debug(
                f"[discord_bot] Ollama POST {url} model='{model_name}' completed in {elapsed_ms:.1f}ms"
            )
            return parsed
    except urllib.error.HTTPError as http_err:
        if http_err.code == 400 and "think" in payload:
            logger.debug(
                f"[discord_bot] Ollama returned HTTP 400 with 'think' flag for model='{model_name}'; retrying without 'think'."
            )
            retry_payload: Dict[str, Any] = dict(payload)
            retry_payload.pop("think", None)
            retry_req: urllib.request.Request = urllib.request.Request(
                url,
                data=json.dumps(retry_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(retry_req, timeout=timeout) as retry_resp:
                parsed_retry: Dict[str, Any] = dict(json.loads(retry_resp.read().decode("utf-8")))
                elapsed_ms = (time.time() - start_ts) * 1000.0
                logger.debug(
                    f"[discord_bot] Ollama retry POST {url} model='{model_name}' completed in {elapsed_ms:.1f}ms"
                )
                return parsed_retry
        raise


def _execute_ethorax_tool_threadsafe(tool_name: str, tool_args: Dict[str, Any]) -> Dict[str, Any]:
    # Executes backend tools directly on the worker thread; marshals only UI-bound tools onto the Qt main thread
    start_ts: float = time.time()
    ui_bound: bool = is_ui_bound_tool(tool_name)
    cur_thread: str = threading.current_thread().name

    if not ui_bound:
        logger.debug(
            f"[discord_bot] Executing pure backend tool '{tool_name}' directly on worker thread "
            f"'{cur_thread}' args={tool_args}"
        )
        try:
            res_data, _ = tool_extractor.execute_tool(tool_name, tool_args)
            elapsed_ms: float = (time.time() - start_ts) * 1000.0
            logger.debug(
                f"[discord_bot] Backend tool '{tool_name}' finished in {elapsed_ms:.1f}ms "
                f"(status={res_data.get('status', 'unknown')})"
            )
            return dict(res_data)
        except Exception as exc:
            logger.error(f"[discord_bot] Backend tool '{tool_name}' raised exception: {exc}", exc_info=True)
            return {"status": "error", "message": str(exc)}

    # UI-bound tool: marshal onto Qt main thread via QueuedConnection bridge when called from a worker thread
    if threading.current_thread() is not threading.main_thread():
        logger.debug(
            f"[discord_bot] Tool '{tool_name}' is UI-bound; marshaling from thread '{cur_thread}' "
            f"to Qt main thread (args={tool_args})"
        )
        try:
            from core.mesh import mesh_manager

            def _invoke_ui_tool() -> Dict[str, Any]:
                res_data, _ = tool_extractor.execute_tool(tool_name, tool_args)
                return dict(res_data)

            result_obj: Dict[str, Any] = dict(mesh_manager._run_on_main_thread(_invoke_ui_tool, timeout=30.0))
            elapsed_ms = (time.time() - start_ts) * 1000.0
            logger.debug(
                f"[discord_bot] UI-bound tool '{tool_name}' completed on Qt main thread in {elapsed_ms:.1f}ms "
                f"(status={result_obj.get('status', 'unknown')})"
            )
            return result_obj
        except Exception as bridge_exc:
            logger.debug(
                f"[discord_bot] Mesh main-thread bridge unavailable for '{tool_name}' ({bridge_exc}); "
                "falling back to receiver-bound QTimer.singleShot"
            )

        try:
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                done_event: threading.Event = threading.Event()
                box: Dict[str, Any] = {}

                def _invoke_on_qt() -> None:
                    try:
                        res_data, _ = tool_extractor.execute_tool(tool_name, tool_args)
                        box["result"] = res_data
                    except Exception as exc:
                        box["result"] = {"status": "error", "message": str(exc)}
                    finally:
                        done_event.set()

                # Pass app (living on Qt main thread) as context receiver so QTimer fires on the GUI event loop
                QTimer.singleShot(0, app, _invoke_on_qt)
                if done_event.wait(timeout=30.0):
                    elapsed_ms = (time.time() - start_ts) * 1000.0
                    res_out: Dict[str, Any] = dict(
                        box.get("result", {"status": "error", "message": "Empty tool result"})
                    )
                    logger.debug(
                        f"[discord_bot] UI-bound tool '{tool_name}' completed via QTimer(app) in {elapsed_ms:.1f}ms "
                        f"(status={res_out.get('status', 'unknown')})"
                    )
                    return res_out
                logger.error(f"[discord_bot] Timed out after 30s executing UI-bound tool '{tool_name}' on Qt main thread.")
                return {"status": "error", "message": f"Timed out executing UI tool '{tool_name}' on UI thread."}
        except Exception as exc:
            logger.error(f"[discord_bot] Qt UI-thread marshaling failed for '{tool_name}': {exc}", exc_info=True)

    logger.debug(f"[discord_bot] Executing UI-bound tool '{tool_name}' directly on current thread '{cur_thread}'")
    try:
        res_data, _ = tool_extractor.execute_tool(tool_name, tool_args)
        elapsed_ms = (time.time() - start_ts) * 1000.0
        logger.debug(
            f"[discord_bot] Tool '{tool_name}' finished in {elapsed_ms:.1f}ms "
            f"(status={res_data.get('status', 'unknown')})"
        )
        return dict(res_data)
    except Exception as exc:
        logger.error(f"[discord_bot] Tool '{tool_name}' failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def _filter_candidate_tools_for_prompt(prompt_text: str, settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    # Uses deterministic semantic keywords plus optional fast SLM filtering to select candidate schemas
    start_ts: float = time.time()
    summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
    if not summaries:
        logger.debug("[discord_bot] Tool filter skipped: no enabled Ethorax tools available.")
        return []

    keyword_matches: List[str] = _extract_semantic_keyword_tools(prompt_text, summaries)
    candidate_names: Set[str] = set(keyword_matches)
    logger.debug(
        f"[discord_bot] Tool filter catalog={len(summaries)} keyword_matches={sorted(candidate_names)}"
    )

    host: str = str(settings.get("ollama_host", "127.0.0.1"))
    port: int = int(settings.get("ollama_port", 11434))
    filter_model: str = get_configured_tool_filter_model(settings)

    if filter_model:
        try:
            catalog_lines: str = "\n".join(
                f"- {t['name']}: {t['description']}" for t in summaries
            )
            slm_prompt: str = (
                "Select the tool names relevant to the user request. "
                "Return ONLY a JSON array of exact tool name strings (or []).\n"
                f"Tools:\n{catalog_lines}\n"
                f"User Request: {prompt_text}\nJSON:"
            )
            slm_payload: Dict[str, Any] = {
                "model": filter_model,
                "prompt": slm_prompt,
                "stream": False,
                "keep_alive": "10m",
                "options": {
                    "temperature": 0.0,
                    "num_predict": 96,
                },
            }
            resp: Dict[str, Any] = _ollama_post_json(
                f"http://{host}:{port}/api/generate",
                slm_payload,
                timeout=12.0,
            )
            raw_text: str = str(resp.get("response", "")).strip()
            logger.debug(f"[discord_bot] Tool filter '{filter_model}' raw output: {raw_text!r}")
            valid_names: Set[str] = {t["name"] for t in summaries}
            arr_match = re.search(r"\[[^\]]*\]", raw_text, flags=re.DOTALL)
            if arr_match is not None:
                parsed = json.loads(arr_match.group(0))
                if isinstance(parsed, list):
                    for item in parsed:
                        name_str: str = str(item).strip()
                        if name_str in valid_names:
                            candidate_names.add(name_str)
        except Exception as exc:
            logger.debug(f"[discord_bot] Tool filter fallback to keywords: {exc}")

    elapsed_ms: float = (time.time() - start_ts) * 1000.0
    if not candidate_names:
        logger.debug(f"[discord_bot] Tool filter resolved 0 candidate tools in {elapsed_ms:.1f}ms")
        return []

    all_schemas: List[Dict[str, Any]] = tool_extractor.get_all_tool_schemas()
    matched_schemas: List[Dict[str, Any]] = [
        schema
        for schema in all_schemas
        if str(schema.get("function", {}).get("name", "")).strip() in candidate_names
    ]
    logger.debug(
        f"[discord_bot] Tool filter resolved {len(matched_schemas)} tool schema(s) in {elapsed_ms:.1f}ms: "
        f"{sorted(candidate_names)}"
    )
    return matched_schemas


class DiscordBotService:
    # Event-driven zero-CPU-idle Discord Bot controller running in a single daemon asyncio thread
    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client: Any = None
        self._running: bool = False
        self._connected: bool = False
        self._bot_username: str = ""
        self._bot_user_id: str = ""
        self._guild_count: int = 0
        self._last_error: str = ""
        self._history_map: Dict[str, List[Dict[str, Any]]] = {}
        self._wizard_window: Any = None

    def resolve_user_role(self, user_id: str, config: Optional[Dict[str, Any]] = None) -> str:
        # Evaluates Discord User ID against RBAC groups: Admin, Member, or Guest
        cfg: Dict[str, Any] = config if config is not None else load_bot_config()
        uid: str = str(user_id).strip()
        if uid in cfg.get("admin_user_ids", []):
            return "Admin"
        if uid in cfg.get("member_user_ids", []):
            return "Member"
        return "Guest"

    def get_status(self) -> Dict[str, Any]:
        # Returns structured runtime telemetry for discord_bot_status and Setup Wizard UI
        cfg: Dict[str, Any] = load_bot_config()
        latency_ms: Optional[float] = None
        with self._lock:
            is_connected: bool = self._connected
            is_running: bool = self._running
            username: str = self._bot_username
            guild_count: int = self._guild_count
            last_error: str = self._last_error
            client = self._client

        if is_connected and client is not None:
            try:
                raw_latency: float = float(getattr(client, "latency", 0.0))
                if raw_latency == raw_latency and raw_latency >= 0.0:
                    latency_ms = round(raw_latency * 1000.0, 1)
                guild_count = len(getattr(client, "guilds", []))
            except Exception:
                latency_ms = None

        return {
            "status": "online" if is_connected else ("connecting" if is_running else "offline"),
            "online": is_connected,
            "running": is_running,
            "bot_username": username or "Not connected",
            "latency_ms": latency_ms,
            "guild_count": guild_count,
            "admin_count": len(cfg.get("admin_user_ids", [])),
            "member_count": len(cfg.get("member_user_ids", [])),
            "token_configured": bool(cfg.get("bot_token", "")),
            "command_prefix": cfg.get("command_prefix", "!"),
            "last_error": last_error,
        }

    def start(self) -> Tuple[bool, str]:
        # Spawns the single daemon asyncio thread if token is configured and discord.py is installed
        cfg: Dict[str, Any] = load_bot_config()
        token: str = str(cfg.get("bot_token", "")).strip()
        if not token:
            msg: str = "Discord Bot Token is not configured yet. Open the Discord Bot Wizard to set it."
            with self._lock:
                self._last_error = msg
            logger.info(f"[discord_bot] {msg}")
            return False, msg

        try:
            import discord
        except ImportError:
            err_msg: str = (
                "The 'discord.py' package is not installed. "
                "Install it with: pip install discord.py"
            )
            with self._lock:
                self._last_error = err_msg
            logger.error(f"[discord_bot] {err_msg}")
            notification_manager.notify(
                title="Discord Bot Dependency Missing",
                message=err_msg,
                level="error",
            )
            return False, err_msg

        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return True, "Discord Bot is already running."
            self._running = True
            self._connected = False
            self._last_error = ""

        thread: threading.Thread = threading.Thread(
            target=self._run_event_loop,
            args=(token, discord),
            name="Ethorax-DiscordBot",
            daemon=True,
        )
        with self._lock:
            self._thread = thread
        thread.start()
        logger.info("[discord_bot] Background asyncio Discord Bot thread started.")
        return True, "Discord Bot starting..."

    def stop(self) -> Tuple[bool, str]:
        # Gracefully closes the Discord client and joins the background asyncio thread
        with self._lock:
            loop = self._loop
            client = self._client
            thread = self._thread
            was_running: bool = self._running or (thread is not None and thread.is_alive())
            self._running = False

        if not was_running:
            return True, "Discord Bot is already stopped."

        if loop is not None and client is not None and not loop.is_closed():
            try:
                fut = asyncio.run_coroutine_threadsafe(client.close(), loop)
                fut.result(timeout=6.0)
            except Exception as exc:
                logger.debug(f"[discord_bot] Client close returned: {exc}")

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5.0)

        with self._lock:
            self._connected = False
            self._bot_username = ""
            self._bot_user_id = ""
            self._guild_count = 0
            self._client = None
            self._loop = None
            self._thread = None

        logger.info("[discord_bot] Discord Bot stopped cleanly.")
        return True, "Discord Bot stopped."

    def restart(self) -> Tuple[bool, str]:
        # Stops any running Discord client and starts fresh with latest config.json
        self.stop()
        return self.start()

    def send_message_sync(
        self,
        target_id: str,
        message_text: str,
        target_type: str = "channel",
    ) -> Dict[str, Any]:
        # Dispatches a Discord message from desktop Ethorax tools into the running asyncio loop
        clean_id: str = str(target_id).strip()
        if not clean_id.isdigit():
            return {"status": "error", "message": f"Invalid numeric Discord ID: '{target_id}'"}

        with self._lock:
            loop = self._loop
            client = self._client
            connected = self._connected

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        async def _dispatch() -> Dict[str, Any]:
            numeric_id: int = int(clean_id)
            chunks: List[str] = split_discord_message(message_text)
            if target_type == "user":
                user_obj = client.get_user(numeric_id)
                if user_obj is None:
                    user_obj = await client.fetch_user(numeric_id)
                if user_obj is None:
                    return {"status": "error", "message": f"Discord user {clean_id} not found."}
                for chunk in chunks:
                    await user_obj.send(chunk)
                return {
                    "status": "success",
                    "message": f"Sent {len(chunks)} message chunk(s) via DM to user {clean_id}.",
                }

            channel_obj = client.get_channel(numeric_id)
            if channel_obj is None:
                channel_obj = await client.fetch_channel(numeric_id)
            if channel_obj is None or not hasattr(channel_obj, "send"):
                return {"status": "error", "message": f"Discord channel {clean_id} not found or not sendable."}
            for chunk in chunks:
                await channel_obj.send(chunk)
            return {
                "status": "success",
                "message": f"Sent {len(chunks)} message chunk(s) to channel {clean_id}.",
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_dispatch(), loop)
            return dict(future.result(timeout=15.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed to send message: {exc}")
            return {"status": "error", "message": f"Failed to send Discord message: {exc}"}

    def list_guilds_and_channels_sync(self, guild_filter: str = "") -> Dict[str, Any]:
        # Lists connected Discord guilds and their text channels from the running client
        with self._lock:
            loop = self._loop
            client = self._client
            connected = self._connected

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        clean_filter: str = str(guild_filter or "").strip().lower()

        async def _collect() -> Dict[str, Any]:
            guilds_out: List[Dict[str, Any]] = []
            for guild in list(getattr(client, "guilds", []) or []):
                g_id: str = str(getattr(guild, "id", ""))
                g_name: str = str(getattr(guild, "name", g_id))
                if clean_filter and clean_filter not in g_name.lower() and clean_filter not in g_id.lower():
                    continue
                channels_out: List[Dict[str, Any]] = []
                for ch in list(getattr(guild, "text_channels", []) or []):
                    channels_out.append(
                        {
                            "channel_id": str(getattr(ch, "id", "")),
                            "name": str(getattr(ch, "name", "")),
                            "category": str(getattr(getattr(ch, "category", None), "name", "") or ""),
                        }
                    )
                guilds_out.append(
                    {
                        "guild_id": g_id,
                        "guild_name": g_name,
                        "member_count": int(getattr(guild, "member_count", 0) or 0),
                        "text_channels": channels_out,
                    }
                )
            return {
                "status": "success",
                "guild_count": len(guilds_out),
                "guilds": guilds_out,
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_collect(), loop)
            return dict(future.result(timeout=15.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed listing guilds/channels: {exc}")
            return {"status": "error", "message": f"Failed listing Discord guilds/channels: {exc}"}

    def read_messages_sync(
        self,
        target_id: str,
        limit: int = 15,
        target_type: str = "channel",
    ) -> Dict[str, Any]:
        # Reads recent messages from a Discord channel or user DM channel
        clean_id: str = str(target_id or "").strip()
        if not clean_id.isdigit():
            return {"status": "error", "message": f"Invalid numeric Discord ID: '{target_id}'"}

        safe_limit: int = max(1, min(50, int(limit or 15)))
        clean_type: str = str(target_type or "channel").strip().lower()

        with self._lock:
            loop = self._loop
            client = self._client
            connected = self._connected

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        async def _fetch_history() -> Dict[str, Any]:
            numeric_id: int = int(clean_id)
            target_channel: Any = None
            target_label: str = clean_id

            if clean_type == "user":
                user_obj = client.get_user(numeric_id)
                if user_obj is None:
                    user_obj = await client.fetch_user(numeric_id)
                if user_obj is None:
                    return {"status": "error", "message": f"Discord user {clean_id} not found."}
                target_channel = user_obj.dm_channel or await user_obj.create_dm()
                target_label = f"DM:{getattr(user_obj, 'name', clean_id)}"
            else:
                target_channel = client.get_channel(numeric_id)
                if target_channel is None:
                    target_channel = await client.fetch_channel(numeric_id)
                if target_channel is None or not hasattr(target_channel, "history"):
                    return {"status": "error", "message": f"Discord channel {clean_id} not found or unreadable."}
                target_label = str(getattr(target_channel, "name", clean_id))

            rows: List[Dict[str, Any]] = []
            async for msg in target_channel.history(limit=safe_limit):
                author = getattr(msg, "author", None)
                created_at = getattr(msg, "created_at", None)
                att_names: List[str] = [
                    str(getattr(a, "filename", "file")) for a in list(getattr(msg, "attachments", []) or [])
                ]
                rows.append(
                    {
                        "message_id": str(getattr(msg, "id", "")),
                        "author_id": str(getattr(author, "id", "")) if author is not None else "",
                        "author_name": str(getattr(author, "display_name", getattr(author, "name", "Unknown")))
                        if author is not None
                        else "Unknown",
                        "timestamp": created_at.strftime("%Y-%m-%d %H:%M:%S UTC") if created_at is not None else "",
                        "content": str(getattr(msg, "content", "") or ""),
                        "attachments": att_names,
                    }
                )
            rows.reverse()
            return {
                "status": "success",
                "target_id": clean_id,
                "target_type": clean_type,
                "target_name": target_label,
                "count": len(rows),
                "messages": rows,
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_fetch_history(), loop)
            return dict(future.result(timeout=20.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed reading Discord messages: {exc}")
            return {"status": "error", "message": f"Failed reading Discord messages: {exc}"}

    def list_members_sync(
        self,
        guild_id: str = "",
        search: str = "",
        limit: int = 50,
    ) -> Dict[str, Any]:
        # Lists members visible in connected guilds alongside their Ethorax RBAC roles
        with self._lock:
            loop = self._loop
            client = self._client
            connected = self._connected

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        clean_gid: str = str(guild_id or "").strip()
        q_low: str = str(search or "").strip().lower()
        safe_limit: int = max(1, min(200, int(limit or 50)))
        cfg: Dict[str, Any] = load_bot_config()

        async def _collect_members() -> Dict[str, Any]:
            members_out: List[Dict[str, Any]] = []
            for guild in list(getattr(client, "guilds", []) or []):
                g_id: str = str(getattr(guild, "id", ""))
                if clean_gid and g_id != clean_gid:
                    continue
                g_name: str = str(getattr(guild, "name", g_id))
                for m in list(getattr(guild, "members", []) or []):
                    m_id: str = str(getattr(m, "id", ""))
                    u_name: str = str(getattr(m, "name", ""))
                    d_name: str = str(getattr(m, "display_name", u_name))
                    if q_low and q_low not in u_name.lower() and q_low not in d_name.lower() and q_low not in m_id:
                        continue
                    members_out.append(
                        {
                            "user_id": m_id,
                            "username": u_name,
                            "display_name": d_name,
                            "is_bot": bool(getattr(m, "bot", False)),
                            "guild_id": g_id,
                            "guild_name": g_name,
                            "ethorax_role": self.resolve_user_role(m_id, cfg),
                        }
                    )
                    if len(members_out) >= safe_limit:
                        break
                if len(members_out) >= safe_limit:
                    break
            return {
                "status": "success",
                "count": len(members_out),
                "members": members_out,
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_collect_members(), loop)
            return dict(future.result(timeout=15.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed listing Discord members: {exc}")
            return {"status": "error", "message": f"Failed listing Discord members: {exc}"}

    def manage_access_group(
        self,
        action: str = "list_groups",
        user_id: str = "",
        role: str = "",
        channel_id: str = "",
        allow_dm: Optional[bool] = None,
        mention_only_in_guilds: Optional[bool] = None,
        command_prefix: Optional[str] = None,
    ) -> Dict[str, Any]:
        # Reads or modifies Discord Bot RBAC groups (Admin/Member) and channel/DM policies in config.json
        clean_action: str = str(action or "list_groups").strip().lower()
        cfg: Dict[str, Any] = load_bot_config()
        admins: List[str] = list(cfg.get("admin_user_ids", []))
        members: List[str] = list(cfg.get("member_user_ids", []))
        channels: List[str] = list(cfg.get("allowed_channel_ids", []))

        if clean_action == "list_groups":
            return {
                "status": "success",
                "admin_user_ids": admins,
                "member_user_ids": members,
                "allowed_channel_ids": channels,
                "allow_dm": bool(cfg.get("allow_dm", True)),
                "mention_only_in_guilds": bool(cfg.get("mention_only_in_guilds", True)),
                "command_prefix": str(cfg.get("command_prefix", "!")),
            }

        if clean_action == "set_user_role":
            uid: str = str(user_id or "").strip()
            target_role: str = str(role or "").strip().lower()
            if not uid.isdigit():
                return {"status": "error", "message": f"Valid numeric user_id is required (got '{user_id}')."}
            admins = [x for x in admins if x != uid]
            members = [x for x in members if x != uid]
            if target_role == "admin":
                admins.append(uid)
            elif target_role == "member":
                members.append(uid)
            elif target_role != "guest":
                return {"status": "error", "message": f"Invalid role '{role}'. Use 'Admin', 'Member', or 'Guest'."}
            cfg["admin_user_ids"] = admins
            cfg["member_user_ids"] = members
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Updated Discord user {uid} to role '{target_role.capitalize()}'.",
                "admin_user_ids": admins,
                "member_user_ids": members,
            }

        if clean_action == "remove_user":
            uid = str(user_id or "").strip()
            if not uid.isdigit():
                return {"status": "error", "message": f"Valid numeric user_id is required (got '{user_id}')."}
            admins = [x for x in admins if x != uid]
            members = [x for x in members if x != uid]
            cfg["admin_user_ids"] = admins
            cfg["member_user_ids"] = members
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Removed Discord user {uid} from Admin and Member groups (now Guest).",
                "admin_user_ids": admins,
                "member_user_ids": members,
            }

        if clean_action == "add_allowed_channel":
            cid: str = str(channel_id or "").strip()
            if not cid.isdigit():
                return {"status": "error", "message": f"Valid numeric channel_id is required (got '{channel_id}')."}
            if cid not in channels:
                channels.append(cid)
            cfg["allowed_channel_ids"] = channels
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Added Discord channel {cid} to allowed channels.",
                "allowed_channel_ids": channels,
            }

        if clean_action == "remove_allowed_channel":
            cid = str(channel_id or "").strip()
            if not cid.isdigit():
                return {"status": "error", "message": f"Valid numeric channel_id is required (got '{channel_id}')."}
            channels = [x for x in channels if x != cid]
            cfg["allowed_channel_ids"] = channels
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Removed Discord channel {cid} from allowed channels.",
                "allowed_channel_ids": channels,
            }

        if clean_action == "update_policy":
            if allow_dm is not None:
                cfg["allow_dm"] = bool(allow_dm)
            if mention_only_in_guilds is not None:
                cfg["mention_only_in_guilds"] = bool(mention_only_in_guilds)
            if command_prefix is not None and str(command_prefix).strip():
                cfg["command_prefix"] = str(command_prefix).strip()
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": "Updated Discord Bot access policy.",
                "allow_dm": bool(cfg.get("allow_dm", True)),
                "mention_only_in_guilds": bool(cfg.get("mention_only_in_guilds", True)),
                "command_prefix": str(cfg.get("command_prefix", "!")),
            }

        return {
            "status": "error",
            "message": f"Unsupported action '{action}'.",
        }

    def _run_event_loop(self, token: str, discord_mod: Any) -> None:
        # Runs the isolated asyncio event loop with minimal gateway intents for ~0% idle CPU
        loop: asyncio.AbstractEventLoop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        intents = discord_mod.Intents.default()
        intents.message_content = True
        intents.presences = False
        intents.typing = False

        client = discord_mod.Client(intents=intents)
        service = self

        @client.event
        async def on_ready() -> None:
            user_str: str = str(client.user) if client.user else "Unknown"
            user_id_str: str = str(client.user.id) if client.user else ""
            guilds_cnt: int = len(client.guilds)
            guild_names: List[str] = [str(getattr(g, "name", g.id)) for g in client.guilds]
            with service._lock:
                service._connected = True
                service._bot_username = user_str
                service._bot_user_id = user_id_str
                service._guild_count = guilds_cnt
                service._last_error = ""
            logger.info(
                f"[discord_bot] Connected as '{user_str}' (id={user_id_str}) across {guilds_cnt} guild(s)."
            )
            logger.debug(f"[discord_bot] Connected guilds: {guild_names}")

        @client.event
        async def on_disconnect() -> None:
            with service._lock:
                service._connected = False
            logger.warning("[discord_bot] Gateway disconnected from Discord.")

        @client.event
        async def on_resumed() -> None:
            with service._lock:
                service._connected = True
            logger.info("[discord_bot] Gateway session resumed with Discord.")

        @client.event
        async def on_message(message: Any) -> None:
            await service._handle_incoming_message(client, message, discord_mod)

        with self._lock:
            self._loop = loop
            self._client = client

        try:
            loop.run_until_complete(client.start(token))
        except Exception as exc:
            err_text: str = f"Discord Bot connection error: {exc}"
            with self._lock:
                self._last_error = err_text
            logger.error(f"[discord_bot] {err_text}")
        finally:
            try:
                if not client.is_closed():
                    loop.run_until_complete(client.close())
            except Exception as close_exc:
                logger.debug(f"[discord_bot] Cleanup close warning: {close_exc}")
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception as gather_exc:
                logger.debug(f"[discord_bot] Pending task cleanup warning: {gather_exc}")
            try:
                loop.close()
            except Exception as loop_exc:
                logger.debug(f"[discord_bot] Loop close warning: {loop_exc}")
            with self._lock:
                self._connected = False
                self._running = False
                self._client = None
                self._loop = None

    def _should_trigger_on_message(
        self,
        client: Any,
        message: Any,
        cfg: Dict[str, Any],
        discord_mod: Any,
    ) -> Tuple[bool, str, bool]:
        # Checks DM/guild filters, allowed channels, prefix commands, and @Bot mentions
        if message.author.bot:
            return False, "", False
        if client.user is not None and message.author.id == client.user.id:
            return False, "", False

        is_dm: bool = isinstance(message.channel, discord_mod.DMChannel)
        ch_id: str = str(message.channel.id)
        author_id: str = str(message.author.id)
        if is_dm:
            if not bool(cfg.get("allow_dm", True)):
                logger.debug(f"[discord_bot] Ignoring DM from user={author_id} (allow_dm=False)")
                return False, "", False
        else:
            allowed_channels: List[str] = list(cfg.get("allowed_channel_ids", []))
            if allowed_channels and ch_id not in allowed_channels:
                logger.debug(
                    f"[discord_bot] Ignoring message in channel={ch_id} from user={author_id} "
                    "(channel not in allowed_channel_ids)"
                )
                return False, "", False

        raw_content: str = str(message.content or "").strip()
        attachments_list: List[Any] = list(getattr(message, "attachments", []) or [])
        has_media_att: bool = any(
            _is_image_attachment(att) or _is_pdf_attachment(att) for att in attachments_list
        )
        if not raw_content and not has_media_att:
            logger.debug(f"[discord_bot] Ignoring empty message content from user={author_id} in channel={ch_id}")
            return False, "", False

        prefix: str = str(cfg.get("command_prefix", "!")).strip() or "!"
        if raw_content.startswith(prefix):
            cmd_body: str = raw_content[len(prefix):].strip()
            logger.debug(
                f"[discord_bot] Triggered via prefix '{prefix}' from user={author_id} "
                f"in {'DM' if is_dm else f'channel={ch_id}'}: {cmd_body[:120]!r}"
            )
            return True, cmd_body, True

        if is_dm:
            logger.debug(
                f"[discord_bot] Triggered via DM from user={author_id} "
                f"(has_media={has_media_att}): {raw_content[:120]!r}"
            )
            return True, raw_content, False

        mention_only: bool = bool(cfg.get("mention_only_in_guilds", True))
        if mention_only:
            if client.user is None:
                return False, "", False
            mention_a: str = f"<@{client.user.id}>"
            mention_b: str = f"<@!{client.user.id}>"
            if mention_a not in raw_content and mention_b not in raw_content:
                logger.debug(
                    f"[discord_bot] Ignoring guild message in channel={ch_id} from user={author_id} "
                    "(mention_only_in_guilds=True and bot not mentioned)"
                )
                return False, "", False
            stripped: str = raw_content.replace(mention_a, "").replace(mention_b, "").strip()
            logger.debug(
                f"[discord_bot] Triggered via guild @mention from user={author_id} in channel={ch_id} "
                f"(has_media={has_media_att}): {stripped[:120]!r}"
            )
            return True, stripped, False

        logger.debug(
            f"[discord_bot] Triggered via open guild channel={ch_id} from user={author_id} "
            f"(has_media={has_media_att}): {raw_content[:120]!r}"
        )
        return True, raw_content, False

    async def _send_chunked_reply(self, message: Any, text: str) -> None:
        # Replies to Discord message in <=1950 char chunks
        chunks: List[str] = split_discord_message(text)
        logger.debug(
            f"[discord_bot] Sending reply to channel={message.channel.id} "
            f"(chars={len(text)}, chunks={len(chunks)})"
        )
        for idx, chunk in enumerate(chunks):
            if idx == 0:
                await message.reply(chunk, mention_author=False)
            else:
                await message.channel.send(chunk)

    async def _handle_incoming_message(self, client: Any, message: Any, discord_mod: Any) -> None:
        # Enforces RBAC before processing prefix commands or Ollama LLM turns
        turn_start_ts: float = time.time()
        cfg: Dict[str, Any] = load_bot_config()
        triggered, body, is_prefix_cmd = self._should_trigger_on_message(client, message, cfg, discord_mod)
        if not triggered:
            return

        user_id: str = str(message.author.id)
        author_name: str = str(getattr(message.author, "name", user_id))
        role: str = self.resolve_user_role(user_id, cfg)
        context_key: str = f"{message.channel.id}:{user_id}"
        logger.info(
            f"[discord_bot] Incoming {'prefix command' if is_prefix_cmd else 'message'} from "
            f"'{author_name}' (id={user_id}, role={role}, channel={message.channel.id})"
        )
        logger.debug(f"[discord_bot] Message payload (context={context_key}): {body[:200]!r}")

        # Fast-path prefix commands (no LLM invocation needed)
        if is_prefix_cmd:
            parts: List[str] = body.split(maxsplit=1)
            cmd_name: str = parts[0].lower() if parts else ""
            cmd_rest: str = parts[1].strip() if len(parts) > 1 else ""

            if cmd_name == "whoami":
                logger.debug(f"[discord_bot] Handling !whoami for user={user_id} role={role}")
                await self._send_chunked_reply(
                    message,
                    f"Discord User ID: `{user_id}`\nEthorax Role: **{role}**",
                )
                return

            if role == "Guest":
                logger.warning(f"[discord_bot] RBAC denied prefix command '!{cmd_name}' for Guest user={user_id}")
                await self._send_chunked_reply(message, ACCESS_DENIED_MESSAGE)
                return

            if cmd_name == "clear":
                prev_len: int = len(self._history_map.get(context_key, []))
                self._history_map.pop(context_key, None)
                logger.info(f"[discord_bot] Cleared {prev_len} cached message(s) for context={context_key}")
                await self._send_chunked_reply(message, "Conversation context cleared.")
                return

            if cmd_name == "tools":
                if role != "Admin":
                    logger.warning(f"[discord_bot] RBAC denied '!tools' for role={role} user={user_id}")
                    await self._send_chunked_reply(
                        message,
                        "Access denied: Only **Admin** users may list or execute Ethorax tools.",
                    )
                    return
                summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
                logger.debug(f"[discord_bot] Returning {len(summaries)} tool summaries for !tools")
                if not summaries:
                    await self._send_chunked_reply(message, "No enabled Ethorax tools found.")
                    return
                lines: List[str] = [f"**Enabled Ethorax Tools ({len(summaries)}):**"]
                for tool_item in summaries:
                    lines.append(f"- `{tool_item['name']}`: {tool_item['description']}")
                await self._send_chunked_reply(message, "\n".join(lines))
                return

            if cmd_name == "run":
                if role != "Admin":
                    logger.warning(f"[discord_bot] RBAC denied '!run' for role={role} user={user_id}")
                    await self._send_chunked_reply(
                        message,
                        "Access denied: Only **Admin** users may execute Ethorax tools.",
                    )
                    return
                if not cmd_rest:
                    await self._send_chunked_reply(
                        message,
                        "Usage: `!run <tool_name> [json_args]`",
                    )
                    return
                run_parts: List[str] = cmd_rest.split(maxsplit=1)
                tool_name: str = run_parts[0].strip()
                tool_args: Dict[str, Any] = {}
                if len(run_parts) > 1 and run_parts[1].strip():
                    try:
                        parsed_args = json.loads(run_parts[1].strip())
                        if not isinstance(parsed_args, dict):
                            await self._send_chunked_reply(
                                message,
                                "Error: `[json_args]` must be a JSON object (e.g. `{\"key\": \"value\"}`).",
                            )
                            return
                        tool_args = parsed_args
                    except Exception as exc:
                        logger.debug(f"[discord_bot] Invalid JSON args for !run '{tool_name}': {exc}")
                        await self._send_chunked_reply(
                            message,
                            f"Invalid JSON arguments: `{exc}`",
                        )
                        return

                logger.info(f"[discord_bot] Executing direct Admin !run tool='{tool_name}' args={tool_args}")
                async with message.channel.typing():
                    loop = asyncio.get_running_loop()
                    result_data = await loop.run_in_executor(
                        None,
                        _execute_ethorax_tool_threadsafe,
                        tool_name,
                        tool_args,
                    )
                formatted_out: str = json.dumps(result_data, indent=4)
                await self._send_chunked_reply(
                    message,
                    f"**Tool `{tool_name}` result:**\n```json\n{formatted_out}\n```",
                )
                return

            if cmd_name == "research":
                if role != "Admin":
                    logger.warning(f"[discord_bot] RBAC denied '!research' for role={role} user={user_id}")
                    await self._send_chunked_reply(
                        message,
                        "Access denied: Only **Admin** users may run Deep Research.",
                    )
                    return
                if not searxng_manager.is_available():
                    await self._send_chunked_reply(
                        message,
                        "Deep Research requires an active approved SearXNG instance in Ethorax Settings.",
                    )
                    return
                if not cmd_rest:
                    await self._send_chunked_reply(
                        message,
                        "Usage: `!research <topic or research question>`",
                    )
                    return
                logger.info(f"[discord_bot] Executing Admin !research topic='{cmd_rest[:120]}'")
                async with message.channel.typing():
                    loop = asyncio.get_running_loop()
                    res_obj: Dict[str, Any] = await loop.run_in_executor(
                        None,
                        deep_research_engine.run_research,
                        cmd_rest,
                    )
                if str(res_obj.get("status", "")).lower() != "success":
                    await self._send_chunked_reply(
                        message,
                        f"Deep Research failed: {res_obj.get('message', 'Unknown error')}",
                    )
                    return
                report_text: str = str(
                    res_obj.get("report_markdown") or res_obj.get("report", "No report produced.")
                )
                await self._send_chunked_reply(message, report_text)
                res_images: List[str] = list(res_obj.get("image_paths", []) or [])
                if res_images:
                    files_to_send: List[Any] = []
                    for rel_img in res_images[:3]:
                        abs_img: Path = resolve_ethorax_path(rel_img)
                        if abs_img.is_file():
                            files_to_send.append(discord_mod.File(str(abs_img)))
                    if files_to_send:
                        try:
                            await message.channel.send(files=files_to_send)
                        except Exception as img_exc:
                            logger.debug(f"[discord_bot] Failed sending research images: {img_exc}")
                return

            # If an unrecognized prefix command was sent, treat the remaining text as natural-language prompt
            logger.debug(f"[discord_bot] Unrecognized prefix '!{cmd_name}'; falling through to LLM turn.")
            if not body:
                return

        # Enforce RBAC for natural-language LLM interaction
        if role == "Guest":
            logger.warning(f"[discord_bot] RBAC denied LLM message for Guest user={user_id}")
            await self._send_chunked_reply(message, ACCESS_DENIED_MESSAGE)
            return

        # Collect image and PDF attachments from current message, replied-to message, and embeds
        source_messages: List[Any] = [message]
        msg_ref: Any = getattr(message, "reference", None)
        if msg_ref is not None:
            ref_msg: Any = getattr(msg_ref, "resolved", None)
            if ref_msg is None and getattr(msg_ref, "message_id", None):
                try:
                    ref_msg = await message.channel.fetch_message(int(msg_ref.message_id))
                except Exception as ref_exc:
                    logger.debug(f"[discord_bot] Could not fetch replied-to message: {ref_exc}")
            if ref_msg is not None:
                source_messages.append(ref_msg)

        image_attachments: List[Any] = []
        pdf_attachments: List[Any] = []
        embed_image_urls: List[str] = []

        for src_msg in source_messages:
            for att in list(getattr(src_msg, "attachments", []) or []):
                if _is_image_attachment(att):
                    image_attachments.append(att)
                elif _is_pdf_attachment(att):
                    pdf_attachments.append(att)
            for emb in list(getattr(src_msg, "embeds", []) or []):
                emb_img = getattr(emb, "image", None)
                emb_thumb = getattr(emb, "thumbnail", None)
                for candidate_obj in (emb_img, emb_thumb):
                    cand_url: str = str(getattr(candidate_obj, "url", "") or "").strip()
                    if cand_url and cand_url.lower().startswith(("http://", "https://")) and cand_url not in embed_image_urls:
                        embed_image_urls.append(cand_url)

        saved_image_rel_paths: List[str] = []
        saved_pdf_rel_paths: List[str] = []
        loop = asyncio.get_running_loop()

        if image_attachments or (not image_attachments and embed_image_urls):
            ethorax_settings: Dict[str, Any] = load_settings()
            configured_vlm: str = get_configured_vlm_model(ethorax_settings)
            if image_attachments and not configured_vlm:
                logger.warning(
                    f"[discord_bot] User={user_id} sent {len(image_attachments)} image(s) but vlm_model is unset."
                )
                await self._send_chunked_reply(
                    message,
                    "Image input requires a Vision Language Model (VLM) such as `moondream:latest` "
                    "to be configured in Ethorax **Settings -> AI & Ollama**.",
                )
                return

            if configured_vlm:
                for att in image_attachments[:4]:
                    raw_img_bytes: bytes = b""
                    att_name: str = str(getattr(att, "filename", "image.png") or "image.png")
                    att_ct: str = str(getattr(att, "content_type", "") or "")
                    try:
                        raw_img_bytes = await att.read()
                    except Exception as read_exc:
                        logger.warning(
                            f"[discord_bot] att.read() failed for '{att_name}' ({read_exc}); trying CDN URL fallback."
                        )
                    if not raw_img_bytes:
                        fallback_url: str = str(getattr(att, "url", "") or getattr(att, "proxy_url", "") or "")
                        if fallback_url:
                            try:
                                raw_img_bytes = await loop.run_in_executor(
                                    None,
                                    _download_url_bytes_sync,
                                    fallback_url,
                                )
                            except Exception as dl_exc:
                                logger.error(
                                    f"[discord_bot] CDN fallback download failed for '{att_name}': {dl_exc}"
                                )
                    if raw_img_bytes:
                        ext: str = _detect_discord_image_ext(raw_img_bytes, filename=att_name, content_type=att_ct)
                        rel_path: str = save_chat_image_bytes(raw_img_bytes, ext=ext)
                        saved_image_rel_paths.append(rel_path)
                        logger.info(
                            f"[discord_bot] Saved Discord image '{att_name}' ({len(raw_img_bytes)} bytes) -> '{rel_path}'"
                        )

                if not saved_image_rel_paths and embed_image_urls:
                    for emb_u in embed_image_urls[:2]:
                        try:
                            raw_emb: bytes = await loop.run_in_executor(None, _download_url_bytes_sync, emb_u)
                            if raw_emb:
                                ext = _detect_discord_image_ext(raw_emb, filename=urllib.parse.urlparse(emb_u).path)
                                rel_path = save_chat_image_bytes(raw_emb, ext=ext)
                                saved_image_rel_paths.append(rel_path)
                                logger.info(
                                    f"[discord_bot] Saved Discord embed image ({len(raw_emb)} bytes) -> '{rel_path}'"
                                )
                        except Exception as emb_exc:
                            logger.debug(f"[discord_bot] Embed image download skipped: {emb_exc}")

        for pdf_att in pdf_attachments[:3]:
            raw_pdf: bytes = b""
            pdf_name: str = str(getattr(pdf_att, "filename", "document.pdf") or "document.pdf")
            try:
                raw_pdf = await pdf_att.read()
            except Exception as pdf_exc:
                fallback_pdf_url: str = str(getattr(pdf_att, "url", "") or getattr(pdf_att, "proxy_url", "") or "")
                if fallback_pdf_url:
                    try:
                        raw_pdf = await loop.run_in_executor(None, _download_url_bytes_sync, fallback_pdf_url)
                    except Exception:
                        logger.error(f"[discord_bot] Failed downloading PDF '{pdf_name}': {pdf_exc}")
            if raw_pdf:
                rel_pdf: str = save_chat_pdf_bytes(raw_pdf, original_name=pdf_name)
                saved_pdf_rel_paths.append(rel_pdf)
                logger.info(f"[discord_bot] Saved Discord PDF '{pdf_name}' ({len(raw_pdf)} bytes) -> '{rel_pdf}'")

        if not body and not saved_image_rel_paths and not saved_pdf_rel_paths:
            await self._send_chunked_reply(
                message,
                f"Hello! You are authorized as **{role}**. Ask a question or type `{cfg.get('command_prefix', '!')}whoami`.",
            )
            return

        if body:
            effective_prompt: str = body
        elif saved_image_rel_paths:
            effective_prompt = "Describe and analyze this image."
        else:
            effective_prompt = "Summarize this attached PDF document."

        async with message.channel.typing():
            reply_text: str = await loop.run_in_executor(
                None,
                self._run_llm_turn_sync,
                context_key,
                effective_prompt,
                role,
                int(cfg.get("max_history_turns", 10)),
                saved_image_rel_paths,
                saved_pdf_rel_paths,
            )

        await self._send_chunked_reply(message, reply_text)
        total_ms: float = (time.time() - turn_start_ts) * 1000.0
        logger.debug(
            f"[discord_bot] Completed Discord message turn for context={context_key} "
            f"in {total_ms:.1f}ms (reply_chars={len(reply_text)}, "
            f"images={len(saved_image_rel_paths)}, pdfs={len(saved_pdf_rel_paths)})"
        )

    def _run_llm_turn_sync(
        self,
        context_key: str,
        user_prompt: str,
        role: str,
        max_history_turns: int,
        image_rel_paths: Optional[List[str]] = None,
        pdf_rel_paths: Optional[List[str]] = None,
    ) -> str:
        # Headless thread-safe Ollama /api/chat + Main-LLM-first VLM/PDF tool + RBAC pipeline (no QThread)
        turn_start_ts: float = time.time()
        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        has_images: bool = bool(image_rel_paths)
        has_pdfs: bool = bool(pdf_rel_paths)
        vlm_model: str = get_configured_vlm_model(settings)
        if has_images and not vlm_model:
            return (
                "Image input requires a Vision Language Model (VLM) such as `moondream:latest` "
                "to be configured in Ethorax Settings -> AI & Ollama."
            )

        # User prompts always go to the Main LLM first; VLM and PDF readers are invoked as tools
        active_model: str = get_configured_main_model(settings)
        endpoint: str = f"http://{host}:{port}/api/chat"

        history: List[Dict[str, Any]] = list(self._history_map.get(context_key, []))
        clean_prompt: str = str(user_prompt or "").strip()
        annotated_parts: List[str] = [clean_prompt]
        if has_images and image_rel_paths:
            joined_paths: str = ", ".join(image_rel_paths)
            annotated_parts.append(
                f"[Attached image(s): {joined_paths} — use the 'analyze_image' tool if you need to inspect them]"
            )
        if has_pdfs and pdf_rel_paths:
            joined_pdfs: str = ", ".join(pdf_rel_paths)
            annotated_parts.append(
                f"[Attached PDF(s): {joined_pdfs} — use the 'read_pdf' tool to extract and read them]"
            )
        annotated_prompt: str = "\n".join(annotated_parts)

        history.append({"role": "user", "content": annotated_prompt})

        # Keep rolling window bounded by max_history_turns (2 messages per turn)
        max_entries: int = max(2, max_history_turns * 2)
        if len(history) > max_entries:
            history = history[-max_entries:]

        # Admin receives filtered Ethorax tools + always-active save_memory; Member receives media readers only
        from core.llm.ollama_workers import build_contextual_system_prompt
        from core.tool_registry import ensure_save_memory_schema

        history_has_images: bool = has_images or any(
            "[Attached image(s):" in str(m.get("content", "")) for m in history
        )
        history_has_pdfs: bool = has_pdfs or any(
            "[Attached PDF(s):" in str(m.get("content", "")) for m in history
        )

        candidate_schemas: List[Dict[str, Any]] = []
        if role == "Admin":
            candidate_schemas = _filter_candidate_tools_for_prompt(clean_prompt, settings)
            existing_names: Set[str] = {
                str(s.get("function", {}).get("name", "")).strip()
                for s in candidate_schemas
                if isinstance(s, dict)
            }
            if history_has_images and "analyze_image" not in existing_names:
                candidate_schemas.extend(tool_extractor.filter_schemas_by_names(["analyze_image"]))
                existing_names.add("analyze_image")
            if history_has_pdfs and "read_pdf" not in existing_names:
                candidate_schemas.extend(tool_extractor.filter_schemas_by_names(["read_pdf"]))
            candidate_schemas = ensure_save_memory_schema(candidate_schemas)
        else:
            media_tools: List[str] = []
            if history_has_images:
                media_tools.append("analyze_image")
            if history_has_pdfs:
                media_tools.append("read_pdf")
            if media_tools:
                candidate_schemas = tool_extractor.filter_schemas_by_names(media_tools)

        allow_tools: bool = len(candidate_schemas) > 0
        valid_tool_names: Set[str] = {
            str(s.get("function", {}).get("name", "")).strip()
            for s in candidate_schemas
            if isinstance(s, dict) and s.get("function", {}).get("name")
        }

        # Build unified contextual system prompt with analyze_image, web_search, ReAct completeness, and Memory rules
        date_context: str = format_system_date_context()
        owner_name: str = str(settings.get("username", "")).strip() or "the user"
        base_discord_prompt: str = (
            f"Your name is Ethorax, a local desktop AI assistant responding via Discord. "
            f"The Ethorax workstation owner's name is '{owner_name}'. "
            "Never confuse your assistant name (Ethorax) with the user's personal name. "
            "Be concise, helpful, and direct. Format responses using clean standard Markdown "
            "(headings, bullet lists, tables, bold text, inline code, and fenced code blocks where appropriate). "
            f"{date_context}"
        )
        system_prompt: str = build_contextual_system_prompt(base_discord_prompt, tools=candidate_schemas)

        try:
            from core.memory import memory_engine

            mem_ctx: str = memory_engine.build_memory_context_for_prompt(clean_prompt)
            if mem_ctx:
                system_prompt = f"{system_prompt}\n\n{mem_ctx}"
        except Exception as mem_exc:
            logger.debug(f"[discord_bot] Memory context skipped: {mem_exc}")

        logger.debug(
            f"[discord_bot] Starting LLM turn: context={context_key}, role={role}, model='{active_model}', "
            f"images={len(image_rel_paths or [])}, pdfs={len(pdf_rel_paths or [])}, history_msgs={len(history)}, "
            f"candidate_tools={sorted(valid_tool_names)}, date_ctx='{date_context}'"
        )

        working_messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}] + list(history)
        final_reply: str = ""
        executed_tools: Set[str] = set()
        searched_after_image: bool = False
        discord_nudge_count: int = 0
        override_schemas: Optional[List[Dict[str, Any]]] = None

        for step_idx in range(MAX_TOOL_CHAIN_STEPS + 1):
            active_step_schemas: List[Dict[str, Any]] = (
                override_schemas if override_schemas is not None else candidate_schemas
            )
            override_schemas = None
            step_valid_names: Set[str] = {
                str(s.get("function", {}).get("name", "")).strip()
                for s in active_step_schemas
                if isinstance(s, dict) and s.get("function", {}).get("name")
            }

            payload: Dict[str, Any] = {
                "model": active_model,
                "messages": working_messages,
                "stream": False,
                "think": False,
                "keep_alive": "10m",
                "options": {
                    "temperature": 0.2,
                    "num_ctx": 4096,
                },
            }
            if allow_tools and active_step_schemas and step_idx < MAX_TOOL_CHAIN_STEPS:
                payload["tools"] = active_step_schemas

            logger.debug(
                f"[discord_bot] LLM chain step {step_idx + 1}/{MAX_TOOL_CHAIN_STEPS + 1}: "
                f"model='{active_model}', messages={len(working_messages)}, tools_attached={len(payload.get('tools', []))}"
            )
            try:
                resp_json: Dict[str, Any] = _ollama_post_json(endpoint, payload, timeout=120.0)
            except Exception as exc:
                logger.error(f"[discord_bot] Ollama /api/chat failed at step {step_idx + 1}: {exc}", exc_info=True)
                return f"Could not reach local Ollama ({host}:{port}): {exc}"

            msg_obj: Dict[str, Any] = resp_json.get("message", {})
            raw_content: str = str(msg_obj.get("content", "")).strip()
            tool_calls: List[Dict[str, Any]] = []

            if allow_tools and step_idx < MAX_TOOL_CHAIN_STEPS:
                raw_tcs: List[Dict[str, Any]] = list(msg_obj.get("tool_calls", []) or [])
                for raw_tc in raw_tcs:
                    norm_tc = _normalize_single_tool_call(raw_tc)
                    if norm_tc is not None:
                        tc_name: str = str(norm_tc.get("function", {}).get("name", "")).strip()
                        if tc_name in step_valid_names:
                            tool_calls.append(norm_tc)

                if tool_calls:
                    logger.debug(f"[discord_bot] Parsed {len(tool_calls)} native tool call(s) from Ollama response.")

                # Fallback parser for models like phi4-mini that emit JSON tool calls in message.content
                if not tool_calls and raw_content and step_valid_names:
                    extracted = _extract_text_tool_calls(raw_content)
                    tool_calls = [
                        tc
                        for tc in extracted
                        if str(tc.get("function", {}).get("name", "")).strip() in step_valid_names
                    ]
                    if tool_calls:
                        logger.debug(
                            f"[discord_bot] Extracted {len(tool_calls)} text-JSON fallback tool call(s) from content."
                        )

            if tool_calls and allow_tools:
                for call in tool_calls:
                    fn_obj: Dict[str, Any] = call.get("function", {})
                    t_name: str = str(fn_obj.get("name", "")).strip()
                    t_args: Dict[str, Any] = _normalize_tool_arguments(
                        fn_obj.get("arguments", fn_obj.get("parameters", {}))
                    )
                    logger.info(f"[discord_bot] {role} tool call: '{t_name}' args={t_args}")
                    tool_result: Dict[str, Any] = _execute_ethorax_tool_threadsafe(t_name, t_args)
                    if t_name == "web_search" and "analyze_image" in executed_tools:
                        searched_after_image = True
                    executed_tools.add(t_name)
                    formatted_res: str = json.dumps(tool_result, indent=4)
                    logger.debug(
                        f"[discord_bot] Tool '{t_name}' result status={tool_result.get('status', 'unknown')} "
                        f"payload_chars={len(formatted_res)}"
                    )

                    working_messages.append({
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": t_name,
                                    "arguments": t_args,
                                }
                            }
                        ],
                    })
                    working_messages.append({
                        "role": "tool",
                        "name": t_name,
                        "content": formatted_res,
                    })
                continue

            # ReAct Completeness Gate for Discord: enforce missing analyze_image or post-image web_search before final reply
            if allow_tools and step_idx < MAX_TOOL_CHAIN_STEPS and discord_nudge_count < 2:
                prompt_low: str = clean_prompt.lower()
                if (
                    history_has_images
                    and "analyze_image" in valid_tool_names
                    and "analyze_image" not in executed_tools
                ):
                    discord_nudge_count += 1
                    override_schemas = tool_extractor.filter_schemas_by_names(["analyze_image"])
                    working_messages.append(
                        {
                            "role": "user",
                            "content": (
                                "You have not inspected the attached image yet. Call the 'analyze_image' tool now on the "
                                "attached image path and ask for ALL visible text, account usernames/handles, names, and visual details."
                            ),
                        }
                    )
                    logger.info("[discord_bot] ReAct Completeness Check: forcing 'analyze_image' before final reply.")
                    continue

                wants_search: bool = bool(
                    re.search(
                        r"\b(?:online\s+search|web\s+search|search\s+online|look\s+up|google|find\s+online|check\s+online|search\s+for|search\s+about|based\s+on\s+the\s+account)\b",
                        prompt_low,
                    )
                ) or ("analyze_image" in executed_tools and bool(re.search(r"\bsearch\b", prompt_low)))

                need_post_image_search: bool = (
                    "analyze_image" in executed_tools and not searched_after_image
                )
                if (
                    "web_search" in valid_tool_names
                    and wants_search
                    and ("web_search" not in executed_tools or need_post_image_search)
                ):
                    discord_nudge_count += 1
                    override_schemas = tool_extractor.filter_schemas_by_names(["web_search"])
                    working_messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Do not answer yet — you still need to perform the online search requested in the prompt. "
                                "Call the 'web_search' tool now using the account name, handle, or subject identified in the image."
                            ),
                        }
                    )
                    logger.info("[discord_bot] ReAct Completeness Check: forcing 'web_search' after image inspection.")
                    continue

            cleaned_reply: str = re.sub(
                r"<think>.*?</think>",
                "",
                raw_content,
                flags=re.DOTALL | re.IGNORECASE,
            ).strip()
            final_reply = cleaned_reply or "Done."
            break

        history.append({"role": "assistant", "content": final_reply})
        if len(history) > max_entries:
            history = history[-max_entries:]
        self._history_map[context_key] = history
        total_turn_ms: float = (time.time() - turn_start_ts) * 1000.0
        logger.info(
            f"[discord_bot] LLM turn finished for context={context_key} model='{active_model}' "
            f"in {total_turn_ms:.1f}ms (reply_chars={len(final_reply)})"
        )
        return final_reply

    def open_wizard_ui(self) -> Dict[str, Any]:
        # Opens the PySide6 Discord Bot Setup Wizard dialog non-blockingly on the UI thread
        logger.debug("[discord_bot] Opening Discord Bot Setup Wizard dialog.")
        try:
            from extensions.discord_bot.gui import DiscordBotWizardDialog

            if self._wizard_window is not None:
                try:
                    self._wizard_window.close()
                except Exception:
                    self._wizard_window = None

            self._wizard_window = DiscordBotWizardDialog(bot_service=self)
            self._wizard_window.show()
            self._wizard_window.raise_()
            self._wizard_window.activateWindow()
            logger.info("[discord_bot] Discord Bot Setup Wizard opened successfully.")
            return {
                "status": "success",
                "action": "opened_discord_bot_wizard",
                "message": "Discord Bot Setup Wizard opened.",
            }
        except Exception as exc:
            logger.error(f"[discord_bot] Failed to open Setup Wizard UI: {exc}", exc_info=True)
            return {"status": "error", "message": f"Failed to open Discord Bot Wizard: {exc}"}


# Singleton service instance shared across lifecycle hooks, tools, and Setup Wizard GUI
discord_bot_service: DiscordBotService = DiscordBotService()


def on_active() -> None:
    # Ethorax extension activation hook: auto-starts bot in background thread if configured
    logger.debug("[discord_bot] Lifecycle hook on_active() invoked.")
    cfg: Dict[str, Any] = load_bot_config()
    if cfg.get("bot_token") and bool(cfg.get("auto_start_on_active", True)):
        ok, msg = discord_bot_service.start()
        if ok:
            logger.info(f"[discord_bot] on_active: {msg}")
        else:
            logger.warning(f"[discord_bot] on_active: {msg}")
    else:
        logger.info("[discord_bot] Extension activated (waiting for Bot Token in Setup Wizard).")


def on_deactive() -> None:
    # Ethorax extension deactivation hook: cleanly shuts down Discord client and thread
    logger.debug("[discord_bot] Lifecycle hook on_deactive() invoked.")
    discord_bot_service.stop()
    if discord_bot_service._wizard_window is not None:
        try:
            discord_bot_service._wizard_window.close()
        except Exception:
            discord_bot_service._wizard_window = None


def discord_bot_status(**kwargs: Any) -> Dict[str, Any]:
    # Tool: returns current Discord Bot connection telemetry
    status_info: Dict[str, Any] = discord_bot_service.get_status()
    logger.debug(f"[discord_bot] Tool 'discord_bot_status' returned: {status_info}")
    return {
        "status": "success",
        "result": status_info,
    }


def discord_bot_control(action: str = "status", **kwargs: Any) -> Dict[str, Any]:
    # Tool: starts, stops, or restarts the Discord Bot worker
    clean_action: str = str(action).strip().lower()
    logger.info(f"[discord_bot] Tool 'discord_bot_control' requested action='{clean_action}'")
    if clean_action == "start":
        ok, msg = discord_bot_service.start()
    elif clean_action == "stop":
        ok, msg = discord_bot_service.stop()
    elif clean_action == "restart":
        ok, msg = discord_bot_service.restart()
    else:
        logger.warning(f"[discord_bot] Unsupported discord_bot_control action='{action}'")
        return {
            "status": "error",
            "message": f"Unsupported action '{action}'. Use 'start', 'stop', or 'restart'.",
        }
    bot_status: Dict[str, Any] = discord_bot_service.get_status()
    logger.debug(f"[discord_bot] Tool 'discord_bot_control' action='{clean_action}' ok={ok} msg='{msg}'")
    return {
        "status": "success" if ok else "error",
        "message": msg,
        "bot_status": bot_status,
    }


def discord_send_message(
    target_id: str = "",
    message: str = "",
    target_type: str = "channel",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: sends a message via Discord Bot to a channel or user ID
    clean_target: str = str(target_id).strip()
    clean_type: str = str(target_type or "channel").strip().lower()
    logger.info(
        f"[discord_bot] Tool 'discord_send_message' target_type='{clean_type}' target_id='{clean_target}' "
        f"chars={len(str(message))}"
    )
    if not clean_target or not str(message).strip():
        logger.warning("[discord_bot] Tool 'discord_send_message' rejected: missing target_id or message.")
        return {
            "status": "error",
            "message": "Both 'target_id' and 'message' are required.",
        }
    return discord_bot_service.send_message_sync(
        target_id=clean_target,
        message_text=str(message),
        target_type=clean_type,
    )


def discord_list_guilds_and_channels(guild_filter: str = "", **kwargs: Any) -> Dict[str, Any]:
    # Tool: lists connected Discord servers and their text channels
    return discord_bot_service.list_guilds_and_channels_sync(guild_filter=guild_filter)


def discord_read_messages(
    target_id: str = "",
    limit: int = 15,
    target_type: str = "channel",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: reads recent messages from a Discord channel or user DM
    return discord_bot_service.read_messages_sync(
        target_id=target_id,
        limit=limit,
        target_type=target_type,
    )


def discord_list_members(
    guild_id: str = "",
    search: str = "",
    limit: int = 50,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: lists Discord guild members with Ethorax RBAC roles
    return discord_bot_service.list_members_sync(
        guild_id=guild_id,
        search=search,
        limit=limit,
    )


def discord_manage_access_group(
    action: str = "list_groups",
    user_id: str = "",
    role: str = "",
    channel_id: str = "",
    allow_dm: Optional[bool] = None,
    mention_only_in_guilds: Optional[bool] = None,
    command_prefix: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: inspects or modifies Discord Bot Admin/Member groups and channel/DM settings
    return discord_bot_service.manage_access_group(
        action=action,
        user_id=user_id,
        role=role,
        channel_id=channel_id,
        allow_dm=allow_dm,
        mention_only_in_guilds=mention_only_in_guilds,
        command_prefix=command_prefix,
    )


def open_discord_bot_wizard(**kwargs: Any) -> Dict[str, Any]:
    # Tool: launches the basic Setup Wizard GUI for configuring the Discord Bot
    logger.debug("[discord_bot] Tool 'open_discord_bot_wizard' invoked.")
    return discord_bot_service.open_wizard_ui()


def execute(tool_name: str = "open_discord_bot_wizard", **kwargs: Any) -> Dict[str, Any]:
    # Compatibility dispatcher routing generic execute() calls to the appropriate Discord Bot tool
    logger.debug(f"[discord_bot] Compatibility execute() routing tool_name='{tool_name}' args={kwargs}")
    dispatch_map: Dict[str, Callable[..., Dict[str, Any]]] = {
        "discord_bot_status": discord_bot_status,
        "discord_bot_control": discord_bot_control,
        "discord_send_message": discord_send_message,
        "discord_list_guilds_and_channels": discord_list_guilds_and_channels,
        "discord_read_messages": discord_read_messages,
        "discord_list_members": discord_list_members,
        "discord_manage_access_group": discord_manage_access_group,
        "open_discord_bot_wizard": open_discord_bot_wizard,
    }
    handler = dispatch_map.get(str(tool_name).strip(), open_discord_bot_wizard)
    return handler(**kwargs)
