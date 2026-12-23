from __future__ import annotations
import html as html_lib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal

from core.llm.attachments import save_chat_image_bytes
from core.llm.context_and_health import format_system_date_context
from core.dependencies import notify_missing_dependency
from core.logger import logger
from core.searxng import searxng_manager
from core.ui.settings.config_store import (
    get_configured_main_model,
    get_configured_slm_model,
    load_settings,
)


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


def _extract_candidate_images_from_html(
    raw_html: str,
    page_url: str,
    page_title: str = "",
    max_images: int = 4,
) -> List[Dict[str, str]]:
    # Extracts clean content image URLs (og:image, twitter:image, <img>) while skipping icons/trackers/SVGs
    if not raw_html:
        return []

    skip_tokens: Tuple[str, ...] = (
        "favicon",
        "logo",
        "icon",
        "sprite",
        "avatar",
        "badge",
        "pixel",
        "tracker",
        "analytics",
        "doubleclick",
        "adservice",
        "1x1",
        "spacer",
        "blank.gif",
        "emoji",
    )
    results: List[Dict[str, str]] = []
    seen: Set[str] = set()

    def _add_candidate(raw_src: str, alt_text: str, priority: int) -> None:
        src_clean: str = html_lib.unescape(str(raw_src or "").strip())
        if not src_clean or src_clean.lower().startswith(("data:", "javascript:", "blob:")):
            return
        abs_url: str = urllib.parse.urljoin(page_url, src_clean)
        if not abs_url.lower().startswith(("http://", "https://")):
            return
        parsed = urllib.parse.urlparse(abs_url)
        low_path: str = (parsed.path or "").lower()
        low_full: str = abs_url.lower()
        if low_path.endswith((".svg", ".ico", ".cur", ".bmp")):
            return
        if any(tok in low_full for tok in skip_tokens):
            return
        if abs_url in seen:
            return
        seen.add(abs_url)
        caption: str = html_lib.unescape(re.sub(r"\s+", " ", str(alt_text or ""))).strip()[:120]
        if not caption:
            caption = page_title[:100] or "Research image"
        results.append(
            {
                "url": abs_url,
                "caption": caption,
                "source_title": page_title[:100],
                "priority": str(priority),
            }
        )

    # 1) OpenGraph & Twitter preview images (highest signal)
    meta_patterns: List[str] = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image(?::src)?["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image(?::src)?["\']',
    ]
    for pat in meta_patterns:
        for match in re.finditer(pat, raw_html, flags=re.IGNORECASE):
            _add_candidate(match.group(1), page_title, priority=1)
            if len(results) >= max_images:
                return results

    # 2) Content <img> tags with src/data-src and non-tiny dimensions
    for img_tag in re.finditer(r"<img\b[^>]+>", raw_html, flags=re.IGNORECASE):
        tag_str: str = img_tag.group(0)
        src_m = re.search(r'(?:src|data-src|data-original)=["\']([^"\']+)["\']', tag_str, flags=re.IGNORECASE)
        if src_m is None:
            continue
        w_m = re.search(r'\bwidth=["\']?(\d+)', tag_str, flags=re.IGNORECASE)
        h_m = re.search(r'\bheight=["\']?(\d+)', tag_str, flags=re.IGNORECASE)
        if w_m and int(w_m.group(1)) < 140:
            continue
        if h_m and int(h_m.group(1)) < 100:
            continue
        alt_m = re.search(r'\balt=["\']([^"\']*)["\']', tag_str, flags=re.IGNORECASE)
        alt_val: str = alt_m.group(1) if alt_m is not None else ""
        _add_candidate(src_m.group(1), alt_val, priority=2)
        if len(results) >= max_images:
            break

    return results


def _detect_image_extension(raw_bytes: bytes, content_type: str = "", url: str = "") -> Optional[str]:
    # Validates raw bytes via magic headers and returns a safe image extension
    if len(raw_bytes) < 2048 or len(raw_bytes) > 8 * 1024 * 1024:
        return None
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
    low_path: str = urllib.parse.urlparse(url).path.lower()
    for ext in ("png", "jpg", "jpeg", "webp"):
        if low_path.endswith(f".{ext}"):
            return "jpg" if ext == "jpeg" else ext
    return None


