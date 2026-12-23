from __future__ import annotations
import json
import re
import urllib.error
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal

from core.llm.context_and_health import (
    DEFAULT_SYSTEM_BASE_PROMPT,
    build_default_system_prompt,
    estimate_messages_tokens,
    trim_messages_to_context_budget,
)
from core.llm.mermaid_fixer import fix_mermaid_blocks
from core.llm.ollama_workers import send_ollama_chat_request
from core.logger import logger
from core.searxng import searxng_manager
from core.ui.settings.config_store import get_configured_main_model, load_settings

THINKING_EFFORT_LEVELS: Tuple[str, ...] = ("off", "low", "medium", "high", "xhigh")

THINKING_EFFORT_LABELS: Dict[str, str] = {
    "off": "Off (Direct)",
    "low": "Low (Think)",
    "medium": "Medium (Search + Ground)",
    "high": "High (Plan + Deep Research)",
    "xhigh": "XHigh (Checklist + Critic)",
}


def extract_think_blocks(text: str) -> str:
    # Extracts concatenated <think>...</think> reasoning content from raw LLM output
    raw: str = str(text or "")
    matches: List[str] = re.findall(r"<think>([\s\S]*?)</think>", raw, flags=re.IGNORECASE)
    cleaned_parts: List[str] = [m.strip() for m in matches if m and m.strip()]
    logger.debug(f"[ThinkingEngine.extract_think_blocks] Cleaned parts count: {len(cleaned_parts)}, combined length: {len(''.join(cleaned_parts))}")
    return "\n\n".join(cleaned_parts).strip()


def strip_think_tags(text: str) -> str:
    # Removes all <think>...</think> reasoning blocks before persisting intermediate state or parsing JSON
    raw: str = str(text or "")
    cleaned: str = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE)
    if "<think>" in cleaned.lower():
        idx: int = cleaned.lower().rfind("</think>")
        if idx != -1:
            cleaned = cleaned[idx + len("</think>"):]
    return cleaned.strip()


def parse_json_list(raw_text: str, fallback: Optional[List[str]] = None, max_items: int = 6) -> List[str]:
    # Parses a JSON array of non-empty strings from LLM output after stripping <think> tags
    cleaned: str = strip_think_tags(raw_text)
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    candidate: str = fence_match.group(1).strip() if fence_match is not None else cleaned
    arr_match = re.search(r"\[[\s\S]*\]", candidate)
    items: List[str] = []
    seen: Set[str] = set()
    if arr_match is not None:
        try:
            decoded: Any = json.loads(arr_match.group(0))
            if isinstance(decoded, list):
                for elem in decoded:
                    if isinstance(elem, dict):
                        val_str = str(
                            elem.get("query")
                            or elem.get("question")
                            or elem.get("requirement")
                            or elem.get("item")
                            or elem.get("text")
                            or ""
                        ).strip()
                    else:
                        val_str = str(elem or "").strip()
                    low: str = val_str.lower()
                    if val_str and low not in seen:
                        seen.add(low)
                        items.append(val_str)
        except Exception as exc:
            logger.debug(f"[ThinkingEngine] JSON array parse fallback: {exc}")

    if not items:
        for line in cleaned.splitlines():
            trimmed: str = re.sub(r"^\s*(?:[-*]|\d+[.)])\s*", "", line).strip().strip('"').strip("'")
            low = trimmed.lower()
            if trimmed and len(trimmed) >= 4 and not trimmed.startswith(("{", "[", "```")) and low not in seen:
                seen.add(low)
                items.append(trimmed)

    cap: int = max(1, min(16, int(max_items or 6)))
    if items:
        return items[:cap]
    return list(fallback or [])[:cap]


def parse_json_dict(raw_text: str) -> Dict[str, Any]:
    # Parses a JSON object from LLM output after stripping <think> tags
    cleaned: str = strip_think_tags(raw_text)
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    candidate: str = fence_match.group(1).strip() if fence_match is not None else cleaned
    obj_match = re.search(r"\{[\s\S]*\}", candidate)
    if obj_match is not None:
        try:
            decoded: Any = json.loads(obj_match.group(0))
            if isinstance(decoded, dict):
                return dict(decoded)
        except Exception as exc:
            logger.debug(f"[ThinkingEngine] JSON dict parse fallback: {exc}")
    return {}


def compress_search_snippets_bullets(
    query_results: List[Tuple[str, List[Dict[str, Any]]]],
    max_bullets: int = 12,
) -> str:
    # Deterministically compacts top SearXNG snippets into clean bullet points without raw JSON bloat
    bullets: List[str] = []
    seen_urls: Set[str] = set()
    for query_text, results in query_results:
        for item in results[:3]:
            title: str = re.sub(r"\s+", " ", str(item.get("title", "")).strip())[:110]
            url: str = str(item.get("url", "")).strip()
            snippet: str = re.sub(r"\s+", " ", str(item.get("snippet", "")).strip())[:260]
            if not (title or snippet):
                continue
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            src_part: str = f" ({url})" if url else ""
            if snippet:
                bullets.append(f"- [{query_text}] {title}{src_part}: {snippet}")
            else:
                bullets.append(f"- [{query_text}] {title}{src_part}")
            if len(bullets) >= max_bullets:
                return "\n".join(bullets)
    return "\n".join(bullets)


