from __future__ import annotations
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal
from core.llm.attachments import to_ethorax_relative_path
from core.llm.submodels import generate_session_title_via_slm
from core.logger import logger
from core.ui.settings.config_store import (
    get_configured_main_model,
    get_configured_tool_filter_model,
    get_os_username,
    load_settings,
)


# Global pool of background threads to prevent premature C++ QThread destruction while running
_ACTIVE_KEEP_ALIVE_THREADS: Set[QThread] = set()

# Cached hardware VRAM (MB) and per-model native context lengths
_DETECTED_VRAM_MB_CACHE: Optional[int] = None
_MODEL_CONTEXT_CACHE: Dict[str, int] = {}


def detect_gpu_vram_mb() -> int:
    # Probes total NVIDIA GPU VRAM in MiB via nvidia-smi (cached for process lifetime; 0 on CPU-only hosts)
    global _DETECTED_VRAM_MB_CACHE
    if _DETECTED_VRAM_MB_CACHE is not None:
        return _DETECTED_VRAM_MB_CACHE
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            vals: List[int] = []
            for line in proc.stdout.strip().splitlines():
                cleaned: str = line.strip()
                if cleaned.isdigit():
                    vals.append(int(cleaned))
            if vals:
                _DETECTED_VRAM_MB_CACHE = max(vals)
                logger.info(f"[VRAM Guard] Detected GPU VRAM: {_DETECTED_VRAM_MB_CACHE} MiB")
                return _DETECTED_VRAM_MB_CACHE
    except Exception as exc:
        logger.debug(f"[VRAM Guard] nvidia-smi unavailable or CPU-only host: {exc}")
    _DETECTED_VRAM_MB_CACHE = 0
    return 0


def get_model_native_context_length(host: str, port: int, model_name: str) -> int:
    # Queries Ollama /api/show once per model to read its native architecture context_length
    clean_model: str = str(model_name or "").strip()
    if not clean_model:
        return 8192
    cache_key: str = f"{host}:{port}:{clean_model}"
    if cache_key in _MODEL_CONTEXT_CACHE:
        return _MODEL_CONTEXT_CACHE[cache_key]

    endpoint: str = f"http://{host}:{port}/api/show"
    try:
        raw_data: bytes = json.dumps({"name": clean_model}).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=raw_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            info: Dict[str, Any] = dict(json.loads(resp.read().decode("utf-8")))
        model_info: Dict[str, Any] = dict(info.get("model_info") or {})
        for k, v in model_info.items():
            if str(k).endswith(".context_length") and isinstance(v, (int, float)) and int(v) >= 1024:
                native_ctx: int = int(v)
                _MODEL_CONTEXT_CACHE[cache_key] = native_ctx
                return native_ctx
    except Exception as exc:
        logger.debug(f"[VRAM Guard] Could not query native context_length for '{clean_model}': {exc}")

    _MODEL_CONTEXT_CACHE[cache_key] = 8192
    return 8192


def resolve_vram_aware_num_ctx(
    host: str = "",
    port: int = 0,
    model_name: str = "",
) -> int:
    # Computes a safe Ollama num_ctx bounded by detected GPU VRAM and the model's native context limit
    settings: Dict[str, Any] = load_settings()
    eff_host: str = str(host or settings.get("ollama_host", "127.0.0.1")).strip() or "127.0.0.1"
    eff_port: int = int(port or settings.get("ollama_port", 11434) or 11434)
    eff_model: str = str(model_name or get_configured_main_model(settings)).strip()

    vram_mb: int = detect_gpu_vram_mb()
    if vram_mb <= 0:
        hw_cap: int = 4096
    elif vram_mb <= 6144:
        hw_cap = 4096
    elif vram_mb <= 9216:
        hw_cap = 8192
    elif vram_mb <= 13312:
        hw_cap = 16384
    else:
        hw_cap = 32768

    native_cap: int = get_model_native_context_length(eff_host, eff_port, eff_model) if eff_model else hw_cap
    return max(2048, min(hw_cap, native_cap))


