from __future__ import annotations
import json
import re
import threading
import time
from typing import Any, Dict, List, Optional, Set

from core.chat import (
    _extract_text_tool_calls,
    _normalize_single_tool_call,
    _normalize_tool_arguments,
    format_system_date_context,
)
from core.logger import logger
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
from extensions.discord_bot.internal.config import MAX_TOOL_CHAIN_STEPS
from extensions.discord_bot.internal.utils import _ollama_post_json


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

            ok, raw_result = mesh_manager._run_on_main_thread(_invoke_ui_tool, timeout=30.0)
            result_obj: Dict[str, Any] = (
                dict(raw_result) if ok and isinstance(raw_result, dict) else {"status": "error", "message": str(raw_result)}
            )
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


class DiscordLLMMixin():
    # Headless thread-safe Ollama /api/chat + Main-LLM-first VLM/PDF tool + RBAC pipeline mixin

    def _run_llm_turn_sync(
        self,
        context_key: str,
        user_prompt: str,
        role: str,
        max_history_turns: int,
        image_rel_paths: Optional[List[str]] = None,
        pdf_rel_paths: Optional[List[str]] = None,
    ) -> str:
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

        active_model: str = get_configured_main_model(settings)
        endpoint: str = f"http://{host}:{port}/api/chat"

        history: List[Dict[str, Any]] = list(self._history_map.get(context_key, []))  # type: ignore[attr-defined]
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

        max_entries: int = max(2, max_history_turns * 2)
        if len(history) > max_entries:
            history = history[-max_entries:]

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
            from core.memory import collect_injection_for_prompt, memory_engine

            inj_result: Dict[str, Any] = collect_injection_for_prompt(
                clean_prompt,
                already_injected={},
                max_items=5,
            )
            mem_ctx: str = str(inj_result.get("formatted_block", "") or "").strip()
            if mem_ctx:
                injected_ids: List[str] = [
                    str(m.get("_mem_id") or m.get("id") or "").strip()
                    for m in (inj_result.get("injected") or [])
                    if isinstance(m, dict) and str(m.get("_mem_id") or m.get("id") or "").strip()
                ]
                if injected_ids:
                    memory_engine._record_access(injected_ids)
            else:
                mem_ctx = memory_engine.build_memory_context_for_prompt(clean_prompt)
            if mem_ctx:
                system_prompt = f"{system_prompt}\n\n{mem_ctx}"
                logger.debug(
                    f"[discord_bot] Injected memory context ({len(mem_ctx)} chars) for prompt."
                )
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
        self._history_map[context_key] = history  # type: ignore[attr-defined]
        total_turn_ms: float = (time.time() - turn_start_ts) * 1000.0
        logger.info(
            f"[discord_bot] LLM turn finished for context={context_key} model='{active_model}' "
            f"in {total_turn_ms:.1f}ms (reply_chars={len(final_reply)})"
        )
        return final_reply