def resolve_thinking_config(
    settings: Optional[Dict[str, Any]] = None,
    effort: Optional[str] = None,
) -> Dict[str, Any]:
    # Resolves clamped Thinking Effort settings from settings.json with 4096 num_ctx low-VRAM guard
    cfg: Dict[str, Any] = settings if settings is not None else load_settings()
    chosen_effort: str = str(
        effort or cfg.get("thinking_effort_default", "low")
    ).strip().lower()
    if chosen_effort not in THINKING_EFFORT_LEVELS:
        chosen_effort = "low"
    num_ctx: int = max(1024, min(32768, int(cfg.get("thinking_num_ctx", 4096) or 4096)))
    searxng_max_q: int = max(1, min(6, int(cfg.get("thinking_searxng_max_queries", 3) or 3)))
    high_max_iters: int = max(1, min(8, int(cfg.get("thinking_high_max_iterations", 4) or 4)))
    xhigh_max_loops: int = max(1, min(8, int(cfg.get("thinking_xhigh_max_search_loops", 4) or 4)))
    xhigh_max_cycles: int = max(6, min(14, int(cfg.get("thinking_xhigh_max_cycles", 10) or 10)))
    return {
        "effort": chosen_effort,
        "num_ctx": num_ctx,
        "searxng_max_queries": searxng_max_q,
        "high_max_iterations": high_max_iters,
        "xhigh_max_search_loops": xhigh_max_loops,
        "xhigh_max_cycles": xhigh_max_cycles,
    }