def estimate_messages_tokens(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
) -> int:
    # Fast character-based token estimator (~4 chars per token) for pre-send context budgeting
    total_chars: int = 0
    for msg in (messages or []):
        total_chars += len(str(msg.get("content", ""))) + 24
        if msg.get("tool_calls"):
            try:
                total_chars += len(json.dumps(msg["tool_calls"], ensure_ascii=False))
            except Exception:
                total_chars += 128
    if tools:
        try:
            total_chars += len(json.dumps(tools, ensure_ascii=False))
        except Exception:
            total_chars += len(tools) * 200
    return max(1, total_chars // 4)


def trim_messages_to_context_budget(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]],
    max_ctx: int,
) -> Tuple[List[Dict[str, Any]], int]:
    # Drops oldest non-system turns when estimated prompt tokens exceed 90% of hardware-safe num_ctx
    budget: int = max(1024, int(max_ctx * 0.90))
    working: List[Dict[str, Any]] = list(messages or [])
    est: int = estimate_messages_tokens(working, tools)
    if est <= budget or len(working) <= 2:
        return working, est

    trimmed_count: int = 0
    while est > budget and len(working) > 2:
        drop_idx: int = 1 if str(working[0].get("role", "")).lower() == "system" else 0
        if drop_idx >= len(working) - 1:
            break
        working.pop(drop_idx)
        trimmed_count += 1
        est = estimate_messages_tokens(working, tools)

    if trimmed_count > 0:
        logger.info(
            f"[VRAM Guard] Trimmed {trimmed_count} oldest message(s) to fit context budget "
            f"(est={est} / max_ctx={max_ctx})."
        )
    return working, est

# Cached hardware VRAM (MB) and per-model native context lengths
_DETECTED_VRAM_MB_CACHE: Optional[int] = None
_MODEL_CONTEXT_CACHE: Dict[str, int] = {}


def detect_gpu_vram_mb() -> int:
    # Probes total NVIDIA GPU VRAM in MiB via nvidia-smi (cached for process lifetime; 0 on CPU-only hosts)
    global _DETECTED_VRAM_MB_CACHE
    if _DETECTED_VRAM_MB_CACHE is not None:
        return _DETECTED_VRAM_MB_CACHE
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            vals: List[int] = []
            for line in proc.stdout.strip().splitlines():
                cleaned: str = line.strip()
                if cleaned.isdigit():
                    vals.append(int(cleaned))
            if vals:
                _DETECTED_VRAM_MB_CACHE = max(vals)
                logger.info(f"[VRAM Guard] Detected GPU VRAM: {_DETECTED_VRAM_MB_CACHE} MiB")
                return _DETECTED_VRAM_MB_CACHE
    except Exception as exc:
        logger.debug(f"[VRAM Guard] nvidia-smi unavailable or CPU-only host: {exc}")
    _DETECTED_VRAM_MB_CACHE = 0
    return 0


def get_model_native_context_length(host: str, port: int, model_name: str) -> int:
    # Queries Ollama /api/show once per model to read its native architecture context_length
    clean_model: str = str(model_name or "").strip()
    if not clean_model:
        return 8192
    cache_key: str = f"{host}:{port}:{clean_model}"
    if cache_key in _MODEL_CONTEXT_CACHE:
        return _MODEL_CONTEXT_CACHE[cache_key]

    endpoint: str = f"http://{host}:{port}/api/show"
    try:
        raw_data: bytes = json.dumps({"name": clean_model}).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=raw_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=4.0) as resp:
            info: Dict[str, Any] = dict(json.loads(resp.read().decode("utf-8")))
        model_info: Dict[str, Any] = dict(info.get("model_info") or {})
        for k, v in model_info.items():
            if str(k).endswith(".context_length") and isinstance(v, (int, float)) and int(v) >= 1024:
                native_ctx: int = int(v)
                _MODEL_CONTEXT_CACHE[cache_key] = native_ctx
                return native_ctx
    except Exception as exc:
        logger.debug(f"[VRAM Guard] Could not query native context_length for '{clean_model}': {exc}")

    _MODEL_CONTEXT_CACHE[cache_key] = 8192
    return 8192


