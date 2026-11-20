from __future__ import annotations
import html as html_lib
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal

from core.chat import format_system_date_context
from core.logger import logger
from core.searxng import searxng_manager
from core.settings import get_configured_main_model, load_settings


# Maximum characters extracted per webpage before passing to the summarizer LLM
DEFAULT_MAX_PAGE_CHARS: int = 7500


def _strip_think_tags(text: str) -> str:
    # Removes optional reasoning <think>...</think> tags emitted by thinking models
    return re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.DOTALL | re.IGNORECASE).strip()


def _fallback_html_to_markdown(raw_html: str) -> str:
    # Lightweight regex fallback if trafilatura is not installed in the Python environment
    cleaned: str = re.sub(r"<(script|style|noscript|svg|header|footer|nav)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<(h[1-6])[^>]*>(.*?)</\1>", r"\n## \2\n", cleaned, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<(p|div|br|li|tr)[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html_lib.unescape(cleaned)
    lines: List[str] = [re.sub(r"\s+", " ", ln).strip() for ln in cleaned.splitlines()]
    non_empty: List[str] = [ln for ln in lines if ln]
    return "\n\n".join(non_empty)


def fetch_webpage_markdown(url: str, max_chars: int = DEFAULT_MAX_PAGE_CHARS, timeout: float = 15.0) -> Dict[str, Any]:
    # Fetches webpage HTML via curl_cffi (Chrome TLS impersonation) and extracts clean Markdown via trafilatura
    clean_url: str = str(url or "").strip()
    if not clean_url or not clean_url.lower().startswith(("http://", "https://")):
        return {"status": "error", "url": clean_url, "message": "URL must start with http:// or https://."}

    start_ts: float = time.time()
    raw_html: str = ""
    fetch_backend: str = "curl_cffi"

    # Step 1: Retrieve webpage HTML using curl_cffi requests
    try:
        from curl_cffi import requests as cffi_requests

        logger.debug(f"[DeepResearch] Fetching URL via curl_cffi: {clean_url}")
        resp = cffi_requests.get(
            clean_url,
            impersonate="chrome",
            timeout=timeout,
            allow_redirects=True,
        )
        status_code: int = int(getattr(resp, "status_code", 200))
        if status_code >= 400:
            return {
                "status": "error",
                "url": clean_url,
                "message": f"Webpage returned HTTP {status_code}.",
            }
        raw_html = str(resp.text or "")
    except ImportError:
        fetch_backend = "urllib_fallback"
        logger.warning("[DeepResearch] 'curl_cffi' not installed; falling back to urllib.request.")
        try:
            req = urllib.request.Request(
                clean_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_html = resp.read(524288).decode("utf-8", errors="ignore")
        except Exception as exc:
            logger.error(f"[DeepResearch] Fallback fetch failed for {clean_url}: {exc}")
            return {"status": "error", "url": clean_url, "message": f"Failed to fetch webpage: {exc}"}
    except Exception as exc:
        logger.error(f"[DeepResearch] curl_cffi fetch failed for {clean_url}: {exc}")
        return {"status": "error", "url": clean_url, "message": f"Failed to fetch webpage: {exc}"}

    if not raw_html.strip():
        return {"status": "error", "url": clean_url, "message": "Webpage returned empty HTML body."}

    # Extract page title if available
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw_html, flags=re.IGNORECASE | re.DOTALL)
    page_title: str = (
        html_lib.unescape(re.sub(r"\s+", " ", title_match.group(1))).strip()
        if title_match is not None
        else clean_url
    )

    # Step 2: Extract clean Markdown using trafilatura
    extracted_md: str = ""
    extractor_backend: str = "trafilatura"
    try:
        import trafilatura

        extracted = trafilatura.extract(
            raw_html,
            url=clean_url,
            output_format="markdown",
            include_links=True,
            include_tables=True,
            favor_recall=True,
        )
        extracted_md = str(extracted or "").strip()
    except ImportError:
        extractor_backend = "regex_fallback"
        logger.warning("[DeepResearch] 'trafilatura' not installed; falling back to basic HTML text extraction.")
    except Exception as exc:
        logger.debug(f"[DeepResearch] trafilatura extraction warning for {clean_url}: {exc}")

    if not extracted_md:
        extracted_md = _fallback_html_to_markdown(raw_html)
        extractor_backend = f"{extractor_backend}_with_fallback"

    cap: int = max(800, min(20000, int(max_chars or DEFAULT_MAX_PAGE_CHARS)))
    truncated: bool = len(extracted_md) > cap
    if truncated:
        extracted_md = extracted_md[:cap].rstrip() + "\n\n...(content truncated)..."

    elapsed_ms: float = (time.time() - start_ts) * 1000.0
    logger.debug(
        f"[DeepResearch] Extracted {len(extracted_md)} markdown chars from {clean_url} in {elapsed_ms:.0f}ms "
        f"(fetch={fetch_backend}, extractor={extractor_backend})"
    )
    return {
        "status": "success",
        "url": clean_url,
        "title": page_title,
        "fetch_backend": fetch_backend,
        "extractor_backend": extractor_backend,
        "truncated": truncated,
        "markdown": extracted_md,
    }


def _call_local_ollama_chat(
    messages: List[Dict[str, str]],
    model_name: str,
    host: str,
    port: int,
    temperature: float = 0.2,
    num_ctx: int = 8192,
    timeout: float = 120.0,
) -> str:
    # Synchronous Ollama /api/chat helper for Planner, Webpage Summarizer, and Final Report LLM blocks
    endpoint: str = f"http://{host}:{port}/api/chat"
    payload: Dict[str, Any] = {
        "model": model_name,
        "messages": messages,
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "options": {
            "temperature": temperature,
            "num_ctx": num_ctx,
        },
    }
    raw_bytes: bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=raw_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parsed: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            return _strip_think_tags(parsed.get("message", {}).get("content", ""))
    except urllib.error.HTTPError as http_err:
        if http_err.code == 400 and "think" in payload:
            retry_payload: Dict[str, Any] = dict(payload)
            retry_payload.pop("think", None)
            retry_req = urllib.request.Request(
                endpoint,
                data=json.dumps(retry_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(retry_req, timeout=timeout) as retry_resp:
                parsed_retry: Dict[str, Any] = json.loads(retry_resp.read().decode("utf-8"))
                return _strip_think_tags(parsed_retry.get("message", {}).get("content", ""))
        raise


def _parse_planner_json(raw_text: str, fallback_topic: str) -> Tuple[bool, List[str], str]:
    # Extracts {"enough_info": bool, "queries": [...], "reasoning": "..."} from LLM Planner output
    cleaned: str = _strip_think_tags(raw_text)
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    candidate: str = fence_match.group(1).strip() if fence_match else cleaned
    obj_match = re.search(r"\{[\s\S]*\}", candidate)
    if obj_match is not None:
        try:
            data: Any = json.loads(obj_match.group(0))
            if isinstance(data, dict):
                enough: bool = bool(data.get("enough_info", False))
                raw_queries: Any = data.get("queries", [])
                queries: List[str] = []
                if isinstance(raw_queries, list):
                    for q in raw_queries:
                        q_str: str = str(q).strip()
                        if q_str and q_str not in queries:
                            queries.append(q_str)
                reasoning: str = str(data.get("reasoning", "")).strip()
                return enough, queries[:3], reasoning
        except Exception as exc:
            logger.debug(f"[DeepResearch] Planner JSON parse fallback: {exc}")

    return False, [fallback_topic], "Fallback to primary topic search query."


class DeepResearchEngine:
    # Implements the 4-block iterative Deep Research architecture:
    # 1. LLM Planner / Evaluator ("Brain") -> 2. SearXNG Block -> 3. Read & Summarize Webpage Block -> 4. Final Report LLM
    def run_research(
        self,
        topic: str,
        max_iterations: int = 3,
        urls_per_round: int = 3,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        clean_topic: str = str(topic or "").strip()
        if not clean_topic:
            return {"status": "error", "message": "Research topic cannot be empty."}

        if not searxng_manager.is_available():
            return {
                "status": "error",
                "message": "Deep Research requires an active SearXNG instance, which is currently unavailable or disabled.",
            }

        settings: Dict[str, Any] = load_settings()
        host: str = str(settings.get("ollama_host", "127.0.0.1"))
        port: int = int(settings.get("ollama_port", 11434))
        model_name: str = get_configured_main_model(settings)
        date_ctx: str = format_system_date_context()

        clamped_iters: int = max(1, min(4, int(max_iterations or 3)))
        clamped_urls: int = max(1, min(3, int(urls_per_round or 3)))
        start_ts: float = time.time()

        memory_notes: List[Dict[str, str]] = []
        visited_urls: Set[str] = set()
        executed_queries: List[str] = []

        def _notify_progress(msg: str) -> None:
            logger.info(f"[DeepResearch] {msg}")
            if on_progress is not None:
                try:
                    on_progress(msg)
                except Exception as exc:
                    logger.debug(f"[DeepResearch] Progress callback error: {exc}")

        _notify_progress(f"Starting Deep Research on '{clean_topic[:70]}' (model: {model_name})...")

        # Iterative Loop: Block 1 (Planner/Evaluator) <-> Block 2 (SearXNG) -> Block 3 (Read & Summarize)
        for iteration in range(1, clamped_iters + 1):
            _notify_progress(f"Step 1/4 · Planner/Evaluator (Round {iteration}/{clamped_iters})...")

            notes_digest: str = "None yet."
            if memory_notes:
                digest_lines: List[str] = []
                for idx, note in enumerate(memory_notes, start=1):
                    digest_lines.append(
                        f"Note {idx} [{note['title']}]({note['url']}):\n{note['summary']}"
                    )
                notes_digest = "\n\n".join(digest_lines)

            planner_messages: List[Dict[str, str]] = [
                {
                    "role": "system",
                    "content": (
                        "You are the Planner & Evaluator ('Brain') of a Deep Research pipeline. "
                        f"{date_ctx} "
                        "Decide whether the collected research notes are sufficient to write a thorough, accurate answer "
                        "to the user's prompt. If more information is needed, generate 1 to 3 focused web search queries "
                        "that do not repeat previous queries.\n"
                        "Return ONLY valid JSON with keys: "
                        '{"enough_info": boolean, "reasoning": string, "queries": [string]}.'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"User Prompt: {clean_topic}\n"
                        f"Iteration: {iteration} of {clamped_iters}\n"
                        f"Previous Search Queries: {json.dumps(executed_queries)}\n"
                        f"Collected Research Notes in Memory ({len(memory_notes)}):\n{notes_digest}\n\n"
                        "Respond with JSON only."
                    ),
                },
            ]

            try:
                planner_raw: str = _call_local_ollama_chat(
                    planner_messages, model_name=model_name, host=host, port=port, temperature=0.1
                )
            except Exception as exc:
                logger.error(f"[DeepResearch] Planner LLM failed on round {iteration}: {exc}", exc_info=True)
                if memory_notes:
                    break
                return {"status": "error", "message": f"Planner LLM failed: {exc}"}

            enough_info, planned_queries, reasoning = _parse_planner_json(planner_raw, clean_topic)
            logger.debug(
                f"[DeepResearch] Round {iteration} Planner decision: enough_info={enough_info}, "
                f"queries={planned_queries}, reasoning='{reasoning}'"
            )

            # Force at least 1 search round if memory is still empty
            if enough_info and len(memory_notes) > 0:
                _notify_progress(f"Planner ready to answer after {iteration - 1} search round(s).")
                break

            fresh_queries: List[str] = [
                q for q in planned_queries if q.lower() not in {eq.lower() for eq in executed_queries}
            ]
            if not fresh_queries and not memory_notes:
                fresh_queries = [clean_topic]
            if not fresh_queries:
                _notify_progress("No additional unique search queries needed; moving to Final Report.")
                break

            # Block 2: SearXNG Block — Runs queries and collects ranked candidate URLs
            _notify_progress(
                f"Step 2/4 · SearXNG searching {len(fresh_queries)} query(ies) (Round {iteration}/{clamped_iters})..."
            )
            candidate_urls: List[Dict[str, str]] = []
            seen_round_urls: Set[str] = set()

            for q_text in fresh_queries:
                executed_queries.append(q_text)
                search_res: Dict[str, Any] = searxng_manager.search(q_text, max_results=5)
                if search_res.get("status") != "success":
                    logger.warning(f"[DeepResearch] SearXNG query '{q_text}' failed: {search_res.get('message')}")
                    continue
                for item in list(search_res.get("results", [])):
                    u_str: str = str(item.get("url", "")).strip()
                    if not u_str or u_str in visited_urls or u_str in seen_round_urls:
                        continue
                    seen_round_urls.add(u_str)
                    candidate_urls.append({
                        "url": u_str,
                        "title": str(item.get("title", "")).strip() or u_str,
                        "snippet": str(item.get("snippet", "")).strip(),
                        "query": q_text,
                    })

            top_urls: List[Dict[str, str]] = candidate_urls[:clamped_urls]
            if not top_urls:
                logger.info(f"[DeepResearch] Round {iteration} yielded 0 new unvisited URLs.")
                if memory_notes:
                    break
                continue

            # Block 3: Read & Summarize Webpage Block — Scrapes top 2–3 URLs & saves notes to memory
            _notify_progress(
                f"Step 3/4 · Reading & summarizing top {len(top_urls)} webpage(s) (Round {iteration}/{clamped_iters})..."
            )
            for url_idx, entry in enumerate(top_urls, start=1):
                target_url: str = entry["url"]
                visited_urls.add(target_url)
                _notify_progress(
                    f"Step 3/4 · Scraping [{url_idx}/{len(top_urls)}] {entry['title'][:45]}..."
                )
                page_data: Dict[str, Any] = fetch_webpage_markdown(target_url, max_chars=DEFAULT_MAX_PAGE_CHARS)
                if page_data.get("status") != "success":
                    logger.debug(
                        f"[DeepResearch] Could not scrape {target_url} ({page_data.get('message')}); using search snippet."
                    )
                    if entry.get("snippet"):
                        memory_notes.append({
                            "url": target_url,
                            "title": entry["title"],
                            "query": entry["query"],
                            "summary": f"Search snippet (page unreachable): {entry['snippet']}",
                        })
                    continue

                page_md: str = str(page_data.get("markdown", "")).strip()
                page_title: str = str(page_data.get("title", "") or entry["title"])
                summarizer_messages: List[Dict[str, str]] = [
                    {
                        "role": "system",
                        "content": (
                            "You are a factual research analyst. Extract and summarize ONLY the facts, data points, "
                            "dates, and key insights from the webpage Markdown that are directly relevant to the user's prompt. "
                            "Keep the notes concise (bullet points, max 220 words) and strictly faithful to the source text."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"User Prompt: {clean_topic}\n"
                            f"Source Title: {page_title}\n"
                            f"Source URL: {target_url}\n\n"
                            f"Extracted Webpage Markdown:\n{page_md}"
                        ),
                    },
                ]
                try:
                    summary_text: str = _call_local_ollama_chat(
                        summarizer_messages, model_name=model_name, host=host, port=port, temperature=0.1
                    )
                    if summary_text:
                        memory_notes.append({
                            "url": target_url,
                            "title": page_title,
                            "query": entry["query"],
                            "summary": summary_text,
                        })
                        logger.debug(
                            f"[DeepResearch] Saved memory note #{len(memory_notes)} from '{page_title}' "
                            f"({len(summary_text)} chars)"
                        )
                except Exception as exc:
                    logger.warning(f"[DeepResearch] Summarizer failed for {target_url}: {exc}")

        # Block 4: Final Report LLM — Merges all notes and writes structured Markdown output
        _notify_progress(
            f"Step 4/4 · Final Report LLM merging {len(memory_notes)} research note(s) into Markdown..."
        )
        compiled_notes_parts: List[str] = []
        for idx, note in enumerate(memory_notes, start=1):
            compiled_notes_parts.append(
                f"### Source {idx}: {note['title']}\n"
                f"URL: {note['url']}\n"
                f"Query: {note['query']}\n"
                f"{note['summary']}"
            )
        compiled_notes: str = "\n\n".join(compiled_notes_parts) or "No webpage notes could be retrieved."

        report_messages: List[Dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    "You are the Final Report writer for Ethorax Deep Research. "
                    f"{date_ctx} "
                    "Synthesize all provided research notes into a clear, comprehensive, well-structured standard Markdown report. "
                    "Use headings (## / ###), bullet points, tables when helpful, inline citations as [Source Title](URL), "
                    "and end with a '## Sources' section listing every referenced link."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Original User Prompt: {clean_topic}\n\n"
                    f"Collected Research Notes:\n{compiled_notes}\n\n"
                    "Write the final Markdown research report now."
                ),
            },
        ]

        try:
            final_report_md: str = _call_local_ollama_chat(
                report_messages, model_name=model_name, host=host, port=port, temperature=0.25
            )
        except Exception as exc:
            logger.error(f"[DeepResearch] Final Report LLM failed: {exc}", exc_info=True)
            return {"status": "error", "message": f"Final Report synthesis failed: {exc}"}

        elapsed_sec: float = round(time.time() - start_ts, 2)
        sources_list: List[Dict[str, str]] = [
            {"title": n["title"], "url": n["url"], "query": n["query"]} for n in memory_notes
        ]
        logger.info(
            f"[DeepResearch] Completed research for '{clean_topic[:60]}' in {elapsed_sec}s "
            f"(queries={len(executed_queries)}, notes={len(memory_notes)}, report_chars={len(final_report_md)})"
        )
        return {
            "status": "success",
            "topic": clean_topic,
            "model": model_name,
            "elapsed_seconds": elapsed_sec,
            "queries_executed": executed_queries,
            "sources": sources_list,
            "report_markdown": final_report_md,
        }


class DeepResearchWorker(QThread):
    # Background QThread wrapper so Chat GUI stays responsive and displays live step progress
    progress_updated: Signal = Signal(str)
    research_completed: Signal = Signal(dict)
    research_failed: Signal = Signal(str)

    def __init__(
        self,
        topic: str,
        max_iterations: int = 3,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.topic: str = topic
        self.max_iterations: int = max_iterations

    def run(self) -> None:
        try:
            result: Dict[str, Any] = deep_research_engine.run_research(
                topic=self.topic,
                max_iterations=self.max_iterations,
                on_progress=lambda msg: self.progress_updated.emit(msg),
            )
            if result.get("status") == "success":
                self.research_completed.emit(result)
            else:
                self.research_failed.emit(str(result.get("message", "Deep Research failed.")))
        except Exception as exc:
            logger.error(f"[DeepResearchWorker] Unhandled exception: {exc}", exc_info=True)
            self.research_failed.emit(str(exc))


# Global singleton Deep Research engine
deep_research_engine: DeepResearchEngine = DeepResearchEngine()
