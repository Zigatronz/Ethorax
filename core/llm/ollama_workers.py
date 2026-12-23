from __future__ import annotations
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Set
from PySide6.QtCore import QObject, QThread, Signal
from core.llm.attachments import read_code_attachment_text, to_ethorax_relative_path
from core.llm.mermaid_fixer import fix_mermaid_blocks
from core.llm.context_and_health import (
    DEFAULT_SYSTEM_BASE_PROMPT,
    OllamaHealthCheckWorker,
    OllamaKeepAliveWorker,
    SessionRenameWorker,
    build_contextual_system_prompt,
    build_default_system_prompt,
    detect_gpu_vram_mb,
    estimate_messages_tokens,
    format_system_date_context,
    format_timestamped_user_message,
    get_model_native_context_length,
    resolve_vram_aware_num_ctx,
    sync_system_message_date,
    trim_messages_to_context_budget,
    warm_up_both_models,
)
from core.logger import logger
from core.ui.settings.config_store import (
    get_os_username,
    load_settings,
)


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

    def _repair_json_backslashes(raw_block: str) -> str:
        return re.sub(r'(?<!\\)\\(?!(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))', r"\\\\", raw_block)

    candidate_texts: List[str] = []
    for tc_xml in re.findall(r"<tool_call>([\s\S]*?)</tool_call>", cleaned, flags=re.IGNORECASE):
        if tc_xml.strip():
            candidate_texts.append(tc_xml.strip())
    fence_match = re.search(r"```(?:json)?\s*(.*?)\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match is not None and fence_match.group(1).strip():
        candidate_texts.append(fence_match.group(1).strip())
    candidate_texts.append(cleaned)

    parsed_payloads: List[Any] = []
    decoder: json.JSONDecoder = json.JSONDecoder()

    for text_block in candidate_texts:
        if not text_block:
            continue
        variants: List[str] = [text_block]
        repaired_block: str = _repair_json_backslashes(text_block)
        if repaired_block != text_block:
            variants.append(repaired_block)

        matched_block: bool = False
        for variant in variants:
            try:
                parsed_payloads.append(json.loads(variant))
                matched_block = True
                break
            except Exception:
                found_any: bool = False
                idx: int = 0
                length: int = len(variant)
                while idx < length:
                    ch: str = variant[idx]
                    if ch in ("[", "{"):
                        try:
                            obj, end_idx = decoder.raw_decode(variant, idx)
                            parsed_payloads.append(obj)
                            idx = end_idx
                            found_any = True
                            continue
                        except Exception:
                            idx += 1
                            continue
                    idx += 1
                if found_any:
                    matched_block = True
                    break
        if matched_block:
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
        enable_ask_user: bool = False,
        enable_save_memory: Optional[bool] = None,
        think_mode: bool = False,
        num_ctx_override: Optional[int] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        from core.tool_registry import (
            ensure_ask_user_schema,
            ensure_save_memory_schema,
            is_hidden_tool_enabled,
        )

        settings_snapshot: Dict[str, Any] = load_settings()
        allow_save_mem: bool = (
            bool(enable_save_memory)
            if enable_save_memory is not None
            else is_hidden_tool_enabled("save_memory", settings_snapshot)
        )
        allow_ask_user: bool = bool(enable_ask_user) and is_hidden_tool_enabled(
            "ask_user_clarification",
            settings_snapshot,
        )

        self.messages: List[Dict[str, Any]] = messages
        raw_tools_list: List[Dict[str, Any]] = list(tools) if tools else []
        prepared_tools: List[Dict[str, Any]] = (
            ensure_save_memory_schema(raw_tools_list)
            if (not strict_tools_only and allow_save_mem)
            else raw_tools_list
        )
        if allow_ask_user and not strict_tools_only:
            prepared_tools = ensure_ask_user_schema(prepared_tools)
        self.tools: List[Dict[str, Any]] = prepared_tools
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self.keep_alive: str = keep_alive
        self.web_search_grounded: bool = bool(web_search_grounded)
        self.think_mode: bool = bool(think_mode)
        self.num_ctx_override: Optional[int] = num_ctx_override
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
            except Exception as exc:
                logger.debug(f"Ignored HTTP response close error during abort: {exc}")

    def _consume_stream_or_json(
        self,
        response: Any,
        stream_mode: bool,
        emit_thinking_throttled: bool = True,
    ) -> Dict[str, Any]:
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
                if (
                    emit_thinking_throttled
                    and not self._is_aborted
                    and len("".join(assembled_thinking)) % 120 < len(delta_thinking)
                ):
                    self.thinking_extracted.emit("".join(assembled_thinking))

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

    def _send_chat_request(
        self,
        endpoint: str,
        payload: Dict[str, Any],
        timeout: float = 240.0,
        emit_thinking_throttled: bool = True,
    ) -> Dict[str, Any]:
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
            with urllib.request.urlopen(req, timeout=timeout) as response:
                self._active_http_response = response
                try:
                    return self._consume_stream_or_json(
                        response,
                        stream_mode=stream_mode,
                        emit_thinking_throttled=emit_thinking_throttled,
                    )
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
                with urllib.request.urlopen(retry_req, timeout=timeout) as retry_resp:
                    self._active_http_response = retry_resp
                    try:
                        return self._consume_stream_or_json(
                            retry_resp,
                            stream_mode=stream_mode,
                            emit_thinking_throttled=emit_thinking_throttled,
                        )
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

        # Normalize messages for Ollama /api/chat: consolidate ALL system context into index 0
        # so the conversation strictly ends on a user/tool turn (never a trailing system message).
        clean_messages: List[Dict[str, Any]] = []
        primary_system_content: str = ""
        extra_system_blocks: List[str] = []
        last_user_prompt: str = ""
        settings: Dict[str, Any] = load_settings()
        active_username: str = str(settings.get("username", "")).strip() or get_os_username()

        for msg in self.messages:
            role: str = str(msg.get("role", "user")).strip().lower()
            if role in ("memory_injection", "memory_saved", "clarification_form"):
                continue
            content_str: str = str(msg.get("content", ""))
            if role == "system":
                if not primary_system_content:
                    primary_system_content = content_str
                elif content_str.strip():
                    extra_system_blocks.append(content_str.strip())
                continue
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
            raw_codes = msg.get("code_paths")
            if isinstance(raw_codes, list) and raw_codes and role == "user":
                code_blocks: List[str] = []
                for c_item in raw_codes:
                    c_rel: str = to_ethorax_relative_path(c_item)
                    if not c_rel or c_rel in content_str:
                        continue
                    c_info: Dict[str, Any] = read_code_attachment_text(c_rel, max_chars=18000)
                    if c_info.get("status") == "success":
                        fname: str = str(c_info.get("filename", c_rel))
                        lang: str = str(c_info.get("language", "text"))
                        c_body: str = str(c_info.get("content", ""))
                        code_blocks.append(f"[Attached File: {fname} ({c_rel})]\n```{lang}\n{c_body}\n```")
                if code_blocks:
                    content_str = f"{content_str}\n\n" + "\n\n".join(code_blocks)
                    content_str = content_str.strip()
            entry: Dict[str, Any] = {
                "role": role,
                "content": content_str,
            }
            if role == "assistant" and msg.get("tool_calls"):
                entry["tool_calls"] = msg["tool_calls"]
            clean_messages.append(entry)

        if not primary_system_content.strip():
            primary_system_content = build_default_system_prompt()
        elif "Active user's name:" not in primary_system_content:
            primary_system_content = (
                f"{primary_system_content.rstrip()}\n"
                f"Assistant identity: Ethorax. Active user's name: {active_username} "
                f"(never claim the user's name is Ethorax)."
            )

        compiled_system: str = build_contextual_system_prompt(
            primary_system_content,
            tools=self.tools,
            web_search_grounded=self.web_search_grounded,
        )
        if extra_system_blocks:
            compiled_system = f"{compiled_system}\n\n" + "\n\n".join(extra_system_blocks)

        clean_messages.insert(0, {"role": "system", "content": compiled_system})

        is_initial_user_turn: bool = bool(
            len(clean_messages) >= 2 and str(clean_messages[-1].get("role", "")).strip().lower() == "user"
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

        resolved_num_ctx: int = (
            int(self.num_ctx_override)
            if self.num_ctx_override and int(self.num_ctx_override) >= 1024
            else resolve_vram_aware_num_ctx(
                host=self.host,
                port=self.port,
                model_name=self.model_name,
            )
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
            "think": self.think_mode,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.2,
                "num_ctx": resolved_num_ctx,
                "num_predict": 4096,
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
                done_reason_1: str = str(resp_json.get("done_reason", "") or "unknown")
                retry_think: bool = bool(self.think_mode or self.tools)
                logger.warning(
                    f"Model '{self.model_name}' returned empty response in stream mode "
                    f"(done_reason={done_reason_1!r}, eval_count={eval_cnt}, msg_keys={sorted(message_obj.keys())}, "
                    f"thinking_len={len(native_thinking)}); retrying with stream=False, think={retry_think}..."
                )
                retry_payload: Dict[str, Any] = dict(payload)
                retry_payload["stream"] = False
                retry_payload["think"] = retry_think
                retry_opts: Dict[str, Any] = dict(retry_payload.get("options") or {})
                retry_opts["num_predict"] = max(2048, int(retry_opts.get("num_predict", 2048) or 2048))
                retry_payload["options"] = retry_opts
                resp_json = self._send_chat_request(endpoint, retry_payload)
                if self._is_aborted:
                    logger.debug("Chat request was aborted during empty-response retry.")
                    return
                message_obj = resp_json.get("message", {})
                raw_tool_calls = list(message_obj.get("tool_calls", []) or [])
                content = str(message_obj.get("content", "")).strip()
                if not native_thinking:
                    native_thinking = str(message_obj.get("thinking", "")).strip()
                if not raw_tool_calls and not content:
                    done_reason_2: str = str(resp_json.get("done_reason", "") or "unknown")
                    eval_cnt_2: int = int(resp_json.get("eval_count", 0) or 0)
                    logger.warning(
                        f"Model '{self.model_name}' returned empty response even after retry "
                        f"(done_reason={done_reason_2!r}, eval_count={eval_cnt_2}, thinking_len={len(native_thinking)}). "
                        "Tip: if using Ollama with qwen3 models, set OLLAMA_GO_TEMPLATE=false and restart Ollama."
                    )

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
                content = fix_mermaid_blocks(content)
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
def send_ollama_chat_request(
    host: str,
    port: int,
    payload: Dict[str, Any],
    timeout: float = 180.0,
    on_token: Optional[Any] = None,
    on_thinking: Optional[Any] = None,
    is_aborted: Optional[Any] = None,
    set_active_response: Optional[Any] = None,
) -> Dict[str, Any]:
    # Shared Ollama /api/chat transport helper so thinking_engine.py does not duplicate HTTP/Ollama protocol logic
    endpoint: str = f"http://{host}:{port}/api/chat"
    stream_mode: bool = bool(payload.get("stream", False))

    def _aborted() -> bool:
        return bool(is_aborted()) if callable(is_aborted) else False

    def _consume(resp: Any) -> Dict[str, Any]:
        if not stream_mode:
            return dict(json.loads(resp.read().decode("utf-8")))
        chunks: List[str] = []
        think_chunks: List[str] = []
        last_meta: Dict[str, Any] = {}
        while not _aborted():
            raw_line: bytes = resp.readline()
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
            delta_c: str = str(msg_part.get("content", ""))
            if delta_c:
                chunks.append(delta_c)
                if not _aborted() and callable(on_token):
                    on_token(delta_c)
            delta_t: str = str(msg_part.get("thinking", ""))
            if delta_t:
                think_chunks.append(delta_t)
                if not _aborted() and callable(on_thinking) and len("".join(think_chunks)) % 120 < len(delta_t):
                    on_thinking("".join(think_chunks))
            if bool(chunk_obj.get("done", False)):
                break
        merged_msg: Dict[str, Any] = dict(last_meta.get("message") or {})
        merged_msg["content"] = "".join(chunks)
        if think_chunks:
            merged_msg["thinking"] = "".join(think_chunks)
        last_meta["message"] = merged_msg
        return last_meta

    def _post(req_payload: Dict[str, Any]) -> Dict[str, Any]:
        raw_bytes: bytes = json.dumps(req_payload).encode("utf-8")
        req: urllib.request.Request = urllib.request.Request(
            endpoint,
            data=raw_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if callable(set_active_response):
                set_active_response(resp)
            try:
                return _consume(resp)
            finally:
                if callable(set_active_response):
                    set_active_response(None)

    try:
        return _post(payload)
    except urllib.error.HTTPError as http_err:
        if http_err.code == 400 and "think" in payload:
            fallback_payload: Dict[str, Any] = dict(payload)
            fallback_payload.pop("think", None)
            return _post(fallback_payload)
        raise