def resolve_vram_aware_num_ctx(
    host: str = "",
    port: int = 0,
    model_name: str = "",
) -> int:
    # Computes a safe Ollama num_ctx bounded by detected GPU VRAM and the model's native context limit
    settings: Dict[str, Any] = load_settings()
    eff_host: str = str(host or settings.get("ollama_host", "127.0.0.1")).strip() or "127.0.0.1"
    eff_port: int = int(port or settings.get("ollama_port", 11434) or 11434)
    eff_model: str = str(model_name or get_configured_main_model(settings)).strip()

    vram_mb: int = detect_gpu_vram_mb()
    if vram_mb <= 0:
        hw_cap: int = 4096
    elif vram_mb <= 6144:
        hw_cap = 4096
    elif vram_mb <= 9216:
        hw_cap = 8192
    elif vram_mb <= 13312:
        hw_cap = 16384
    else:
        hw_cap = 32768

    native_cap: int = get_model_native_context_length(eff_host, eff_port, eff_model) if eff_model else hw_cap
    return max(2048, min(hw_cap, native_cap))


def estimate_messages_tokens(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
) -> int:
    # Fast character-based token estimator (~4 chars per token) for pre-send context budgeting
    total_chars: int = 0
    for msg in (messages or []):
        total_chars += len(str(msg.get("content", ""))) + 24
        if msg.get("tool_calls"):
            try:
                total_chars += len(json.dumps(msg["tool_calls"], ensure_ascii=False))
            except Exception:
                total_chars += 128
    if tools:
        try:
            total_chars += len(json.dumps(tools, ensure_ascii=False))
        except Exception:
            total_chars += len(tools) * 200
    return max(1, total_chars // 4)


def trim_messages_to_context_budget(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]],
    max_ctx: int,
) -> Tuple[List[Dict[str, Any]], int]:
    # Drops oldest non-system turns when estimated prompt tokens exceed 90% of hardware-safe num_ctx
    budget: int = max(1024, int(max_ctx * 0.90))
    working: List[Dict[str, Any]] = list(messages or [])
    est: int = estimate_messages_tokens(working, tools)
    if est <= budget or len(working) <= 2:
        return working, est

    trimmed_count: int = 0
    while est > budget and len(working) > 2:
        drop_idx: int = 1 if str(working[0].get("role", "")).lower() == "system" else 0
        if drop_idx >= len(working) - 1:
            break
        working.pop(drop_idx)
        trimmed_count += 1
        est = estimate_messages_tokens(working, tools)

    if trimmed_count > 0:
        logger.info(
            f"[VRAM Guard] Trimmed {trimmed_count} oldest message(s) to fit context budget "
            f"(est={est} / max_ctx={max_ctx})."
        )
    return working, est

# Lean base system instruction template (tool-specific hints are appended only when matching tools are active)
DEFAULT_SYSTEM_BASE_PROMPT: str = (
    "You are Ethorax, a desktop AI command launcher. "
    "Never confuse your own assistant name (Ethorax) with the user's name. "
    "Provide concise, direct answers formatted in clean standard Markdown "
    "(headings, bullet lists, tables, bold text, inline code, and fenced code blocks where helpful), "
    "and use provided tools only when appropriate."
)


