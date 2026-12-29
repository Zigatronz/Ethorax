from __future__ import annotations
import json
import re
import subprocess
import threading
import urllib.request
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal
from core.llm.submodels import generate_session_title_via_slm
from core.logger import logger
from core.llm.model_lifecycle import (
    ModelKey,
    ModelLifecycleState,
    ModelLifecycleTransition,
    model_request_registry,
)
from core.ui.settings.config_store import (
    get_configured_main_model,
    get_configured_slm_model,
    get_configured_tool_filter_model,
    get_os_username,
    load_settings,
)


# Global pool of background threads to prevent premature C++ QThread destruction while running
_ACTIVE_KEEP_ALIVE_THREADS: Set[QThread] = set()
_ACTIVE_MODEL_WARMUP_BATCHES: Set[QObject] = set()

# One in-flight initialization worker per canonical Ollama model identity.
_WARMUP_JOBS_LOCK = threading.RLock()
_ACTIVE_MODEL_WARMUP_JOBS: Dict[ModelKey, "_ModelWarmupJob"] = {}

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


def _shrink_text_middle(text: str, max_chars: int, label: str = "content") -> str:
    # Compresses verbose text cleanly while preserving start and end context
    clean: str = str(text or "").strip()
    if len(clean) <= max_chars:
        return clean
    head_len: int = max(80, int(max_chars * 0.65))
    tail_len: int = max(40, max_chars - head_len - 40)
    omitted: int = max(0, len(clean) - head_len - tail_len)
    return f"{clean[:head_len].rstrip()}\n...[Compressed {omitted} {label} chars]...\n{clean[-tail_len:].lstrip()}"


def trim_messages_to_context_budget(
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]],
    max_ctx: int,
) -> Tuple[List[Dict[str, Any]], int]:
    # Automatically compresses older/verbose messages first, then summarizes earlier turns, and trims only as last resort
    budget: int = max(1024, int(max_ctx * 0.90))
    working: List[Dict[str, Any]] = [dict(m) for m in (messages or [])]
    est: int = estimate_messages_tokens(working, tools)
    if est <= budget or len(working) <= 2:
        return working, est

    compressed_any: bool = False
    # Pass 1: Compress oversized older tool outputs and verbose assistant replies while preserving the latest 2 turns
    protected_tail_start: int = max(1, len(working) - 2)
    for idx in range(len(working)):
        if idx >= protected_tail_start:
            continue
        role: str = str(working[idx].get("role", "")).strip().lower()
        if role == "system":
            continue
        raw_content: str = str(working[idx].get("content", ""))
        if role == "tool" and len(raw_content) > 480:
            working[idx]["content"] = _shrink_text_middle(raw_content, 420, label="tool output")
            compressed_any = True
        elif role == "assistant" and len(raw_content) > 900:
            working[idx]["content"] = _shrink_text_middle(raw_content, 600, label="assistant")
            compressed_any = True

    est = estimate_messages_tokens(working, tools)
    if est <= budget:
        if compressed_any:
            logger.info(
                f"[Token Optimizer] Compressed older tool/assistant messages to fit budget (est={est} / max_ctx={max_ctx})."
            )
        return working, est

    # Pass 2: Condense older middle turns into a structured digest block inside index 0 or right after system
    start_idx: int = 1 if (working and str(working[0].get("role", "")).lower() == "system") else 0
    keep_tail_count: int = min(4, max(2, len(working) - start_idx))
    split_end: int = len(working) - keep_tail_count
    if split_end > start_idx:
        digest_lines: List[str] = []
        for msg in working[start_idx:split_end]:
            m_role: str = str(msg.get("role", "user")).strip().lower()
            m_text: str = re.sub(r"\s+", " ", str(msg.get("content", "")).strip())
            if not m_text:
                continue
            if m_role == "user":
                digest_lines.append(f"- User: {m_text[:180]}")
            elif m_role == "assistant":
                digest_lines.append(f"- Assistant: {m_text[:200]}")
            elif m_role == "tool":
                t_name: str = str(msg.get("name", "tool")).strip()
                digest_lines.append(f"- Tool({t_name}): {m_text[:120]}")

        summarized_count: int = split_end - start_idx
        remaining_head: List[Dict[str, Any]] = working[:start_idx]
        remaining_tail: List[Dict[str, Any]] = working[split_end:]

        if digest_lines:
            max_digest_lines: int = min(len(digest_lines), 18)
            compact_digest: str = (
                "<compressed_conversation_summary>\n"
                + "\n".join(digest_lines[-max_digest_lines:])
                + "\n</compressed_conversation_summary>"
            )
            if remaining_head and str(remaining_head[0].get("role", "")).lower() == "system":
                existing_sys: str = str(remaining_head[0].get("content", ""))
                if "<compressed_conversation_summary>" in existing_sys:
                    existing_sys = re.sub(
                        r"<compressed_conversation_summary>[\s\S]*?</compressed_conversation_summary>",
                        "",
                        existing_sys,
                    ).strip()
                remaining_head[0]["content"] = f"{existing_sys}\n\n{compact_digest}".strip()
            else:
                remaining_head.insert(0, {"role": "system", "content": compact_digest})

        working = remaining_head + remaining_tail
        est = estimate_messages_tokens(working, tools)
        logger.info(
            f"[Token Optimizer] Compressed {summarized_count} earlier message(s) into compact digest "
            f"(est={est} / max_ctx={max_ctx})."
        )
        if est <= budget:
            return working, est

    # Pass 3: Shrink tail non-final messages or trim oldest non-system entries as a last resort
    for idx in range(len(working) - 1):
        role = str(working[idx].get("role", "")).strip().lower()
        if role == "system":
            continue
        raw_content = str(working[idx].get("content", ""))
        if len(raw_content) > 500:
            working[idx]["content"] = _shrink_text_middle(raw_content, 450, label="context")
            compressed_any = True

    est = estimate_messages_tokens(working, tools)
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
            f"[VRAM Guard] Trimmed {trimmed_count} message(s) after compression to fit context budget "
            f"(est={est} / max_ctx={max_ctx})."
        )
    return working, est