class ThinkingEffortWorker(QThread):
    # Executes stateful off/low/medium/high/xhigh reasoning cycles capped at num_ctx (default 4096)
    status_updated: Signal = Signal(str)
    step_logged: Signal = Signal(str, str)
    token_streamed: Signal = Signal(str)
    thinking_extracted: Signal = Signal(str)
    token_usage_updated: Signal = Signal(int, int, int)
    response_ready: Signal = Signal(str)
    request_failed: Signal = Signal(str)

    def __init__(
        self,
        prompt: str,
        effort: str = "low",
        conversation_messages: Optional[List[Dict[str, Any]]] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        model_name: Optional[str] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        settings: Dict[str, Any] = load_settings()
        self.prompt: str = str(prompt or "").strip()
        self.cfg: Dict[str, Any] = resolve_thinking_config(settings, effort=effort)
        self.effort: str = str(self.cfg["effort"])
        self.num_ctx: int = int(self.cfg["num_ctx"])
        self.host: str = str(host or settings.get("ollama_host", "127.0.0.1")).strip() or "127.0.0.1"
        self.port: int = int(port or settings.get("ollama_port", 11434) or 11434)
        self.model_name: str = str(model_name or get_configured_main_model(settings)).strip()
        self.conversation_messages: List[Dict[str, Any]] = list(conversation_messages or [])
        self._is_aborted: bool = False
        self._active_http_response: Any = None
        self._cycle_count: int = 0
        self._collected_image_paths: List[str] = []

    def abort(self) -> None:
        # Cancels any ongoing Ollama stream or multi-cycle reasoning loop
        logger.debug("[ThinkingEngine.abort] Called to cancel ongoing generation cycle (cycle=%d)", self._cycle_count)
        self._is_aborted = True
        resp_ref: Any = self._active_http_response
        self._active_http_response = None
        if resp_ref is not None:
            try:
                resp_ref.close()
                logger.debug("[ThinkingEngine.abort] Closed active HTTP response")
            except Exception as exc:
                logger.warning("[ThinkingEngine.abort] Failed to close HTTP response: %s", exc)
                resp_ref = None

    def get_collected_image_paths(self) -> List[str]:
        return list(self._collected_image_paths)

    def _emit_status(self, msg: str) -> None:
        if not self._is_aborted:
            self.status_updated.emit(msg)

    def _log_step(self, title: str, detail: str = "") -> None:
        if not self._is_aborted:
            self.step_logged.emit(title, detail)

    def _call_ollama_cycle(
        self,
        messages: List[Dict[str, Any]],
        think: bool,
        stream_to_ui: bool = False,
        temperature: float = 0.2,
        timeout: float = 180.0,
    ) -> str:
        # Runs a single compact Ollama /api/chat cycle with hard num_ctx cap and clean <think> separation
        if self._is_aborted:
            raise RuntimeError("Generation cancelled by user.")

        self._cycle_count += 1
        cycle_num: int = self._cycle_count
        trimmed_msgs, est_tokens = trim_messages_to_context_budget(
            messages=messages,
            tools=[],
            max_ctx=self.num_ctx,
        )
        if not self._is_aborted:
            self.token_usage_updated.emit(est_tokens, 0, self.num_ctx)

        logger.info(
            f"[ThinkingEngine] Cycle {cycle_num} start (effort={self.effort}, model={self.model_name}, "
            f"think={think}, stream={stream_to_ui}, est_tokens={est_tokens}, num_ctx={self.num_ctx})"
        )

        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": trimmed_msgs,
            "stream": bool(stream_to_ui),
            "think": bool(think),
            "keep_alive": "10m",
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
            },
        }

        def _set_resp(resp_obj: Any) -> None:
            self._active_http_response = resp_obj

        resp_json: Dict[str, Any] = send_ollama_chat_request(
            host=self.host,
            port=self.port,
            payload=payload,
            timeout=timeout,
            on_token=self.token_streamed.emit if stream_to_ui else None,
            is_aborted=lambda: self._is_aborted,
            set_active_response=_set_resp,
        )

        prompt_eval: int = int(resp_json.get("prompt_eval_count", 0) or 0) or est_tokens
        eval_cnt: int = int(resp_json.get("eval_count", 0) or 0)
        if not self._is_aborted:
            self.token_usage_updated.emit(prompt_eval, eval_cnt, self.num_ctx)

        msg_obj: Dict[str, Any] = dict(resp_json.get("message") or {})
        raw_content: str = str(msg_obj.get("content", "")).strip()
        native_think: str = str(msg_obj.get("thinking", "")).strip()
        tag_think: str = extract_think_blocks(raw_content)
        combined_think: str = "\n\n".join(p for p in (native_think, tag_think) if p).strip()
        if combined_think and not self._is_aborted:
            self.thinking_extracted.emit(combined_think)

        clean_output: str = strip_think_tags(raw_content)
        if not clean_output and stream_to_ui and not self._is_aborted:
            logger.warning(f"[ThinkingEngine] Cycle {cycle_num} streamed empty output; retrying with stream=False")
            non_stream_payload: Dict[str, Any] = dict(payload)
            non_stream_payload["stream"] = False
            resp_retry: Dict[str, Any] = send_ollama_chat_request(
                host=self.host,
                port=self.port,
                payload=non_stream_payload,
                timeout=timeout,
                is_aborted=lambda: self._is_aborted,
                set_active_response=_set_resp,
            )
            msg_retry: Dict[str, Any] = dict(resp_retry.get("message") or {})
            clean_output = strip_think_tags(str(msg_retry.get("content", "")).strip())

        logger.info(
            f"[ThinkingEngine] Cycle {cycle_num} end (effort={self.effort}, prompt_tokens={prompt_eval}, "
            f"eval_tokens={eval_cnt}, output_chars={len(clean_output)}, aborted={self._is_aborted})"
        )
        return clean_output

    def _build_recent_context_messages(self, max_recent_turns: int = 4) -> List[Dict[str, str]]:
        # Extracts only compact recent user/assistant turns without tool dumps so num_ctx=4096 stays roomy
        kept: List[Dict[str, str]] = []
        for msg in self.conversation_messages:
            role: str = str(msg.get("role", "")).strip().lower()
            if role not in ("user", "assistant"):
                continue
            content: str = strip_think_tags(str(msg.get("content", "")).strip())
            if not content:
                continue
            if len(content) > 1200:
                content = content[:1180].rstrip() + "..."
            kept.append({"role": role, "content": content})
        if kept and kept[-1].get("role") == "user":
            kept = kept[:-1]
        return kept[-max_recent_turns:]

    def _run_searxng_and_compress(
        self,
        queries: List[str],
        per_query_results: int = 3,
        max_bullets: int = 12,
        fetch_top_page: bool = False,
    ) -> str:
        # Queries SearXNG, takes top snippets (and optional webpage digest), and returns clean compressed bullet points
        if not searxng_manager.is_available():
            return "- SearXNG is currently offline; no live web facts could be fetched."

        collected_results: List[Tuple[str, List[Dict[str, Any]]]] = []
        top_page_notes: List[str] = []
        fetched_pages: int = 0

        for query in queries:
            if self._is_aborted:
                break
            res: Dict[str, Any] = searxng_manager.search(query, max_results=per_query_results)
            if res.get("status") != "success":
                continue
            items: List[Dict[str, Any]] = list(res.get("results", []) or [])[:per_query_results]
            if not items:
                continue
            collected_results.append((query, items))
            if fetch_top_page and fetched_pages < 2:
                first_url: str = str(items[0].get("url", "")).strip()
                if first_url:
                    from core.deep_research import fetch_webpage_markdown

                    fetched_pages += 1
                    page_data: Dict[str, Any] = fetch_webpage_markdown(first_url, max_chars=2400, timeout=12.0)
                    if page_data.get("status") == "success":
                        page_md: str = str(page_data.get("markdown", "")).strip()[:1600]
                        if page_md:
                            top_page_notes.append(f"Source ({first_url}):\n{page_md}")

        raw_bullets: str = compress_search_snippets_bullets(collected_results, max_bullets=max_bullets)
        if not raw_bullets and not top_page_notes:
            return "- Search returned no relevant web results."

        compression_input: str = raw_bullets
        if top_page_notes:
            compression_input = f"{raw_bullets}\n\n" + "\n\n".join(top_page_notes)

        compress_messages: List[Dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You compress web search findings into concise, high-signal factual bullet points. "
                    "Output ONLY clean markdown bullet points preserving key facts, dates, metrics, and URLs. "
                    "Omit filler and HTML artifacts."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Target topic: {self.prompt}\n\n"
                    f"Raw Search Snippets:\n{compression_input}\n\n"
                    "Produce clean factual bullet points:"
                ),
            },
        ]
        compressed: str = self._call_ollama_cycle(
            compress_messages,
            think=False,
            stream_to_ui=False,
            temperature=0.1,
        )
        return compressed or raw_bullets

    def _run_off_or_low(self, think: bool) -> str:
        # Cycles for 'off' (think=False) and 'low' (think=True)
        label: str = "Low Effort (Think)" if think else "Direct Response (Off)"
        self._emit_status(f"Thinking Effort: {label} (num_ctx={self.num_ctx})...")
        self._log_step(f"🧠 Thinking Effort: {self.effort.upper()}", f"1-cycle execution (think={think}, num_ctx={self.num_ctx})")

        logger.info(f"_run_off_or_low entry: mode={self.effort}, think={think}, num_ctx={self.num_ctx}")

        sys_prompt: str = build_default_system_prompt()
        msgs: List[Dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
        msgs.extend(self._build_recent_context_messages(max_recent_turns=4))
        msgs.append({"role": "user", "content": self.prompt})

        result = self._call_ollama_cycle(
            msgs,
            think=think,
            stream_to_ui=True,
            temperature=0.25 if think else 0.2,
        )

        logger.info(f"_run_off_or_low exit: mode={self.effort}, result_length={len(result) if result else 0}")

        return result

    def _run_medium(self) -> str:
        logger.info(f"_run_medium entry: mode={self.effort}")
        try:
            # 2-3 Cycles: Cycle 1 extracts SearXNG queries -> Web Search -> compressed_facts -> Cycle 2 synthesizes answer
            max_q: int = int(self.cfg["searxng_max_queries"])
            logger.debug(f"_run_medium max_q={max_q}")
            self._emit_status(f"Thinking Effort (Medium) · Cycle 1: Extracting up to {max_q} search queries...")
            query_msgs: List[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        f"Extract 1 to {max_q} concise web search queries needed to verify facts for the user's request. "
                        "Return ONLY a JSON array of query strings, e.g. [\"query 1\", \"query 2\"]."
                    ),
                },
                {"role": "user", "content": self.prompt},
            ]
            logger.debug("_run_medium calling Cycle 1 query extraction")
            raw_queries_out: str = self._call_ollama_cycle(
                query_msgs,
                think=False,
                stream_to_ui=False,
                temperature=0.1,
            )
            logger.debug(f"_run_medium raw_queries_out length={len(raw_queries_out)}")
            queries: List[str] = parse_json_list(raw_queries_out, fallback=[self.prompt], max_items=max_q)
            logger.info(f"_run_medium extracted {len(queries)} queries: {queries}")
            self._log_step("🔍 Medium · Cycle 1 (Queries)", "\n".join(f"- {q}" for q in queries))

            compressed_facts: str = ""
            searxng_available: bool = searxng_manager.is_available()
            logger.debug(f"_run_medium searxng_available={searxng_available}")
            if searxng_available:
                self._emit_status(f"Thinking Effort (Medium) · Searching {len(queries)} query(ies) via SearXNG...")
                logger.info(f"_run_medium running SearXNG search for {len(queries)} query(ies)")
                compressed_facts = self._run_searxng_and_compress(queries, per_query_results=3, max_bullets=12)
                logger.debug(f"_run_medium compressed_facts length={len(compressed_facts)}")
                self._log_step("📚 Medium · Compressed Facts", compressed_facts)
            else:
                logger.warning("_run_medium SearXNG unavailable; skipping web search")
                compressed_facts = "- Live web search skipped (SearXNG offline)."
                self._log_step("⚠ Medium · SearXNG Offline", compressed_facts)

            self._emit_status("Thinking Effort (Medium) · Final Cycle: Synthesizing grounded answer...")
            synth_msgs: List[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        f"{build_default_system_prompt()}\n"
                        "Use the verified compressed_facts below alongside your reasoning to answer thoroughly."
                    ),
                },
            ]
            recent_msgs = self._build_recent_context_messages(max_recent_turns=2)
            logger.debug(f"_run_medium recent context message count={len(recent_msgs)}")
            synth_msgs.extend(recent_msgs)
            synth_msgs.append(
                {
                    "role": "user",
                    "content": (
                        f"User Prompt:\n{self.prompt}\n\n"
                        f"compressed_facts:\n{compressed_facts}\n\n"
                        "Write a clear, accurate answer:"
                    ),
                }
            )
            logger.info("_run_medium calling final synthesis cycle")
            result: str = self._call_ollama_cycle(synth_msgs, think=True, stream_to_ui=True, temperature=0.25)
            logger.info(f"_run_medium completed; response length={len(result)}")
            return result
        except Exception:
            logger.exception("_run_medium failed with unhandled exception")
            raise

    def _run_high(self) -> str:
        logger.info(f"_run_high entry: mode={self.effort}")
        try:
            # 4-6 Cycles: Understand via deep_research -> research_plan sub-questions -> loop deep_research -> synthesize
            max_iters: int = int(self.cfg["high_max_iterations"])
            logger.debug(f"_run_high max_iters={max_iters}")
            compressed_sections: List[str] = []

            # Cycle 1: Initial problem framing / deep research pass
            self._emit_status("Thinking Effort (High) · Cycle 1: Deep understanding pass...")
            if searxng_manager.is_available():
                from core.deep_research import deep_research_engine

                logger.info("_run_high Cycle 1: running deep_research_engine")
                seed_res: Dict[str, Any] = deep_research_engine.run_research(
                    topic=self.prompt,
                    max_iterations=1,
                    urls_per_round=2,
                    on_progress=lambda msg: self._emit_status(f"High · Cycle 1 Research: {msg}"),
                    is_aborted=lambda: self._is_aborted,
                )
                logger.debug(f"_run_high Cycle 1 seed_res status={seed_res.get('status')}")
                if seed_res.get("status") == "success":
                    for img_p in list(seed_res.get("image_paths", []) or []):
                        if str(img_p) not in self._collected_image_paths:
                            self._collected_image_paths.append(str(img_p))
                    seed_md: str = strip_think_tags(str(seed_res.get("report_markdown", ""))).strip()
                    logger.debug(f"_run_high Cycle 1 seed_md length={len(seed_md)}")
                    if seed_md:
                        compressed_sections.append(f"### Overview Findings\n{seed_md[:1500]}")
                        self._log_step("🔬 High · Cycle 1 Initial Research", seed_md[:1000])
                else:
                    logger.warning(f"_run_high Cycle 1 deep_research returned non-success status: {seed_res.get('status')}")
            else:
                logger.warning("_run_high Cycle 1: SearXNG unavailable; running offline problem framing")
                understand_msgs: List[Dict[str, Any]] = [
                    {
                        "role": "system",
                        "content": "Analyze the user's problem statement and identify key unknowns in concise bullet points.",
                    },
                    {"role": "user", "content": self.prompt},
                ]
                understanding: str = self._call_ollama_cycle(understand_msgs, think=True, stream_to_ui=False)
                logger.debug(f"_run_high Cycle 1 understanding length={len(understanding)}")
                compressed_sections.append(f"### Problem Understanding\n{understanding}")
                self._log_step("🧠 High · Cycle 1 Problem Framing", understanding)

            if self._is_aborted:
                logger.warning("_run_high aborted after Cycle 1")
                return ""

            # Cycle 2: Break prompt into 2-4 specific sub-questions (research_plan)
            self._emit_status("Thinking Effort (High) · Cycle 2: Building research_plan sub-questions...")
            logger.info("_run_high Cycle 2: generating research_plan")
            plan_msgs: List[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        f"Break the user's request into 2 to {min(4, max_iters)} specific, non-overlapping sub-questions "
                        "that together fully answer the request. Return ONLY a JSON array of sub-question strings."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Prompt:\n{self.prompt}\n\n"
                        f"Initial Context:\n" + ("\n".join(compressed_sections) or "None yet.")
                    ),
                },
            ]
            raw_plan: str = self._call_ollama_cycle(plan_msgs, think=True, stream_to_ui=False, temperature=0.15)
            logger.debug(f"_run_high Cycle 2 raw_plan length={len(raw_plan)}")
            research_plan: List[str] = parse_json_list(
                raw_plan,
                fallback=[self.prompt],
                max_items=min(4, max_iters),
            )
            logger.info(f"_run_high Cycle 2 extracted {len(research_plan)} sub-questions: {research_plan}")
            self._log_step("📋 High · Cycle 2 Research Plan", "\n".join(f"{i}. {q}" for i, q in enumerate(research_plan, 1)))

            # Cycle 3 Loop (Max high_max_iterations): fulfill all sub-questions into compressed_facts
            for idx, sub_q in enumerate(research_plan[:max_iters], start=1):
                if self._is_aborted:
                    logger.warning(f"_run_high aborted during Cycle 3 at sub-question {idx}/{len(research_plan)}")
                    return ""
                logger.info(f"_run_high Cycle 3.{idx}/{len(research_plan)}: sub_q='{sub_q}'")
                self._emit_status(f"Thinking Effort (High) · Cycle 3.{idx}/{len(research_plan)}: Investigating '{sub_q[:55]}'...")
                if searxng_manager.is_available():
                    from core.deep_research import deep_research_engine

                    sub_res: Dict[str, Any] = deep_research_engine.run_research(
                        topic=sub_q,
                        max_iterations=1,
                        urls_per_round=2,
                        on_progress=lambda msg, step_idx=idx: self._emit_status(f"High · Sub-query {step_idx}: {msg}"),
                        is_aborted=lambda: self._is_aborted,
                    )
                    logger.debug(f"_run_high Cycle 3.{idx} sub_res status={sub_res.get('status')}")
                    if sub_res.get("status") == "success":
                        for img_p in list(sub_res.get("image_paths", []) or []):
                            if str(img_p) not in self._collected_image_paths:
                                self._collected_image_paths.append(str(img_p))
                        raw_note: str = strip_think_tags(str(sub_res.get("report_markdown", ""))).strip()[:1600]
                        logger.debug(f"_run_high Cycle 3.{idx} raw_note length={len(raw_note)}")
                        bullet_summary: str = self._call_ollama_cycle(
                            [
                                {
                                    "role": "system",
                                    "content": "Compress these findings into 3-6 dense factual bullet points preserving exact data and URLs.",
                                },
                                {"role": "user", "content": f"Sub-question: {sub_q}\n\nFindings:\n{raw_note}"},
                            ],
                            think=False,
                            stream_to_ui=False,
                            temperature=0.1,
                        )
                        fact_block: str = bullet_summary or raw_note
                        logger.debug(f"_run_high Cycle 3.{idx} fact_block length={len(fact_block)}")
                        compressed_sections.append(f"### Sub-question {idx}: {sub_q}\n{fact_block}")
                        self._log_step(f"🔍 High · Sub-question {idx} Compressed", fact_block)
                        continue
                    logger.warning(f"_run_high Cycle 3.{idx} deep_research failed; falling back to offline analysis")
                else:
                    logger.warning(f"_run_high Cycle 3.{idx} SearXNG unavailable; falling back to offline analysis")

                # Offline fallback analysis cycle when SearXNG is unavailable
                offline_note: str = self._call_ollama_cycle(
                    [
                        {
                            "role": "system",
                            "content": "Answer this specific sub-question accurately and concisely in 3-6 factual bullet points.",
                        },
                        {"role": "user", "content": f"Main Prompt: {self.prompt}\nSub-question: {sub_q}"},
                    ],
                    think=True,
                    stream_to_ui=False,
                    temperature=0.2,
                )
                logger.debug(f"_run_high Cycle 3.{idx} offline_note length={len(offline_note)}")
                if offline_note:
                    compressed_sections.append(f"### Sub-question {idx}: {sub_q}\n{offline_note}")
                    self._log_step(f"💡 High · Sub-question {idx} Analysis", offline_note)

            compressed_facts: str = "\n\n".join(compressed_sections).strip()
            logger.debug(f"_run_high pre-truncation compressed_facts length={len(compressed_facts)}")
            if len(compressed_facts) > 7500:
                logger.info(f"_run_high truncating compressed_facts from {len(compressed_facts)} to 7450 chars")
                compressed_facts = compressed_facts[:7450].rstrip() + "\n...(truncated)"

            # Final Synthesis Cycle
            logger.info("_run_high calling final synthesis cycle")
            self._emit_status("Thinking Effort (High) · Final Cycle: Synthesizing comprehensive response...")
            final_msgs: List[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        f"{build_default_system_prompt()}\n"
                        "Synthesize a thorough, well-structured final response grounded in compressed_facts."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"User Prompt:\n{self.prompt}\n\n"
                        f"compressed_facts:\n{compressed_facts}\n\n"
                        "Deliver the comprehensive final response:"
                    ),
                },
            ]
            result: str = self._call_ollama_cycle(final_msgs, think=True, stream_to_ui=True, temperature=0.25)
            logger.info(f"_run_high completed; response length={len(result)}")
            return result
        except Exception:
            logger.exception("_run_high failed with unhandled exception")
            raise

    def _run_xhigh(self) -> str:
        logger.info(f"_run_xhigh entry: mode={self.effort}")
        try:
            # 6-10 Cycles: Sentence-by-sentence intent_checklist -> search loop -> Draft -> Critic -> max 1 Patch cycle
            max_search_loops: int = int(self.cfg["xhigh_max_search_loops"])
            max_total_cycles: int = int(self.cfg["xhigh_max_cycles"])
            logger.debug(f"_run_xhigh max_search_loops={max_search_loops}, max_total_cycles={max_total_cycles}")

            # Cycle 1: Sentence-by-sentence deconstruction into intent_checklist
            logger.info("_run_xhigh Cycle 1: sentence-by-sentence deconstruction")
            self._emit_status("Thinking Effort (XHigh) · Cycle 1: Sentence-by-sentence deconstruction...")
            deconstruct_msgs: List[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        "Perform a strict sentence-by-sentence deconstruction of the user's prompt. "
                        "List every explicit requirement, implied constraint, technical edge case, and deliverable. "
                        "Return ONLY a JSON array of checklist strings (3 to 8 items)."
                    ),
                },
                {"role": "user", "content": self.prompt},
            ]
            raw_checklist: str = self._call_ollama_cycle(
                deconstruct_msgs,
                think=True,
                stream_to_ui=False,
                temperature=0.15,
            )
            logger.debug(f"_run_xhigh Cycle 1 raw_checklist length={len(raw_checklist)}")
            intent_checklist: List[str] = parse_json_list(raw_checklist, fallback=[self.prompt], max_items=8)
            logger.info(f"_run_xhigh Cycle 1 extracted {len(intent_checklist)} checklist items: {intent_checklist}")
            checklist_md: str = "\n".join(f"- [ ] {item}" for item in intent_checklist)
            self._log_step("🧪 XHigh · Cycle 1 Intent Checklist", checklist_md)

            # Cycles 2..N: Deep Research / Verification Loop (capped by xhigh_max_search_loops & max_total_cycles - 3)
            compressed_facts_list: List[str] = []
            allowed_loops: int = min(max_search_loops, max(1, max_total_cycles - 4))
            logger.debug(f"_run_xhigh allowed_loops={allowed_loops}")
            for loop_idx in range(1, allowed_loops + 1):
                if self._is_aborted or self._cycle_count >= (max_total_cycles - 3):
                    logger.warning(
                        f"_run_xhigh breaking verification loop at {loop_idx}/{allowed_loops}: "
                        f"is_aborted={self._is_aborted}, cycle_count={self._cycle_count}"
                    )
                    break
                target_items_slice: List[str] = intent_checklist[
                    (loop_idx - 1)::allowed_loops
                ] or intent_checklist[:2]
                logger.info(f"_run_xhigh verification loop {loop_idx}/{allowed_loops}: target_items={target_items_slice}")
                if searxng_manager.is_available():
                    self._emit_status(
                        f"Thinking Effort (XHigh) · Research Loop {loop_idx}/{allowed_loops}: Generating verification queries..."
                    )
                    q_gen_msgs: List[Dict[str, Any]] = [
                        {
                            "role": "system",
                            "content": (
                                "Generate 1 to 2 sharp web search queries to verify facts and resolve ambiguities "
                                "for these checklist items. Return ONLY a JSON array of query strings."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (
                                f"Original Prompt: {self.prompt}\n"
                                f"Checklist Focus:\n" + "\n".join(f"- {it}" for it in target_items_slice)
                                + f"\nFacts Already Collected:\n" + ("\n".join(compressed_facts_list[-2:]) or "None")
                            ),
                        },
                    ]
                    raw_q: str = self._call_ollama_cycle(q_gen_msgs, think=False, stream_to_ui=False, temperature=0.1)
                    logger.debug(f"_run_xhigh loop {loop_idx} raw_q length={len(raw_q)}")
                    loop_queries: List[str] = parse_json_list(raw_q, fallback=target_items_slice[:1], max_items=2)
                    logger.info(f"_run_xhigh loop {loop_idx} generated {len(loop_queries)} queries: {loop_queries}")
                    loop_facts: str = self._run_searxng_and_compress(
                        loop_queries,
                        per_query_results=3,
                        max_bullets=8,
                        fetch_top_page=True,
                    )
                    logger.debug(f"_run_xhigh loop {loop_idx} loop_facts length={len(loop_facts)}")
                    compressed_facts_list.append(f"### Verification Loop {loop_idx}\n{loop_facts}")
                    self._log_step(f"🔍 XHigh · Loop {loop_idx} Compressed Facts", loop_facts)
                else:
                    logger.warning(f"_run_xhigh loop {loop_idx}: SearXNG unavailable; running offline edge-case analysis")
                    self._emit_status(
                        f"Thinking Effort (XHigh) · Analysis Loop {loop_idx}/{allowed_loops}: Verifying edge cases..."
                    )
                    edge_analysis: str = self._call_ollama_cycle(
                        [
                            {
                                "role": "system",
                                "content": (
                                    "Analyze edge cases, constraints, and technical facts needed to satisfy the checklist items. "
                                    "Output 3 to 6 dense bullet points."
                                ),
                            },
                            {
                                "role": "user",
                                "content": (
                                    f"Prompt: {self.prompt}\nFocus Items:\n"
                                    + "\n".join(f"- {it}" for it in target_items_slice)
                                ),
                            },
                        ],
                        think=True,
                        stream_to_ui=False,
                        temperature=0.2,
                    )
                    logger.debug(f"_run_xhigh loop {loop_idx} edge_analysis length={len(edge_analysis)}")
                    if edge_analysis:
                        compressed_facts_list.append(f"### Edge-Case Analysis {loop_idx}\n{edge_analysis}")
                        self._log_step(f"🔎 XHigh · Loop {loop_idx} Edge Analysis", edge_analysis)

            if self._is_aborted:
                logger.warning("_run_xhigh aborted before Draft Cycle")
                return ""

            compressed_facts: str = "\n\n".join(compressed_facts_list).strip() or "- No external search context."
            logger.debug(f"_run_xhigh pre-truncation compressed_facts length={len(compressed_facts)}")
            if len(compressed_facts) > 6500:
                logger.info(f"_run_xhigh truncating compressed_facts from {len(compressed_facts)} to 6450 chars")
                compressed_facts = compressed_facts[:6450].rstrip() + "\n...(truncated)"

            # Draft Cycle
            logger.info("_run_xhigh Draft Cycle: generating full verified response")
            self._emit_status("Thinking Effort (XHigh) · Draft Cycle: Writing full verified response...")
            draft_msgs: List[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        f"{build_default_system_prompt()}\n"
                        "Address EVERY requirement in intent_checklist cleanly using compressed_facts."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"User Prompt:\n{self.prompt}\n\n"
                        f"intent_checklist:\n{checklist_md}\n\n"
                        f"compressed_facts:\n{compressed_facts}\n\n"
                        "Write the complete draft response:"
                    ),
                },
            ]
            draft_text: str = self._call_ollama_cycle(
                draft_msgs,
                think=True,
                stream_to_ui=False,
                temperature=0.25,
            )
            logger.info(f"_run_xhigh Draft Cycle complete; draft_text length={len(draft_text)}")
            self._log_step("📝 XHigh · Draft Complete", draft_text[:700] + ("..." if len(draft_text) > 700 else ""))

            if self._is_aborted:
                logger.warning("_run_xhigh aborted before Critic Cycle")
                return ""

            # Critic Cycle
            logger.info("_run_xhigh Critic Cycle: auditing draft against intent_checklist")
            self._emit_status("Thinking Effort (XHigh) · Critic Cycle: Stress-testing draft against intent_checklist...")
            critic_msgs: List[Dict[str, Any]] = [
                {
                    "role": "system",
                    "content": (
                        "You are a strict technical critic. Compare the draft strictly against every item in intent_checklist "
                        "and compressed_facts. Identify any missed nuance, unsupported claim, or weak assumption. "
                        'Return ONLY JSON: {"has_gaps": boolean, "gaps": [string], "critique": string}.'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"intent_checklist:\n{checklist_md}\n\n"
                        f"compressed_facts:\n{compressed_facts[:2600]}\n\n"
                        f"Draft to Audit:\n{draft_text[:3600]}"
                    ),
                },
            ]
            raw_critique: str = self._call_ollama_cycle(
                critic_msgs,
                think=True,
                stream_to_ui=False,
                temperature=0.1,
            )
            logger.debug(f"_run_xhigh Critic Cycle raw_critique length={len(raw_critique)}")
            critique_obj: Dict[str, Any] = parse_json_dict(raw_critique)
            gaps: List[str] = [str(g).strip() for g in list(critique_obj.get("gaps", []) or []) if str(g).strip()]
            has_gaps: bool = bool(critique_obj.get("has_gaps", bool(gaps))) or bool(gaps)
            critique_summary: str = str(critique_obj.get("critique", "")).strip() or (
                "; ".join(gaps) if gaps else "All checklist requirements verified."
            )
            logger.info(f"_run_xhigh Critic Audit: has_gaps={has_gaps}, gap_count={len(gaps)}")
            self._log_step(
                "⚖ XHigh · Critic Audit",
                f"has_gaps={has_gaps}\n{critique_summary}",
            )

            # 1 Targeted Patch Cycle if gaps exist and cycle budget remains
            if has_gaps and self._cycle_count < max_total_cycles and not self._is_aborted:
                logger.info(
                    f"_run_xhigh Patch Cycle: fixing {len(gaps)} gap(s) "
                    f"(cycle_count={self._cycle_count}/{max_total_cycles})"
                )
                self._emit_status("Thinking Effort (XHigh) · Patch Cycle: Fixing identified gaps...")
                patch_msgs: List[Dict[str, Any]] = [
                    {
                        "role": "system",
                        "content": (
                            f"{build_default_system_prompt()}\n"
                            "Refine the draft by strictly fixing all critic gaps while keeping accurate parts intact."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"User Prompt:\n{self.prompt}\n\n"
                            f"intent_checklist:\n{checklist_md}\n\n"
                            f"Critic Findings & Gaps to Fix:\n{critique_summary}\n"
                            + ("\n".join(f"- {g}" for g in gaps) if gaps else "")
                            + f"\n\nPrevious Draft:\n{draft_text[:3200]}\n\n"
                            "Produce the final patched response:"
                        ),
                    },
                ]
                patched_text: str = self._call_ollama_cycle(
                    patch_msgs,
                    think=True,
                    stream_to_ui=True,
                    temperature=0.2,
                )
                final_res: str = patched_text or draft_text
                logger.info(f"_run_xhigh completed with patch; response length={len(final_res)}")
                return final_res

            logger.info(
                f"_run_xhigh completed without patch (has_gaps={has_gaps}, "
                f"cycle_count={self._cycle_count}/{max_total_cycles}); response length={len(draft_text)}"
            )
            return draft_text
        except Exception:
            logger.exception("_run_xhigh failed with unhandled exception")
            raise

    def run(self) -> None:
        if not self.model_name:
            self.request_failed.emit("No Ollama Main LLM model configured in Settings.")
            return
        if not self.prompt:
            self.request_failed.emit("Prompt cannot be empty.")
            return

        try:
            self._cycle_count = 0
            self._collected_image_paths = []
            if self.effort == "off":
                final_text: str = self._run_off_or_low(think=False)
            elif self.effort == "low":
                final_text = self._run_off_or_low(think=True)
            elif self.effort == "medium":
                final_text = self._run_medium()
            elif self.effort == "high":
                final_text = self._run_high()
            else:
                final_text = self._run_xhigh()

            if self._is_aborted:
                return
            cleaned_final: str = fix_mermaid_blocks(str(final_text or "").strip())
            self.response_ready.emit(cleaned_final)
        except urllib.error.URLError as url_err:
            logger.error(f"[ThinkingEngine] Network error: {url_err}")
            if not self._is_aborted:
                self.request_failed.emit(f"Could not reach Ollama at {self.host}:{self.port}. Is Ollama running?")
        except Exception as exc:
            logger.error(f"[ThinkingEngine] Execution failed: {exc}", exc_info=True)
            if not self._is_aborted:
                self.request_failed.emit(f"Thinking Effort ({self.effort}) failed: {exc}")