def build_contextual_system_prompt(
    base_content: str,
    tools: Optional[List[Dict[str, Any]]] = None,
    now: Optional[datetime] = None,
    web_search_grounded: bool = False,
) -> str:
    # Appends instructions only for tools actually present in the current turn's tool schemas
    active_names: Set[str] = {
        str(t.get("function", {}).get("name", "")).strip()
        for t in (tools or [])
        if isinstance(t, dict) and str(t.get("function", {}).get("name", "")).strip()
    }
    hints: List[str] = []

    if "analyze_image" in active_names:
        hints.append(
            "When image paths are attached or referenced, call 'analyze_image' FIRST. It automatically extracts BOTH "
            "visual/illustration descriptions AND visible on-screen text/OCR (usernames, handles, captions, labels) so you can reason over both."
        )
    if "read_pdf" in active_names:
        hints.append(
            "When PDF paths are attached or referenced, call 'read_pdf' to extract their content."
        )
    if "search_web_images" in active_names:
        hints.append(
            "Use 'search_web_images' when asked to find or display web images or wallpapers."
        )
    if active_names & {"create_task", "list_tasks", "update_task", "toggle_task", "delete_task"}:
        hints.append(
            "Use task tools for scheduled reminders, recurring routines, or monitors."
        )
    if "web_search" in active_names:
        hints.append(
            "Use 'web_search' FIRST to find accurate information and real URLs online. NEVER guess or fabricate website URLs."
        )
    elif "fetch_webpage" in active_names:
        hints.append(
            "Live web search ('web_search') is currently unavailable because SearXNG is offline or not enabled in Settings -> AI & Ollama. "
            "Do NOT guess or fabricate URLs for 'fetch_webpage'. Only call 'fetch_webpage' if the user explicitly provided an exact http/https URL; "
            "otherwise, answer directly using what you know and tell the user that SearXNG web search is currently offline or disabled."
        )
    if "web_search" in active_names and "fetch_webpage" in active_names:
        hints.append(
            "Call 'fetch_webpage' ONLY on verified URLs returned by 'web_search' or explicitly given by the user when deeper page details are needed."
        )
    if web_search_grounded and "web_search" in active_names:
        hints.append(
            "AI Web Search Grounding Mode is ENABLED: For any factual, current, technical, product, or real-world question, "
            "distill the user's prompt into clean, focused search keywords and call 'web_search' BEFORE answering "
            "(skip web search only for pure greetings, trivial arithmetic, or local desktop/file commands). "
            "When search snippets lack full details, call 'fetch_webpage' on 1 to 2 verified URLs returned by 'web_search'. "
            "Ground your final Markdown answer strictly in the retrieved findings, include clickable [Source Title](URL) citations, "
            "and never fabricate URLs."
        )
    if web_search_grounded and "web_search" in active_names:
        hints.append(
            "AI Web Search Grounding Mode is ENABLED: For any factual, current, technical, product, or real-world question, "
            "distill the user's prompt into clean, focused search keywords and call 'web_search' BEFORE answering "
            "(skip web search only for pure greetings, trivial arithmetic, or local desktop/file commands). "
            "When search snippets lack full details, call 'fetch_webpage' on 1 to 2 verified URLs returned by 'web_search'. "
            "Ground your final Markdown answer strictly in the retrieved findings, include clickable [Source Title](URL) citations, "
            "and never fabricate URLs."
        )
    if any("weather" in t_name.lower() for t_name in active_names):
        hints.append(
            "For weather tools, omit 'location' for local weather instead of using placeholder text like 'here' or 'my location'."
        )
    if active_names - {"save_memory"}:
        hints.append(
            "ReAct Loop & Requirement Completeness Directive: Before writing a final answer, break the user's prompt down into every distinct sub-requirement "
            "(for example: [1] inspect an attached image/PDF for usernames, handles, names, or facts, THEN [2] run 'web_search' on the discovered account/entity, "
            "THEN [3] call 'fetch_webpage' on a verified URL if deeper details are needed). Do NOT stop after a single tool call if another requested action "
            "(such as an online search after inspecting an image) has not been executed yet. Verify that ALL parts of the user's request are satisfied before answering. "
            "If a tool returns an error or insufficient data, immediately recover by calling 'web_search' or trying an alternative query/tool."
        )
    if "save_memory" in active_names:
        hints.append(
            "MANDATORY Memory Tool Rule: Before writing a final reply, check if the user stated ANY new personal detail, "
            "correction, specialization, preference, project/creator fact, or said 'remember' / 'make sure you remember' / "
            "'keep in mind' (including referring to earlier turns). If so, you MUST call the 'save_memory' tool FIRST with "
            "third-person 'summary' (under 90 chars starting with 'User'), complete third-person 'content', and 'tags' "
            "(do NOT skip calling 'save_memory' just because older memories exist — it auto-merges updates). "
            "After 'save_memory' completes, reply warmly in natural second-person conversation without echoing raw third-person text."
        )

    combined: str = str(base_content or "").strip()
    if hints:
        combined = f"{combined}\n" + "\n".join(hints)
    return sync_system_message_date(combined, now=now)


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
    # Builds the default desktop system prompt with explicit user identity separation and stable day context
    settings: Dict[str, Any] = load_settings()
    username: str = str(settings.get("username", "")).strip() or get_os_username()
    identity_line: str = (
        f"Assistant identity: Ethorax. Active user's name: {username} "
        f"(always refer to the user as {username} unless a newer name is stored in <user_memory>; "
        f"never claim the user's name is Ethorax)."
    )
    combined: str = f"{DEFAULT_SYSTEM_BASE_PROMPT}\n{identity_line}"
    return sync_system_message_date(combined, now=now)