# Lean base system instruction template (tool-specific hints are appended only when matching tools are active)
DEFAULT_SYSTEM_BASE_PROMPT: str = (
    "You are Ethorax, a desktop AI command launcher. "
    "Never confuse your own assistant name (Ethorax) with the user's name. "
    "Provide concise, direct answers formatted in clean standard Markdown "
    "(headings, bullet lists, tables, bold text, inline code, and fenced code blocks where helpful), "
    "use mermaid code blocks whenever diagrams or charts are needed, "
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
    if active_names & {"create_task", "create_folder_watch_task", "list_tasks", "get_task", "update_task", "modify_task", "toggle_task", "delete_task"}:
        hints.append(
            "Task Tools Directive: For ANY folder-watching task (watching for new files, matching extensions, clickable notifications, Prompt Overlay yes/no/custom confirmation, launching an app via app_launch, or moving files), "
            "ALWAYS call 'create_folder_watch_task' with flat parameters (name, watch_path, extensions, new_only, notify_title, notify_message, prompt_question, launch_app, launch_args, move_to, action_tool, action_args, on_custom_tool, on_custom_args, on_blank). "
            "ALWAYS write Windows paths with forward slashes (e.g., \"D:/Users/Name/Folder\") in JSON tool arguments so JSON escaping never fails. "
            "Use placeholders \"{file_name}\", \"{file_path}\", \"{file_stem}\", \"{file_ext}\", \"{watch_dir}\", and \"{custom_var}\" in messages, questions, and action args. "
            "Use 'create_task' for time-based schedules (once, interval, calendar) or advanced multi-step flows. "
            "To modify an existing task, call 'list_tasks' (and 'get_task' if needed) then call 'modify_task' using its FLAT parameters "
            "(notify_title, notify_message, notify_click_required, prompt_question, prompt_options, move_to, launch_app, launch_args, action_tool, action_args, on_no_tool, on_custom_tool, on_blank, watch_path, extensions, new_only) "
            "— do NOT hand-write sequential process.steps arrays for notify->click->prompt->yes/no flows because the flat parameters build the exact nested logic tree and automatically preserve the task's existing action if omitted."
        )
    if "app_launch" in active_names:
        hints.append(
            "For 'app_launch', you can launch installed/registered apps, executables, or commands WITH arguments — e.g. app='explorer.exe', args='D:\\' (or inline app='explorer.exe D:\\', or app='explorer.exe', args='/select,D:\\file.txt'). Omit 'app' only when asking the user to pick an app via Prompt Overlay."
        )
    if "delete_path" in active_names:
        hints.append(
            "'delete_path' safely moves files or folders to the OS Trash / Recycle Bin (non-destructive)."
        )
    if "calculator" in active_names:
        hints.append(
            "Calculator Tool Rule: For any non-trivial arithmetic, algebra, geometry, percentages, unit formulas, or multi-step numerical math, "
            "do NOT guess numbers mentally. Break the math into ordered algebraic 'steps' (with optional 'vars') and call 'calculator'. "
            "Follow strict dimensional analysis and BODMAS/PEMDAS: "
            "(1) Convert rates/units to the SAME time or measurement unit in separate intermediate steps before dividing or adding "
            "(e.g., for monthly salary and weekly hours, compute monthly_hours = weekly_hours * 4 for a 4-week month or weekly_hours * (52 / 12) for an average month, "
            "then hourly_rate = monthly_salary / monthly_hours — NEVER multiply weekly hours by 7 days). "
            "(2) Always wrap multi-term denominators or grouped expressions in parentheses, e.g., a / (b * c) instead of a / b * c. "
            "(3) State any unit/period assumption (such as 4 weeks/month vs. 52/12 weeks/month) clearly in your final answer. "
            "Later steps can reference earlier step names as variables. Supported functions include pow, sqrt, cbrt, exp, exp2, log, log10, log2, "
            "hypot, sin, cos, tan, asin, acos, atan, atan2, degrees, radians, abs, round, floor, ceil, trunc, copysign, gcd, lcm, factorial, comb, perm, min, max, sum, "
            "and constants pi, e, tau."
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
    if any("weather" in t_name.lower() for t_name in active_names):
        hints.append(
            "For weather tools, omit 'location' for local weather instead of using placeholder text like 'here' or 'my location'."
        )
    if active_names - {"save_memory", "ask_user_clarification"}:
        hints.append(
            "ReAct Loop & Requirement Completeness Directive: Before writing a final answer, break the user's prompt down into every distinct sub-requirement "
            "(for example: [1] inspect an attached image/PDF for usernames, handles, names, or facts, THEN [2] run 'web_search' on the discovered account/entity, "
            "THEN [3] call 'fetch_webpage' on a verified URL if deeper details are needed). Do NOT stop after a single tool call if another requested action "
            "(such as an online search after inspecting an image) has not been executed yet. Verify that ALL parts of the user's request are satisfied before answering. "
            "If a tool returns an error or insufficient data, immediately recover by calling 'web_search' or trying an alternative query/tool."
        )
    if "ask_user_clarification" in active_names:
        hints.append(
            "Clarification Form Rule: If the user's instruction is genuinely ambiguous or missing critical details "
            "(such as a target folder/file path, which action/option they want, a URL, or a schedule date/time), "
            "call 'ask_user_clarification' to present an interactive form in the Chat UI instead of guessing. "
            "Use 'choice' with clear options (e.g. ['Yes', 'No'] or named actions) instead of booleans, "
            "and pick the matching field type ('path', 'url', 'date', 'time', 'choice', 'multi_select', 'text'). "
            "Do NOT call 'ask_user_clarification' when the instruction is already clear, for greetings, or for general Q&A."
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
        unload: bool = False,
    ) -> None:
        super().__init__(parent)
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self.keep_alive: str = keep_alive
        self.unload: bool = unload

    def run(self) -> None:
        """Load or unload one model under registry transition ownership."""
        endpoint: str = f"http://{self.host}:{self.port}/api/generate"
        transition: Optional[ModelLifecycleTransition] = None

        operation: str = "unload" if self.unload else "load/keep-alive"
        keep_alive_value: str = "0" if self.unload else self.keep_alive

        # Claim lifecycle ownership before making any Ollama request.
        try:
            if self.unload:
                logger.info(
                    f"[ModelLifecycle] Waiting to unload '{self.model_name}' "
                    f"at {self.host}:{self.port}."
                )
                transition = model_request_registry.begin_unload_transition(
                    self.host,
                    self.port,
                    self.model_name,
                    timeout=120.0,
                )
            else:
                logger.info(
                    f"[ModelLifecycle] Requesting load ownership for "
                    f"'{self.model_name}' at {self.host}:{self.port}."
                )
                transition = model_request_registry.begin_load_transition(
                    self.host,
                    self.port,
                    self.model_name,
                    timeout=120.0,
                )

        except Exception as exc:
            logger.error(
                f"[ModelLifecycle] Could not claim {operation} transition "
                f"for '{self.model_name}': {exc}",
                exc_info=True,
            )
            self.keep_alive_finished.emit(
                False,
                self.model_name,
                str(exc),
            )
            return

        if transition is None:
            if not self.unload:
                try:
                    current_state = model_request_registry.get_state(
                        self.host,
                        self.port,
                        self.model_name,
                    )
                except Exception as exc:
                    logger.error(
                        f"[ModelLifecycle] Could not inspect state for "
                        f"'{self.model_name}': {exc}",
                        exc_info=True,
                    )
                    self.keep_alive_finished.emit(
                        False, self.model_name, str(exc)
                    )
                    return

                if current_state == ModelLifecycleState.READY:
                    message = "Model is already ready."
                    logger.info(
                        f"[ModelLifecycle] Skipping duplicate load for "
                        f"'{self.model_name}': already ready."
                    )
                    self.keep_alive_finished.emit(
                        True, self.model_name, message
                    )
                    return

                message = (
                    "Model initialization is already in progress; "
                    "this worker did not acquire ownership."
                )
            else:
                message = (
                    "Unload could not acquire transition ownership, "
                    "or active requests did not finish within 120 seconds."
                )

            logger.warning(
                f"[ModelLifecycle] {message} Model='{self.model_name}'."
            )
            self.keep_alive_finished.emit(
                False, self.model_name, message
            )
            return

        logger.info(
            f"[ModelLifecycle] Starting {operation} for '{self.model_name}' "
            f"with keep_alive={keep_alive_value} at {endpoint}."
        )

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "prompt": "",
            "keep_alive": keep_alive_value,
        }

        try:
            raw_data: bytes = json.dumps(payload).encode("utf-8")
            req: urllib.request.Request = urllib.request.Request(
                endpoint,
                data=raw_data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            with urllib.request.urlopen(req, timeout=60.0) as resp:
                resp.read()

        except Exception as exc:
            logger.error(
                f"[ModelLifecycle] {operation} failed for "
                f"'{self.model_name}': {exc}",
                exc_info=True,
            )

            try:
                if self.unload:
                    model_request_registry.complete_unload_transition(
                        transition,
                        success=False,
                        error=str(exc),
                    )
                else:
                    model_request_registry.complete_load_transition(
                        transition,
                        success=False,
                        error=str(exc),
                    )
            except Exception:
                logger.exception(
                    f"[ModelLifecycle] Failed to record {operation} "
                    f"failure for '{self.model_name}'."
                )

            self.keep_alive_finished.emit(
                False, self.model_name, str(exc)
            )
            return

        # Commit the registry state only after the HTTP request succeeds.
        try:
            if self.unload:
                model_request_registry.complete_unload_transition(
                    transition,
                    success=True,
                )
                message = "Model unloaded from Ollama."
            else:
                model_request_registry.complete_load_transition(
                    transition,
                    success=True,
                )
                message = (
                    f"Model kept alive with keep_alive={keep_alive_value}."
                )

        except Exception as exc:
            logger.error(
                f"[ModelLifecycle] Could not commit successful {operation} "
                f"for '{self.model_name}': {exc}",
                exc_info=True,
            )
            self.keep_alive_finished.emit(
                False, self.model_name, str(exc)
            )
            return

        logger.info(
            f"[ModelLifecycle] {operation} completed for "
            f"'{self.model_name}': {message}"
        )
        self.keep_alive_finished.emit(
            True, self.model_name, message
        )


class _ModelWarmupJob:
    """Shared ownership of one in-flight model initialization."""

    def __init__(
        self,
        key: ModelKey,
        worker: OllamaKeepAliveWorker,
        keep_alive: str,
    ) -> None:
        self.key: ModelKey = key
        self.worker: OllamaKeepAliveWorker = worker
        self.keep_alive: str = keep_alive
        self.subscribers: Set["_ModelWarmupBatch"] = set()


class _ModelWarmupBatch(QObject):
    """Collects independent model results for one caller's warmup batch."""

    progress: Signal = Signal(int, int, str)
    completed: Signal = Signal(bool, str)
    result_received: Signal = Signal(bool, str, str)

    def __init__(
        self,
        total: int,
        on_progress: Optional[Callable[[int, int, str], None]] = None,
        on_complete: Optional[Callable[[bool, str], None]] = None,
    ) -> None:
        super().__init__()

        self._total: int = total
        self._completed_count: int = 0
        self._failures: List[str] = []
        self._on_progress: Optional[
            Callable[[int, int, str], None]
        ] = on_progress
        self._on_complete: Optional[
            Callable[[bool, str], None]
        ] = on_complete

        # Serializes cancellation against callback delivery and result handling.
        self._subscription_lock = threading.RLock()
        self._cancelled: bool = False
        self._finished: bool = False

        self.progress.connect(self._forward_progress)
        self.completed.connect(self._forward_completion)

        # The batch QObject receives results on its owning Qt thread.
        self.result_received.connect(self._record_result)

    def cancel(self) -> None:
        """Detach this subscriber without stopping shared workers."""

        with self._subscription_lock:
            if self._cancelled or self._finished:
                return

            self._cancelled = True
            self._on_progress = None
            self._on_complete = None

            # Lock ordering is batch lock -> global jobs lock.
            # Completion distribution never acquires the batch lock while
            # holding the global jobs lock.
            with _WARMUP_JOBS_LOCK:
                detached_jobs = 0

                for job in tuple(_ACTIVE_MODEL_WARMUP_JOBS.values()):
                    if self in job.subscribers:
                        job.subscribers.discard(self)
                        detached_jobs += 1

                _ACTIVE_MODEL_WARMUP_BATCHES.discard(self)

            logger.info(
                "[ModelLifecycle] Warmup subscription cancelled: "
                f"detached_jobs={detached_jobs}, "
                f"completed={self._completed_count}/{self._total}."
            )

        # Do not interrupt workers. They may have other subscribers.
        # Deferred deletion lets Qt finish processing already-posted events.
        try:
            self.deleteLater()
        except RuntimeError:
            logger.debug(
                "[ModelLifecycle] Warmup batch QObject was already deleted."
            )

    def _forward_progress(
        self,
        completed: int,
        total: int,
        model_name: str,
    ) -> None:
        with self._subscription_lock:
            if self._cancelled or self._finished:
                return

            callback = self._on_progress
            if callback is not None:
                callback(completed, total, model_name)

    def _forward_completion(
        self,
        success: bool,
        message: str,
    ) -> None:
        with self._subscription_lock:
            if self._cancelled:
                return

            callback = self._on_complete
            if callback is not None:
                callback(success, message)

    def _record_result(
        self,
        success: bool,
        model_name: str,
        message: str,
    ) -> None:
        with self._subscription_lock:
            if self._cancelled or self._finished:
                logger.debug(
                    "[ModelLifecycle] Ignoring result for inactive "
                    "warmup subscription: model='%s'.",
                    model_name,
                )
                return

            self._completed_count += 1

            if success:
                logger.info(
                    f"[ModelLifecycle] Initialization completed for "
                    f"'{model_name}'."
                )
            else:
                detail: str = (
                    message.strip() or "No error details returned."
                )
                self._failures.append(f"{model_name}: {detail}")

                logger.warning(
                    f"[ModelLifecycle] Initialization failed for "
                    f"'{model_name}': {detail}"
                )

            self.progress.emit(
                self._completed_count,
                self._total,
                model_name,
            )

            # A progress callback is allowed to cancel this subscription.
            if self._cancelled:
                return

            if self._completed_count < self._total:
                return

            self._finished = True

            all_successful: bool = not self._failures
            summary: str = "; ".join(self._failures)

            if all_successful:
                logger.info(
                    f"[ModelLifecycle] All {self._total} configured "
                    "models initialized successfully."
                )
            else:
                logger.warning(
                    f"[ModelLifecycle] Initialization finished with "
                    f"{len(self._failures)} failure(s): {summary}"
                )

            self.completed.emit(all_successful, summary)

            # Clear callback references after completion.
            self._on_progress = None
            self._on_complete = None

            with _WARMUP_JOBS_LOCK:
                _ACTIVE_MODEL_WARMUP_BATCHES.discard(self)
            self.deleteLater()


def _complete_model_warmup_job(
    job: _ModelWarmupJob,
    success: bool,
    model_name: str,
    message: str,
) -> None:
    """Publish one worker result to every batch subscribed to its job."""

    with _WARMUP_JOBS_LOCK:
        current = _ACTIVE_MODEL_WARMUP_JOBS.get(job.key)

        # Ignore duplicate or stale completion notifications.
        if current is not job:
            logger.warning(
                "[ModelLifecycle] Ignoring stale warmup completion "
                f"for model='{model_name}', key={job.key}."
            )
            return

        _ACTIVE_MODEL_WARMUP_JOBS.pop(job.key, None)

        subscribers = tuple(job.subscribers)
        job.subscribers.clear()

    logger.info(
        "[ModelLifecycle] Distributing shared warmup result: "
        f"model='{model_name}', subscribers={len(subscribers)}, "
        f"success={success}."
    )

    for batch in subscribers:
        batch.result_received.emit(
            success,
            model_name,
            message,
        )


def warm_up_both_models(
    keep_alive: str = "10m",
    on_progress: Optional[Callable[[int, int, str], None]] = None,
    on_complete: Optional[Callable[[bool, str], None]] = None,
) -> Optional[_ModelWarmupBatch]:
    """Warm the Main LLM and effective router SLM with shared workers."""

    settings: Dict[str, Any] = load_settings()
    host: str = str(
        settings.get("ollama_host", "127.0.0.1")
    ).strip() or "127.0.0.1"
    port: int = int(settings.get("ollama_port", 11434))

    main_model: str = get_configured_main_model(settings).strip()
    router_model: str = (
        get_configured_tool_filter_model(settings)
        or get_configured_slm_model(settings)
    ).strip()

    # Resolve and deduplicate by the same identity used by the lifecycle
    # registry. This also handles normalized host/model identity consistently.
    models_to_warm: List[Tuple[ModelKey, str]] = []
    seen_keys: Set[ModelKey] = set()

    for model_name in (main_model, router_model):
        if not model_name:
            continue

        try:
            key = model_request_registry.make_key(
                host,
                port,
                model_name,
            )
        except Exception as exc:
            message = (
                f"Invalid Ollama model identity for '{model_name}': {exc}"
            )
            logger.error(f"[ModelLifecycle] {message}")

            if on_complete is not None:
                on_complete(False, message)
            return

        if key not in seen_keys:
            seen_keys.add(key)
            models_to_warm.append((key, model_name))

    if not models_to_warm:
        message = "No Main LLM or router SLM model is configured."
        logger.error(f"[ModelLifecycle] {message}")

        if on_complete is not None:
            on_complete(False, message)
        return

    logger.info(
        "[ModelLifecycle] Starting or joining initialization for "
        f"{len(models_to_warm)} unique model identity(ies): "
        f"{[model_name for _, model_name in models_to_warm]}"
    )

    batch = _ModelWarmupBatch(
        total=len(models_to_warm),
        on_progress=on_progress,
        on_complete=on_complete,
    )
    with _WARMUP_JOBS_LOCK:
        _ACTIVE_MODEL_WARMUP_BATCHES.add(batch)

    workers_to_start: List[OllamaKeepAliveWorker] = []
    started_workers: Set[OllamaKeepAliveWorker] = set()

    try:
        for key, model_name in models_to_warm:
            with _WARMUP_JOBS_LOCK:
                job = _ACTIVE_MODEL_WARMUP_JOBS.get(key)

                if job is not None:
                    job.subscribers.add(batch)

                    if job.keep_alive != keep_alive:
                        logger.warning(
                            "[ModelLifecycle] Warmup request joined an "
                            "existing job with a different keep_alive value. "
                            f"Model='{model_name}', "
                            f"active='{job.keep_alive}', "
                            f"requested='{keep_alive}'. "
                            "The existing job's value takes precedence."
                        )
                    else:
                        logger.info(
                            "[ModelLifecycle] Joining existing warmup job "
                            f"for '{model_name}'."
                        )

                    continue

                worker = OllamaKeepAliveWorker(
                    host=host,
                    port=port,
                    model_name=model_name,
                    keep_alive=keep_alive,
                    parent=None,
                )

                job = _ModelWarmupJob(
                    key=key,
                    worker=worker,
                    keep_alive=keep_alive,
                )
                job.subscribers.add(batch)

                # Publish the job before starting the thread. A concurrent
                # batch can now subscribe instead of creating another worker.
                _ACTIVE_MODEL_WARMUP_JOBS[key] = job
                _ACTIVE_KEEP_ALIVE_THREADS.add(worker)
                workers_to_start.append(worker)

                def _cleanup(
                    w: QThread = worker,
                ) -> None:
                    with _WARMUP_JOBS_LOCK:
                        _ACTIVE_KEEP_ALIVE_THREADS.discard(w)
                    w.deleteLater()

                worker.finished.connect(_cleanup)

                worker.keep_alive_finished.connect(
                    lambda success, completed_model, message,
                    shared_job=job: _complete_model_warmup_job(
                        shared_job,
                        success,
                        completed_model,
                        message,
                    )
                )

        logger.info(
            "[ModelLifecycle] Warmup batch registered: "
            f"models={len(models_to_warm)}, "
            f"new_workers={len(workers_to_start)}, "
            f"joined_jobs={len(models_to_warm) - len(workers_to_start)}."
        )

        # Start only newly created workers. Existing jobs already have an
        # active worker and will notify every subscribed batch on completion.
        for worker in workers_to_start:
            try:
                worker.start()
            except Exception:
                # QThread.start() may raise after the underlying thread has
                # already begun. Preserve that worker if it is running.
                if worker.isRunning():
                    started_workers.add(worker)
                raise
            else:
                started_workers.add(worker)

    except Exception as exc:
        logger.exception(
            "[ModelLifecycle] Failed to register or start warmup batch."
        )

        # Successfully started workers must remain registered. Workers that
        # never started cannot produce a completion signal, so invalidate
        # only their own jobs and release their references.
        failed_jobs = []

        with _WARMUP_JOBS_LOCK:
            for job in tuple(_ACTIVE_MODEL_WARMUP_JOBS.values()):
                job.subscribers.discard(batch)

            for worker in workers_to_start:
                if worker in started_workers or worker.isRunning():
                    continue

                for key, job in tuple(_ACTIVE_MODEL_WARMUP_JOBS.items()):
                    if job.worker is not worker:
                        continue

                    # Identity check prevents deleting a replacement job.
                    if _ACTIVE_MODEL_WARMUP_JOBS.get(key) is job:
                        _ACTIVE_MODEL_WARMUP_JOBS.pop(key, None)

                    other_subscribers = tuple(
                        subscriber
                        for subscriber in job.subscribers
                        if subscriber is not batch
                    )
                    job.subscribers.clear()

                    _ACTIVE_KEEP_ALIVE_THREADS.discard(worker)
                    failed_jobs.append(
                        (worker, other_subscribers, job.key[2])
                    )
                    break

        # Notify other batches that joined a worker which never started.
        # The failed batch receives its existing direct failure callback.
        failure_message = (
            "Warmup worker could not be started: "
            f"{exc}"
        )

        for worker, subscribers, failed_model in failed_jobs:
            logger.error(
                "[ModelLifecycle] Removed unstarted warmup worker and "
                f"invalidated its job: model='{failed_model}'."
            )

            for subscriber in subscribers:
                subscriber.result_received.emit(
                    False,
                    failed_model,
                    failure_message,
                )

            worker.deleteLater()

        with _WARMUP_JOBS_LOCK:
            _ACTIVE_MODEL_WARMUP_BATCHES.discard(batch)
        batch.deleteLater()

        if on_complete is not None:
            on_complete(
                False,
                f"Could not start model initialization: {exc}",
            )

        return None

    return batch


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
