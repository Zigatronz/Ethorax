from __future__ import annotations
import json
import re
import urllib.request
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from core.logger import logger
from core.settings import (
    get_configured_slm_model,
    get_ollama_base_url,
)


# Base Ethorax root directory
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

# Storage directory for individual long-term memory JSON files
MEMORY_DIR: Path = BASE_DIR / "userdata" / "memory"

# Strict Tier 1 summary maximum character length
MAX_SUMMARY_LENGTH: int = 100

# Default top-K candidates forwarded to SLM relevance router
DEFAULT_PREFILTER_LIMIT: int = 15

def _load_memory_stopwords() -> Set[str]:
    # Loads English stopwords from the stop-words package with safe missing-dependency fallback
    try:
        from stop_words import get_stop_words

        return set(get_stop_words("english"))
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("stop-words", "Memory search stopword filtering")
        return set()


# Common English stopwords filtered during normalized memory search
MEMORY_STOPWORDS: Set[str] = _load_memory_stopwords()


def _now_iso() -> str:
    # Returns local ISO-8601 timestamp with second precision
    return datetime.now().isoformat(timespec="seconds")


def _clean_summary(raw_summary: str) -> str:
    # Normalizes whitespace and enforces the strict 100-character Tier 1 summary ceiling
    compact: str = re.sub(r"\s+", " ", str(raw_summary or "").strip())
    if len(compact) <= MAX_SUMMARY_LENGTH:
        return compact
    return compact[: MAX_SUMMARY_LENGTH - 3].rstrip() + "..."


def _normalize_tags(raw_tags: Any) -> List[str]:
    # Normalizes tags into a deduplicated list of lowercase strings
    if raw_tags is None:
        return []
    if isinstance(raw_tags, str):
        items: List[str] = [part.strip() for part in raw_tags.split(",")]
    elif isinstance(raw_tags, (list, tuple, set)):
        items = [str(part).strip() for part in raw_tags]
    else:
        items = [str(raw_tags).strip()]

    cleaned: List[str] = []
    seen: Set[str] = set()
    for tag in items:
        low: str = re.sub(r"\s+", "_", tag.lower()).strip("_")
        if low and low not in seen:
            seen.add(low)
            cleaned.append(low)
    return cleaned


def _tokenize_text(text: str) -> List[str]:
    # Extracts lowercase alphanumeric tokens from arbitrary text
    return re.findall(r"\w+", str(text or "").lower())


def _extract_query_tokens(query: str) -> List[str]:
    # Tokenizes a search query and removes stopwords/1-char noise with safe fallback
    raw_tokens: List[str] = _tokenize_text(query)
    if not raw_tokens:
        return []

    filtered: List[str] = [
        tok
        for tok in raw_tokens
        if len(tok) > 1 and tok not in MEMORY_STOPWORDS
    ]
    if filtered:
        # Preserve order while deduplicating query tokens
        deduped: List[str] = []
        seen: Set[str] = set()
        for tok in filtered:
            if tok not in seen:
                seen.add(tok)
                deduped.append(tok)
        return deduped

    fallback: List[str] = []
    seen_fb: Set[str] = set()
    for tok in raw_tokens:
        if tok not in seen_fb:
            seen_fb.add(tok)
            fallback.append(tok)
    return fallback


def _stem_token(tok: str) -> str:
    # Performs lightweight plural/suffix normalization for deterministic token matching
    if len(tok) <= 3:
        return tok
    if tok.endswith("ies") and len(tok) > 4:
        return tok[:-3] + "y"
    if tok.endswith("es") and len(tok) > 4:
        return tok[:-2]
    if tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    if tok.endswith("ing") and len(tok) > 5:
        return tok[:-3]
    if tok.endswith("ed") and len(tok) > 4:
        return tok[:-2]
    return tok


def _token_matches_corpus(q_tok: str, corpus_tokens: Set[str]) -> bool:
    # Matches exact tokens, plural/suffix stems, or clean prefixes
    if q_tok in corpus_tokens:
        return True
    q_stem: str = _stem_token(q_tok)
    if q_stem in corpus_tokens:
        return True
    for c_tok in corpus_tokens:
        if _stem_token(c_tok) == q_stem:
            return True
        if len(q_tok) >= 4 and c_tok.startswith(q_tok):
            return True
        if len(c_tok) >= 4 and q_tok.startswith(c_tok):
            return True
    return False


def _summary_similarity(summary_a: str, summary_b: str) -> float:
    # Computes hybrid token Jaccard + sequence similarity between two Tier 1 summaries
    a_clean: str = str(summary_a or "").strip().lower()
    b_clean: str = str(summary_b or "").strip().lower()
    if not a_clean or not b_clean:
        return 0.0
    if a_clean == b_clean:
        return 1.0

    seq_ratio: float = SequenceMatcher(None, a_clean, b_clean).ratio()
    toks_a: Set[str] = {_stem_token(t) for t in _extract_query_tokens(a_clean)}
    toks_b: Set[str] = {_stem_token(t) for t in _extract_query_tokens(b_clean)}
    if not toks_a or not toks_b:
        return seq_ratio

    inter: int = len(toks_a & toks_b)
    union: int = len(toks_a | toks_b)
    jaccard: float = float(inter) / float(union) if union > 0 else 0.0
    return max(seq_ratio, jaccard)


def _atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> None:
    # Atomically writes JSON payload to disk using a sibling temp file + replace
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path = target_path.with_suffix(target_path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=4, ensure_ascii=False)
    tmp_path.replace(target_path)


def _ollama_slm_json_call(
    system_prompt: str,
    user_prompt: str,
    timeout_sec: int = 15,
    temperature: float = 0.05,
) -> Tuple[bool, str]:
    # Calls the configured local Ollama SLM endpoint without streaming for low-token routing/consolidation
    slm_model: str = get_configured_slm_model()
    if not slm_model:
        return False, "SLM model is not configured."

    base_url: str = get_ollama_base_url()
    payload: Dict[str, Any] = {
        "model": slm_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "keep_alive": "10m",
        "options": {
            "temperature": temperature,
            "num_ctx": 4096,
            "num_predict": 512,
        },
    }
    req = urllib.request.Request(
        f"{base_url}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
        content: str = str(raw.get("message", {}).get("content", "")).strip()
        # Strip reasoning tags if the SLM emits them
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
        return True, content
    except Exception as exc:
        logger.debug(f"[MemoryEngine] SLM request failed ({slm_model}): {exc}")
        return False, str(exc)


def _extract_json_block(raw_text: str) -> Any:
    # Extracts the first valid JSON array or object from an LLM/SLM response string
    text: str = str(raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fenced:
        candidate = fenced.group(1).strip()
        try:
            return json.loads(candidate)
        except Exception:
            text = candidate

    try:
        return json.loads(text)
    except Exception:
        pass_found: Optional[Any] = None

    for open_ch, close_ch in (("[", "]"), ("{", "}")):
        start_idx: int = text.find(open_ch)
        end_idx: int = text.rfind(close_ch)
        if start_idx != -1 and end_idx > start_idx:
            snippet: str = text[start_idx : end_idx + 1]
            try:
                pass_found = json.loads(snippet)
                return pass_found
            except Exception:
                continue
    return None