def _download_research_image(url: str, timeout: float = 10.0) -> Optional[str]:
    # Downloads a relevant remote image locally into userdata/history/attachments and returns relative path
    clean_url: str = str(url or "").strip()
    if not clean_url.lower().startswith(("http://", "https://")):
        return None

    raw_bytes: bytes = b""
    content_type: str = ""
    try:
        from curl_cffi import requests as cffi_requests

        resp = cffi_requests.get(
            clean_url,
            impersonate="chrome",
            timeout=timeout,
            allow_redirects=True,
        )
        if int(getattr(resp, "status_code", 200)) >= 400:
            return None
        raw_bytes = bytes(getattr(resp, "content", b"") or b"")
        headers_obj = getattr(resp, "headers", {}) or {}
        content_type = str(headers_obj.get("content-type", "") or headers_obj.get("Content-Type", ""))
    except ImportError:
        try:
            req = urllib.request.Request(
                clean_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
                    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_bytes = resp.read(8 * 1024 * 1024)
                content_type = str(resp.headers.get("Content-Type", ""))
        except Exception as exc:
            logger.debug(f"[DeepResearch] Fallback image download failed for {clean_url}: {exc}")
            return None
    except Exception as exc:
        logger.debug(f"[DeepResearch] Image download failed for {clean_url}: {exc}")
        return None

    ext: Optional[str] = _detect_image_extension(raw_bytes, content_type=content_type, url=clean_url)
    if not ext:
        return None

    try:
        return save_chat_image_bytes(raw_bytes, ext=ext)
    except Exception as exc:
        logger.debug(f"[DeepResearch] Failed saving downloaded image from {clean_url}: {exc}")
        return None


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
        notify_missing_dependency("curl_cffi", feature_name="Webpage reader & Deep Research")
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
        notify_missing_dependency("trafilatura", feature_name="Webpage Markdown extraction")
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

    candidate_images: List[Dict[str, str]] = _extract_candidate_images_from_html(
        raw_html,
        page_url=clean_url,
        page_title=page_title,
        max_images=4,
    )

    elapsed_ms: float = (time.time() - start_ts) * 1000.0
    logger.debug(
        f"[DeepResearch] Extracted {len(extracted_md)} markdown chars and {len(candidate_images)} candidate image(s) "
        f"from {clean_url} in {elapsed_ms:.0f}ms (fetch={fetch_backend}, extractor={extractor_backend})"
    )
    return {
        "status": "success",
        "url": clean_url,
        "title": page_title,
        "fetch_backend": fetch_backend,
        "extractor_backend": extractor_backend,
        "truncated": truncated,
        "markdown": extracted_md,
        "images": candidate_images,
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


def _parse_planner_json(raw_text: str, fallback_topic: str, max_queries: int = 3) -> Tuple[bool, List[str], str]:
    # Extracts {"enough_info": bool, "queries": [...], "reasoning": "..."} from LLM Planner output
    cleaned: str = _strip_think_tags(raw_text)
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    candidate: str = fence_match.group(1).strip() if fence_match else cleaned
    obj_match = re.search(r"\{[\s\S]*\}", candidate)
    cap: int = max(1, min(6, int(max_queries or 3)))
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
                return enough, queries[:cap], reasoning
        except Exception as exc:
            logger.debug(f"[DeepResearch] Planner JSON parse fallback: {exc}")

    return False, [fallback_topic], "Fallback to primary topic search query."


class DeepResearchEngine:
    # Implements the 4-block iterative Deep Research architecture:
    # 1. LLM Planner / Evaluator ("Brain") -> 2. SearXNG Block -> 3. Read & Summarize Webpage Block -> 4. Final Report LLM
    def _resolve_config(
        self,
        settings: Dict[str, Any],
        max_iterations: Optional[int] = None,
        urls_per_round: Optional[int] = None,
    ) -> Dict[str, Any]:
        # Loads tunable Deep Research parameters from settings.json with safe clamping
        cfg_iters: int = int(
            max_iterations
            if max_iterations is not None
            else settings.get("deep_research_max_iterations", 3)
        )
        cfg_queries: int = int(settings.get("deep_research_queries_per_round", 3))
        cfg_search_results: int = int(settings.get("deep_research_search_results_per_query", 5))
        cfg_urls: int = int(
            urls_per_round
            if urls_per_round is not None
            else settings.get("deep_research_urls_per_round", 3)
        )
        cfg_page_chars: int = int(settings.get("deep_research_max_page_chars", DEFAULT_MAX_PAGE_CHARS))
        cfg_page_timeout: float = float(settings.get("deep_research_page_timeout_sec", 15))
        cfg_num_ctx: int = int(settings.get("deep_research_num_ctx", 8192))
        cfg_planner_temp: float = float(settings.get("deep_research_planner_temp", 0.1))
        cfg_report_temp: float = float(settings.get("deep_research_report_temp", 0.25))
        cfg_model_mode: str = str(settings.get("deep_research_model_mode", "main_llm")).strip().lower()
        if cfg_model_mode not in ("main_llm", "slm_for_summary", "slm_only"):
            cfg_model_mode = "main_llm"

        main_m: str = get_configured_main_model(settings)
        slm_m: str = get_configured_slm_model(settings)

        if cfg_model_mode == "slm_only" and slm_m:
            planner_model = slm_m
            summarizer_model = slm_m
            report_model = slm_m
        elif cfg_model_mode == "slm_for_summary" and slm_m:
            planner_model = slm_m
            summarizer_model = slm_m
            report_model = main_m or slm_m
        else:
            planner_model = main_m or slm_m
            summarizer_model = main_m or slm_m
            report_model = main_m or slm_m

        return {
            "max_iterations": max(1, min(8, cfg_iters)),
            "queries_per_round": max(1, min(6, cfg_queries)),
            "search_results_per_query": max(2, min(15, cfg_search_results)),
            "urls_per_round": max(1, min(8, cfg_urls)),
            "max_page_chars": max(1000, min(25000, cfg_page_chars)),
            "page_timeout_sec": max(5.0, min(60.0, cfg_page_timeout)),
            "num_ctx": max(2048, min(32768, cfg_num_ctx)),
            "planner_temp": max(0.0, min(1.0, cfg_planner_temp)),
            "report_temp": max(0.0, min(1.0, cfg_report_temp)),
            "model_mode": cfg_model_mode,
            "planner_model": planner_model,
            "summarizer_model": summarizer_model,
            "report_model": report_model,
        }

    def run_research(
        self,
        topic: str,
        max_iterations: Optional[int] = None,
        urls_per_round: Optional[int] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        is_aborted: Optional[Callable[[], bool]] = None,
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
        cfg: Dict[str, Any] = self._resolve_config(
            settings,
            max_iterations=max_iterations,
            urls_per_round=urls_per_round,
        )
        planner_model: str = cfg["planner_model"]
        summarizer_model: str = cfg["summarizer_model"]
        report_model: str = cfg["report_model"]
        if not report_model:
            return {
                "status": "error",
                "message": "No Ollama LLM or SLM model is configured. Configure a model in Settings first.",
            }

        date_ctx: str = format_system_date_context()
        clamped_iters: int = cfg["max_iterations"]
        clamped_queries: int = cfg["queries_per_round"]
        search_results_limit: int = cfg["search_results_per_query"]
        clamped_urls: int = cfg["urls_per_round"]
        max_page_chars: int = cfg["max_page_chars"]
        page_timeout: float = cfg["page_timeout_sec"]
        num_ctx: int = cfg["num_ctx"]
        planner_temp: float = cfg["planner_temp"]
        report_temp: float = cfg["report_temp"]
        start_ts: float = time.time()

        memory_notes: List[Dict[str, str]] = []
        candidate_images: List[Dict[str, str]] = []
        seen_image_urls: Set[str] = set()
        visited_urls: Set[str] = set()
        executed_queries: List[str] = []

        def _aborted() -> bool:
            return bool(is_aborted is not None and is_aborted())

        def _notify_progress(msg: str) -> None:
            logger.info(f"[DeepResearch] {msg}")
            if on_progress is not None:
                try:
                    on_progress(msg)
                except Exception as exc:
                    logger.debug(f"[DeepResearch] Progress callback error: {exc}")

        _notify_progress(
            f"Starting Deep Research on '{clean_topic[:70]}' "
            f"(model: {report_model}, rounds={clamped_iters}, urls/round={clamped_urls})..."
        )

        # Iterative Loop: Block 1 (Planner/Evaluator) <-> Block 2 (SearXNG) -> Block 3 (Read & Summarize)
        for iteration in range(1, clamped_iters + 1):
            if _aborted():
                return {"status": "error", "message": "Deep Research was cancelled."}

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
                        f"to the user's prompt. If more information is needed, generate 1 to {clamped_queries} focused web search queries "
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
                    planner_messages,
                    model_name=planner_model,
                    host=host,
                    port=port,
                    temperature=planner_temp,
                    num_ctx=num_ctx,
                )
            except Exception as exc:
                logger.error(f"[DeepResearch] Planner LLM failed on round {iteration}: {exc}", exc_info=True)
                if memory_notes:
                    break
                return {"status": "error", "message": f"Planner LLM failed: {exc}"}

            enough_info, planned_queries, reasoning = _parse_planner_json(
                planner_raw, clean_topic, max_queries=clamped_queries
            )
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
                if _aborted():
                    return {"status": "error", "message": "Deep Research was cancelled."}
                executed_queries.append(q_text)
                search_res: Dict[str, Any] = searxng_manager.search(q_text, max_results=search_results_limit)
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

            # Block 3: Read & Summarize Webpage Block — Scrapes top URLs & saves notes to memory
            _notify_progress(
                f"Step 3/4 · Reading & summarizing top {len(top_urls)} webpage(s) (Round {iteration}/{clamped_iters})..."
            )
            for url_idx, entry in enumerate(top_urls, start=1):
                if _aborted():
                    return {"status": "error", "message": "Deep Research was cancelled."}
                target_url: str = entry["url"]
                visited_urls.add(target_url)
                _notify_progress(
                    f"Step 3/4 · Scraping [{url_idx}/{len(top_urls)}] {entry['title'][:45]}..."
                )
                page_data: Dict[str, Any] = fetch_webpage_markdown(
                    target_url,
                    max_chars=max_page_chars,
                    timeout=page_timeout,
                )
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
                for img_meta in list(page_data.get("images", []) or []):
                    img_u: str = str(img_meta.get("url", "")).strip()
                    if img_u and img_u not in seen_image_urls and len(candidate_images) < 12:
                        seen_image_urls.add(img_u)
                        candidate_images.append(img_meta)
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
                        summarizer_messages,
                        model_name=summarizer_model,
                        host=host,
                        port=port,
                        temperature=planner_temp,
                        num_ctx=num_ctx,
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

        if _aborted():
            return {"status": "error", "message": "Deep Research was cancelled."}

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

        image_catalog_text: str = ""
        if candidate_images:
            img_lines: List[str] = []
            for img_idx, img_meta in enumerate(candidate_images[:8], start=1):
                img_lines.append(
                    f"{img_idx}. Caption: {img_meta.get('caption', 'Image')} | URL: {img_meta.get('url', '')}"
                )
            image_catalog_text = (
                "\n\nAvailable Candidate Images from Scraped Sources:\n"
                + "\n".join(img_lines)
                + "\nIf 1 to 3 of these images genuinely help illustrate the report, you may include them using "
                "standard Markdown `![Caption](EXACT_URL_FROM_LIST)`. Never invent image URLs."
            )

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
                    f"Collected Research Notes:\n{compiled_notes}"
                    f"{image_catalog_text}\n\n"
                    "Write the final Markdown research report now."
                ),
            },
        ]

        try:
            final_report_md: str = _call_local_ollama_chat(
                report_messages,
                model_name=report_model,
                host=host,
                port=port,
                temperature=report_temp,
                num_ctx=num_ctx,
            )
        except Exception as exc:
            logger.error(f"[DeepResearch] Final Report LLM failed: {exc}", exc_info=True)
            return {"status": "error", "message": f"Final Report synthesis failed: {exc}"}

        # Download selected/relevant research images locally so Chat UI renders clickable offline thumbnails
        chosen_image_urls: List[str] = []
        valid_cand_urls: Set[str] = {str(c.get("url", "")) for c in candidate_images}
        for md_img_match in re.finditer(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", final_report_md):
            found_u: str = md_img_match.group(1).strip()
            if found_u in valid_cand_urls and found_u not in chosen_image_urls:
                chosen_image_urls.append(found_u)

        if not chosen_image_urls and candidate_images:
            # Prefer high-priority og:image / primary article visuals when the model did not embed markdown images
            prioritized = sorted(candidate_images, key=lambda item: int(item.get("priority", "2")))
            for cand in prioritized[:3]:
                cand_u: str = str(cand.get("url", "")).strip()
                if cand_u and cand_u not in chosen_image_urls:
                    chosen_image_urls.append(cand_u)

        downloaded_image_paths: List[str] = []
        url_to_local_rel: Dict[str, str] = {}
        if chosen_image_urls:
            _notify_progress(f"Step 4/4 · Downloading {min(3, len(chosen_image_urls))} relevant research image(s)...")
            for img_url in chosen_image_urls[:4]:
                if len(downloaded_image_paths) >= 3:
                    break
                saved_rel: Optional[str] = _download_research_image(img_url, timeout=min(10.0, page_timeout))
                if saved_rel:
                    downloaded_image_paths.append(saved_rel)
                    url_to_local_rel[img_url] = saved_rel

        def _rewrite_or_drop_remote_img(match: re.Match[str]) -> str:
            alt_txt: str = match.group(1)
            raw_u: str = match.group(2).strip()
            local_rel: Optional[str] = url_to_local_rel.get(raw_u)
            if local_rel:
                return f"![{alt_txt}]({local_rel})"
            return ""

        from core.llm.mermaid_fixer import fix_mermaid_blocks

        cleaned_report_md: str = fix_mermaid_blocks(
            re.sub(
                r"!\[([^\]]*)\]\((https?://[^)\s]+)\)",
                _rewrite_or_drop_remote_img,
                final_report_md,
            ).strip()
        )

        elapsed_sec: float = round(time.time() - start_ts, 2)
        sources_list: List[Dict[str, str]] = [
            {"title": n["title"], "url": n["url"], "query": n["query"]} for n in memory_notes
        ]
        logger.info(
            f"[DeepResearch] Completed research for '{clean_topic[:60]}' in {elapsed_sec}s "
            f"(queries={len(executed_queries)}, notes={len(memory_notes)}, "
            f"images={len(downloaded_image_paths)}, report_chars={len(cleaned_report_md)})"
        )
        return {
            "status": "success",
            "topic": clean_topic,
            "model": report_model,
            "elapsed_seconds": elapsed_sec,
            "queries_executed": executed_queries,
            "sources": sources_list,
            "image_paths": downloaded_image_paths,
            "report_markdown": cleaned_report_md,
            "report": cleaned_report_md,
        }


class DeepResearchWorker(QThread):
    # Background QThread wrapper so Chat GUI stays responsive and displays live step progress
    progress_updated: Signal = Signal(str)
    research_completed: Signal = Signal(dict)
    research_failed: Signal = Signal(str)

    def __init__(
        self,
        topic: str,
        max_iterations: Optional[int] = None,
        urls_per_round: Optional[int] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.topic: str = topic
        self.max_iterations: Optional[int] = max_iterations
        self.urls_per_round: Optional[int] = urls_per_round
        self._abort_requested: bool = False

    def abort(self) -> None:
        self._abort_requested = True

    def run(self) -> None:
        try:
            result: Dict[str, Any] = deep_research_engine.run_research(
                topic=self.topic,
                max_iterations=self.max_iterations,
                urls_per_round=self.urls_per_round,
                on_progress=lambda msg: self.progress_updated.emit(msg),
                is_aborted=lambda: self._abort_requested,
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