def format_timestamped_user_message(prompt_text: str, now: Optional[datetime] = None) -> str:
    # Returns clean user prompt text without injecting timestamp prefixes into user messages
    return str(prompt_text or "").strip()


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
    # Pre-warms Main LLM (and optional dedicated Tool Filter model only if explicitly configured) in VRAM
    settings: Dict[str, Any] = load_settings()
    host: str = str(settings.get("ollama_host", "127.0.0.1"))
    port: int = int(settings.get("ollama_port", 11434))
    filter_model: str = get_configured_tool_filter_model(settings)
    main_model: str = get_configured_main_model(settings)

    models_to_warm: Set[str] = {main_model}
    if filter_model and filter_model != main_model:
        models_to_warm.add(filter_model)

    for model_name in models_to_warm:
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


class SessionRenameWorker(QThread):
    # Emits (session_id, generated_title) upon SLM title summarization
    title_generated: Signal = Signal(str, str)

    def __init__(
        self,
        session_id: str,
        messages: List[Dict[str, Any]],
        full_conversation: bool = False,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.session_id: str = str(session_id or "").strip()
        self.messages: List[Dict[str, Any]] = list(messages or [])
        self.full_conversation: bool = bool(full_conversation)

    def run(self) -> None:
        if not self.session_id or not self.messages:
            return
        title: str = generate_session_title_via_slm(
            self.messages,
            full_conversation=self.full_conversation,
        )
        if title:
            self.title_generated.emit(self.session_id, title)


class OllamaChatWorker(QThread):
    # Emits incremental text delta chunks as Ollama streams tokens
    token_streamed: Signal = Signal(str)
    # Emits full assistant response string upon normal text completion
    response_ready: Signal = Signal(str)
    # Emits (tool_name, tool_arguments_dict) when model requests tool execution
    tool_call_requested: Signal = Signal(str, dict)
    # Emits extracted reasoning or <think> trace text for the expandable AI Steps bubble
    thinking_extracted: Signal = Signal(str)
    # Emits (recalled_count, preview_text) when targeted long-term memories are injected for the turn
    memory_injected: Signal = Signal(int, str)
    # Emits saved/merged memory payload when <ethorax_mem_commit> tail tag is processed
    memory_committed: Signal = Signal(dict)
    # Emits (prompt_tokens, eval_tokens, max_ctx) from Ollama token accounting
    token_usage_updated: Signal = Signal(int, int, int)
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
        strict_tools_only: bool = False,
        web_search_grounded: bool = False,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        from core.tool_registry import ensure_save_memory_schema

        self.messages: List[Dict[str, Any]] = messages
        raw_tools_list: List[Dict[str, Any]] = list(tools) if tools else []
        self.tools: List[Dict[str, Any]] = (
            raw_tools_list if strict_tools_only else ensure_save_memory_schema(raw_tools_list)
        )
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self.keep_alive: str = keep_alive
        self.web_search_grounded: bool = bool(web_search_grounded)
        self._is_aborted: bool = False
        self._active_http_response: Any = None
        self.extra_tool_calls: List[Dict[str, Any]] = []
        self.committed_memory_result: Optional[Dict[str, Any]] = None

    def abort(self) -> None:
        # Aborts the current network request and closes any active Ollama HTTP stream immediately
        self._is_aborted = True
        resp_ref: Any = self._active_http_response
        self._active_http_response = None
        if resp_ref is not None:
            try:
                resp_ref.close()
            except Exception:
                pass

    def _consume_stream_or_json(self, response: Any, stream_mode: bool) -> Dict[str, Any]:
        if not stream_mode:
            resp_bytes: bytes = response.read()
            return dict(json.loads(resp_bytes.decode("utf-8")))

        assembled_chunks: List[str] = []
        assembled_thinking: List[str] = []
        collected_tool_calls: List[Dict[str, Any]] = []
        last_meta: Dict[str, Any] = {}

        while True:
            if self._is_aborted:
                break
            raw_line: bytes = response.readline()
            if not raw_line:
                break
            line_str: str = raw_line.decode("utf-8", errors="replace").strip()
            if not line_str:
                continue
            try:
                chunk_obj: Dict[str, Any] = dict(json.loads(line_str))
            except Exception:
                continue

            last_meta = chunk_obj
            msg_part: Dict[str, Any] = dict(chunk_obj.get("message") or {})
            delta_content: str = str(msg_part.get("content", ""))
            if delta_content:
                assembled_chunks.append(delta_content)
                if not self._is_aborted:
                    self.token_streamed.emit(delta_content)

            delta_thinking: str = str(msg_part.get("thinking", ""))
            if delta_thinking:
                assembled_thinking.append(delta_thinking)

            part_tcs: Any = msg_part.get("tool_calls")
            if isinstance(part_tcs, list) and part_tcs:
                for tc_item in part_tcs:
                    if isinstance(tc_item, dict):
                        collected_tool_calls.append(tc_item)

            if bool(chunk_obj.get("done", False)):
                break

        merged_msg: Dict[str, Any] = dict(last_meta.get("message") or {})
        merged_msg["content"] = "".join(assembled_chunks)
        if assembled_thinking:
            merged_msg["thinking"] = "".join(assembled_thinking)
        if collected_tool_calls:
            merged_msg["tool_calls"] = collected_tool_calls
        last_meta["message"] = merged_msg
        return last_meta

    def _send_chat_request(self, endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Sends HTTP POST to Ollama /api/chat with streaming support and fallback if 'think' is unsupported
        stream_mode: bool = bool(payload.get("stream", False))
        raw_data: bytes = json.dumps(payload).encode("utf-8")
        req: urllib.request.Request = urllib.request.Request(
            endpoint,
            data=raw_data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120.0) as response:
                self._active_http_response = response
                try:
                    return self._consume_stream_or_json(response, stream_mode=stream_mode)
                finally:
                    self._active_http_response = None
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
                    self._active_http_response = retry_resp
                    try:
                        return self._consume_stream_or_json(retry_resp, stream_mode=stream_mode)
                    finally:
                        self._active_http_response = None
            raise

    def run(self) -> None:
        # Executes non-blocking API chat call to Ollama with keep_alive="10m" and think=False for low latency
        endpoint: str = f"http://{self.host}:{self.port}/api/chat"
        tool_names = [t.get("function", {}).get("name") for t in self.tools]

        logger.debug(
            f"Dispatching chat request to {self.model_name} at {endpoint} "
            f"with {len(self.messages)} context messages and {len(self.tools)} tool schemas: {tool_names}"
        )

        # Normalize messages for Ollama /api/chat: pass relative image & PDF paths as text context for Main LLM
        clean_messages: List[Dict[str, Any]] = []
        has_system: bool = False
        last_user_prompt: str = ""
        is_initial_user_turn: bool = bool(
            self.messages and str(self.messages[-1].get("role", "")).strip().lower() == "user"
        )
        settings: Dict[str, Any] = load_settings()
        active_username: str = str(settings.get("username", "")).strip() or get_os_username()

        for msg in self.messages:
            role: str = str(msg.get("role", "user"))
            content_str: str = str(msg.get("content", ""))
            if role == "system":
                has_system = True
                if "Active user's name:" not in content_str:
                    content_str = (
                        f"{content_str.rstrip()}\n"
                        f"Assistant identity: Ethorax. Active user's name: {active_username} "
                        f"(never claim the user's name is Ethorax)."
                    )
                content_str = build_contextual_system_prompt(
                    content_str,
                    tools=self.tools,
                    web_search_grounded=self.web_search_grounded,
                )
            if role == "user":
                last_user_prompt = content_str
            raw_paths = msg.get("image_paths")
            if isinstance(raw_paths, list) and raw_paths and role == "user":
                rel_list: List[str] = [
                    to_ethorax_relative_path(p_item)
                    for p_item in raw_paths
                    if str(p_item or "").strip()
                ]
                if rel_list:
                    paths_note: str = ", ".join(rel_list)
                    if paths_note not in content_str:
                        content_str = (
                            f"{content_str}\n\n"
                            f"[Attached image(s): {paths_note} — use the 'analyze_image' tool if you need to inspect them]"
                        ).strip()
            raw_pdfs = msg.get("pdf_paths")
            if isinstance(raw_pdfs, list) and raw_pdfs and role == "user":
                pdf_rel_list: List[str] = [
                    to_ethorax_relative_path(p_item)
                    for p_item in raw_pdfs
                    if str(p_item or "").strip()
                ]
                if pdf_rel_list:
                    pdfs_note: str = ", ".join(pdf_rel_list)
                    if pdfs_note not in content_str:
                        content_str = (
                            f"{content_str}\n\n"
                            f"[Attached PDF(s): {pdfs_note} — use the 'read_pdf' tool to extract and read them]"
                        ).strip()
            entry: Dict[str, Any] = {
                "role": role,
                "content": content_str,
            }
            if role == "assistant" and msg.get("tool_calls"):
                entry["tool_calls"] = msg["tool_calls"]
            clean_messages.append(entry)

        if not has_system:
            clean_messages.insert(
                0,
                {
                    "role": "system",
                    "content": build_contextual_system_prompt(
                        build_default_system_prompt(),
                        tools=self.tools,
                        web_search_grounded=self.web_search_grounded,
                    ),
                },
            )

        # Two-tier Memory Engine read flow (skipped if session already injected <injected_memories>)
        has_session_injected_mem: bool = any(
            "<injected_memories>" in str(m.get("content", "")) for m in clean_messages
        )
        if is_initial_user_turn and last_user_prompt.strip() and not has_session_injected_mem:
            try:
                from core.memory import memory_engine

                mem_block: str = memory_engine.build_memory_context_for_prompt(last_user_prompt)
                if mem_block:
                    clean_messages[0]["content"] = f"{clean_messages[0]['content']}\n\n{mem_block}"
                    mem_lines_count: int = max(1, mem_block.count("\n- ("))
                    self.memory_injected.emit(mem_lines_count, mem_block)
            except Exception as exc:
                logger.debug(f"Memory recall step skipped: {exc}")

        # Keep MANDATORY Memory Tool Rule at the very end of the system prompt for highest attention
        sys_txt: str = str(clean_messages[0].get("content", ""))
        rule_marker: str = "MANDATORY Memory Tool Rule:"
        if rule_marker in sys_txt and not sys_txt.rstrip().endswith("echoing raw third-person text."):
            rule_start: int = sys_txt.index(rule_marker)
            rule_end: int = sys_txt.find("\n", rule_start)
            if rule_end != -1:
                extracted_rule: str = sys_txt[rule_start:rule_end].strip()
                remainder: str = (sys_txt[:rule_start] + sys_txt[rule_end + 1 :]).strip()
                clean_messages[0]["content"] = f"{remainder}\n\n{extracted_rule}"

        resolved_num_ctx: int = resolve_vram_aware_num_ctx(
            host=self.host,
            port=self.port,
            model_name=self.model_name,
        )
        clean_messages, est_prompt_tokens = trim_messages_to_context_budget(
            clean_messages,
            self.tools,
            resolved_num_ctx,
        )
        if not self._is_aborted:
            self.token_usage_updated.emit(est_prompt_tokens, 0, resolved_num_ctx)

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": clean_messages,
            "stream": True,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.2,
                "num_ctx": resolved_num_ctx,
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
            prompt_eval_cnt: int = int(resp_json.get("prompt_eval_count", 0) or 0)
            eval_cnt: int = int(resp_json.get("eval_count", 0) or 0)
            reported_prompt: int = prompt_eval_cnt if prompt_eval_cnt > 0 else est_prompt_tokens
            if not self._is_aborted:
                self.token_usage_updated.emit(reported_prompt, eval_cnt, resolved_num_ctx)
            logger.debug(
                f"Ollama chat response received in {elapsed_ms:.1f}ms "
                f"(tokens: prompt={reported_prompt}, eval={eval_cnt}, num_ctx={resolved_num_ctx})"
            )

            message_obj: Dict[str, Any] = resp_json.get("message", {})
            raw_tool_calls: List[Dict[str, Any]] = list(message_obj.get("tool_calls", []) or [])
            content: str = str(message_obj.get("content", "")).strip()
            native_thinking: str = str(message_obj.get("thinking", "")).strip()

            if not raw_tool_calls and not content and not self._is_aborted:
                logger.warning(
                    f"Model '{self.model_name}' returned 0 content chars in stream mode; retrying once with stream=False..."
                )
                retry_payload: Dict[str, Any] = dict(payload)
                retry_payload["stream"] = False
                retry_payload["think"] = False
                retry_opts: Dict[str, Any] = dict(retry_payload.get("options") or {})
                retry_opts["num_predict"] = max(1024, int(retry_opts.get("num_predict", 1024) or 1024))
                retry_payload["options"] = retry_opts
                resp_json = self._send_chat_request(endpoint, retry_payload)
                message_obj = resp_json.get("message", {})
                raw_tool_calls = list(message_obj.get("tool_calls", []) or [])
                content = str(message_obj.get("content", "")).strip()
                if not native_thinking:
                    native_thinking = str(message_obj.get("thinking", "")).strip()

            if native_thinking and not self._is_aborted:
                self.thinking_extracted.emit(native_thinking)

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

            # Extract any <think>...</think> reasoning block for the expandable AI Steps bubble
            if "<think>" in content and "</think>" in content:
                think_matches = re.findall(r"<think>([\s\S]*?)</think>", content, flags=re.IGNORECASE)
                combined_thought: str = "\n".join(m.strip() for m in think_matches if m.strip()).strip()
                if combined_thought:
                    self.thinking_extracted.emit(combined_thought)

            if tool_calls:
                first_call: Dict[str, Any] = tool_calls[0]
                function_data: Dict[str, Any] = first_call.get("function", {})
                func_name: str = str(function_data.get("name", ""))
                func_args: Dict[str, Any] = _normalize_tool_arguments(
                    function_data.get("arguments", function_data.get("parameters", {}))
                )

                if len(tool_calls) > 1:
                    self.extra_tool_calls = tool_calls[1:]

                if not self._is_aborted:
                    logger.info(f"LLM decided to call tool: '{func_name}' with args {func_args}")
                    self.tool_call_requested.emit(func_name, func_args)
            else:
                if "<think>" in content and "</think>" in content:
                    think_end: int = content.rfind("</think>")
                    content = content[think_end + len("</think>"):].strip()
                if not self._is_aborted:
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
