from __future__ import annotations
import json
import re
import threading
import urllib.request
import uuid
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from core.logger import logger
from core.settings import (
    get_configured_slm_model,
    get_ollama_base_url,
)


# Base Ethorax root directory
BASE_DIR: Path = Path(__file__).resolve().parent.parent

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
    timeout_sec: int = 35,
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


class _MemoryOptimizeRunnable(QRunnable):
    # Background worker running memory consolidation off the Qt UI thread
    def __init__(self, engine: "MemoryEngine") -> None:
        super().__init__()
        self._engine = engine

    def run(self) -> None:
        try:
            result: Dict[str, Any] = self._engine.optimize_memories()
            self._engine.optimization_finished.emit(result)
        except Exception as exc:
            logger.error(f"[MemoryEngine] Async optimization failed: {exc}")
            self._engine.optimization_finished.emit(
                {
                    "status": "error",
                    "message": str(exc),
                    "merged_count": 0,
                    "deleted_count": 0,
                }
            )


class MemoryEngine(QObject):
    # Emitted whenever any memory is created, updated, deleted, or consolidated
    memories_changed: Signal = Signal()

    # Emitted when a background optimization pass finishes with a summary dictionary
    optimization_finished: Signal = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        self._lock: threading.RLock = threading.RLock()
        self._index: Dict[str, Dict[str, Any]] = {}
        self._started: bool = False
        self._optimizing: bool = False

    def start(self) -> None:
        # Initializes userdata/memory/ and loads the lightweight Tier 1 index into RAM
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        self.reload_index()
        self._started = True
        logger.info(
            f"[MemoryEngine] Started with {len(self._index)} indexed Tier-1 memories in RAM."
        )

    def reload_index(self) -> int:
        # Scans userdata/memory/*.json and builds the lightweight RAM-only Tier 1 index
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        new_index: Dict[str, Dict[str, Any]] = {}
        for file_path in sorted(MEMORY_DIR.glob("*.json")):
            try:
                with open(file_path, "r", encoding="utf-8") as fh:
                    data: Dict[str, Any] = json.load(fh)
                mem_id: str = str(data.get("id", file_path.stem)).strip() or file_path.stem
                summary: str = _clean_summary(str(data.get("summary", "")))
                if not summary:
                    continue
                new_index[mem_id] = {
                    "id": mem_id,
                    "summary": summary,
                    "tags": _normalize_tags(data.get("tags", [])),
                    "created_at": str(data.get("created_at", "")),
                    "updated_at": str(data.get("updated_at", "")),
                    "last_accessed": str(data.get("last_accessed", "")),
                    "access_count": int(data.get("access_count", 0) or 0),
                }
            except Exception as exc:
                logger.warning(f"[MemoryEngine] Failed reading memory file {file_path.name}: {exc}")

        with self._lock:
            self._index = new_index
            return len(self._index)

    def _memory_path(self, memory_id: str) -> Path:
        safe_id: str = re.sub(r"[^a-zA-Z0-9_-]", "", str(memory_id or "").strip())
        return MEMORY_DIR / f"{safe_id}.json"

    def _read_full_memory_unlocked(self, memory_id: str) -> Optional[Dict[str, Any]]:
        path: Path = self._memory_path(memory_id)
        if not path.is_file():
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data: Dict[str, Any] = json.load(fh)
            if isinstance(data, dict):
                return data
        except Exception as exc:
            logger.warning(f"[MemoryEngine] Could not load Tier-2 body for {memory_id}: {exc}")
        return None

    def get_memory(self, memory_id: str) -> Optional[Dict[str, Any]]:
        # Loads a complete Tier 1 + Tier 2 memory entry by ID
        with self._lock:
            return self._read_full_memory_unlocked(memory_id)

    def list_index(self) -> List[Dict[str, Any]]:
        # Returns all Tier 1 index records sorted by recency (updated_at descending)
        with self._lock:
            items: List[Dict[str, Any]] = [dict(v) for v in self._index.values()]
        items.sort(key=lambda item: str(item.get("updated_at", "")), reverse=True)
        return items

    def list_all_memories(self) -> List[Dict[str, Any]]:
        # Loads all full memory records for Settings UI browsing or optimization
        with self._lock:
            ids: List[str] = list(self._index.keys())
        records: List[Dict[str, Any]] = []
        for mem_id in ids:
            rec: Optional[Dict[str, Any]] = self.get_memory(mem_id)
            if rec is not None:
                records.append(rec)
        records.sort(key=lambda item: str(item.get("updated_at", "")), reverse=True)
        return records

    def save_memory(
        self,
        summary: str,
        content: str,
        tags: Optional[List[str]] = None,
        allow_auto_merge: bool = True,
    ) -> Dict[str, Any]:
        # Saves a new memory or auto-merges into a highly similar existing Tier 1 entry
        clean_sum: str = _clean_summary(summary)
        clean_body: str = str(content or "").strip()
        clean_tags: List[str] = _normalize_tags(tags)

        if not clean_sum:
            return {"status": "error", "message": "Memory summary cannot be empty."}
        if not clean_body:
            clean_body = clean_sum

        now_str: str = _now_iso()
        merged_target_id: Optional[str] = None

        with self._lock:
            if allow_auto_merge and self._index:
                best_id: Optional[str] = None
                best_sim: float = 0.0
                for existing_id, meta in self._index.items():
                    sim: float = _summary_similarity(clean_sum, str(meta.get("summary", "")))
                    if sim > best_sim:
                        best_sim = sim
                        best_id = existing_id
                if best_id is not None and best_sim >= 0.72:
                    merged_target_id = best_id

            if merged_target_id is not None:
                existing_full: Optional[Dict[str, Any]] = self._read_full_memory_unlocked(
                    merged_target_id
                )
                if existing_full is not None:
                    existing_body: str = str(existing_full.get("content", "")).strip()
                    if clean_body.lower() in existing_body.lower():
                        combined_body: str = existing_body
                    elif existing_body.lower() in clean_body.lower():
                        combined_body = clean_body
                    else:
                        combined_body = f"{existing_body}\n{clean_body}".strip()

                    merged_tags: List[str] = _normalize_tags(
                        list(existing_full.get("tags", [])) + clean_tags
                    )
                    updated_record: Dict[str, Any] = {
                        "id": merged_target_id,
                        "summary": clean_sum,
                        "content": combined_body,
                        "tags": merged_tags,
                        "created_at": str(existing_full.get("created_at", now_str)),
                        "updated_at": now_str,
                        "last_accessed": str(existing_full.get("last_accessed", now_str)),
                        "access_count": int(existing_full.get("access_count", 0) or 0),
                    }
                    _atomic_write_json(self._memory_path(merged_target_id), updated_record)
                    self._index[merged_target_id] = {
                        "id": merged_target_id,
                        "summary": updated_record["summary"],
                        "tags": updated_record["tags"],
                        "created_at": updated_record["created_at"],
                        "updated_at": updated_record["updated_at"],
                        "last_accessed": updated_record["last_accessed"],
                        "access_count": updated_record["access_count"],
                    }
                    logger.info(
                        f"[MemoryEngine] Smart-merged memory into '{merged_target_id}': {clean_sum}"
                    )
                    self.memories_changed.emit()
                    return {
                        "status": "success",
                        "action": "merged",
                        "memory": updated_record,
                    }

            mem_id: str = f"mem_{uuid.uuid4().hex[:8]}"
            record: Dict[str, Any] = {
                "id": mem_id,
                "summary": clean_sum,
                "content": clean_body,
                "tags": clean_tags,
                "created_at": now_str,
                "updated_at": now_str,
                "last_accessed": now_str,
                "access_count": 0,
            }
            _atomic_write_json(self._memory_path(mem_id), record)
            self._index[mem_id] = {
                "id": mem_id,
                "summary": clean_sum,
                "tags": clean_tags,
                "created_at": now_str,
                "updated_at": now_str,
                "last_accessed": now_str,
                "access_count": 0,
            }

        logger.info(f"[MemoryEngine] Saved new memory '{mem_id}': {clean_sum}")
        self.memories_changed.emit()
        return {
            "status": "success",
            "action": "created",
            "memory": record,
        }

    def update_memory(
        self,
        memory_id: str,
        summary: Optional[str] = None,
        content: Optional[str] = None,
        tags: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        # Updates an existing memory entry atomically and refreshes the RAM Tier 1 index
        clean_id: str = str(memory_id or "").strip()
        if not clean_id:
            return {"status": "error", "message": "memory_id is required."}

        with self._lock:
            existing: Optional[Dict[str, Any]] = self._read_full_memory_unlocked(clean_id)
            if existing is None:
                return {"status": "error", "message": f"Memory '{clean_id}' not found."}

            new_summary: str = (
                _clean_summary(summary)
                if summary is not None and str(summary).strip()
                else _clean_summary(str(existing.get("summary", "")))
            )
            new_content: str = (
                str(content).strip()
                if content is not None and str(content).strip()
                else str(existing.get("content", "")).strip()
            )
            new_tags: List[str] = (
                _normalize_tags(tags)
                if tags is not None
                else _normalize_tags(existing.get("tags", []))
            )
            now_str: str = _now_iso()

            updated: Dict[str, Any] = {
                "id": clean_id,
                "summary": new_summary,
                "content": new_content,
                "tags": new_tags,
                "created_at": str(existing.get("created_at", now_str)),
                "updated_at": now_str,
                "last_accessed": str(existing.get("last_accessed", now_str)),
                "access_count": int(existing.get("access_count", 0) or 0),
            }
            _atomic_write_json(self._memory_path(clean_id), updated)
            self._index[clean_id] = {
                "id": clean_id,
                "summary": new_summary,
                "tags": new_tags,
                "created_at": updated["created_at"],
                "updated_at": now_str,
                "last_accessed": updated["last_accessed"],
                "access_count": updated["access_count"],
            }

        logger.info(f"[MemoryEngine] Updated memory '{clean_id}': {new_summary}")
        self.memories_changed.emit()
        return {
            "status": "success",
            "memory": updated,
        }

    def delete_memory(self, memory_id: str) -> Dict[str, Any]:
        # Deletes a memory file from disk and evicts it from the Tier 1 RAM index
        clean_id: str = str(memory_id or "").strip()
        if not clean_id:
            return {"status": "error", "message": "memory_id is required."}

        with self._lock:
            path: Path = self._memory_path(clean_id)
            existed: bool = clean_id in self._index or path.is_file()
            if not existed:
                return {"status": "error", "message": f"Memory '{clean_id}' not found."}
            self._index.pop(clean_id, None)
            if path.is_file():
                try:
                    path.unlink()
                except Exception as exc:
                    return {"status": "error", "message": f"Failed deleting memory file: {exc}"}

        logger.info(f"[MemoryEngine] Deleted memory '{clean_id}'.")
        self.memories_changed.emit()
        return {
            "status": "success",
            "deleted_id": clean_id,
        }

    def _score_entry(
        self,
        query_tokens: List[str],
        tier1_text: str,
        tier2_text: Optional[str] = None,
    ) -> Tuple[bool, float, float]:
        # Computes (full_match, weighted_score, coverage) with 2x weight for Tier 1 over Tier 2
        if not query_tokens:
            return False, 0.0, 0.0

        t1_tokens: Set[str] = set(_tokenize_text(tier1_text))
        t2_tokens: Set[str] = set(_tokenize_text(tier2_text)) if tier2_text else set()

        matched_tokens: int = 0
        weighted_score: float = 0.0
        for q_tok in query_tokens:
            hit_t1: bool = _token_matches_corpus(q_tok, t1_tokens)
            hit_t2: bool = bool(t2_tokens) and _token_matches_corpus(q_tok, t2_tokens)
            if hit_t1 or hit_t2:
                matched_tokens += 1
            if hit_t1:
                weighted_score += 2.0
            if hit_t2:
                weighted_score += 1.0

        total: int = len(query_tokens)
        coverage: float = float(matched_tokens) / float(total) if total > 0 else 0.0
        full_match: bool = matched_tokens == total and total > 0
        return full_match, weighted_score, coverage

    def prefilter_candidates(
        self,
        query: str,
        limit: int = DEFAULT_PREFILTER_LIMIT,
    ) -> List[Dict[str, Any]]:
        # Zero-disk-I/O Tier 1 pre-filter narrowing RAM summaries down to top K candidates
        query_tokens: List[str] = _extract_query_tokens(query)
        with self._lock:
            index_snapshot: List[Dict[str, Any]] = [dict(v) for v in self._index.values()]

        if not index_snapshot:
            return []

        if not query_tokens:
            if len(index_snapshot) <= limit:
                index_snapshot.sort(
                    key=lambda item: str(item.get("updated_at", "")),
                    reverse=True,
                )
                return index_snapshot
            return []

        min_coverage: float = 0.50 if len(query_tokens) >= 3 else 0.01
        scored: List[Tuple[bool, float, str, Dict[str, Any]]] = []

        for meta in index_snapshot:
            t1_text: str = f"{meta.get('summary', '')} {' '.join(meta.get('tags', []))}"
            full_match, score, coverage = self._score_entry(query_tokens, t1_text, None)
            if score > 0.0 and coverage >= min_coverage:
                scored.append((full_match, score, str(meta.get("updated_at", "")), meta))

        scored.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
        selected: List[Dict[str, Any]] = [row[3] for row in scored[: max(1, int(limit))]]

        # Fallback: when total memory store is small and keyword filter had 0 hits, expose compact summaries to SLM
        if not selected and len(index_snapshot) <= limit:
            index_snapshot.sort(
                key=lambda item: str(item.get("updated_at", "")),
                reverse=True,
            )
            return index_snapshot

        return selected

    def search_memory(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        # Deterministic two-tier weighted multi-word search across summary, tags, and content
        clean_query: str = str(query or "").strip()
        max_results: int = max(1, min(50, int(limit or 5)))

        if not clean_query:
            return self.list_all_memories()[:max_results]

        query_tokens: List[str] = _extract_query_tokens(clean_query)
        if not query_tokens:
            return []

        min_coverage: float = 0.50 if len(query_tokens) >= 3 else 0.01
        records: List[Dict[str, Any]] = self.list_all_memories()
        ranked: List[Tuple[bool, float, str, Dict[str, Any]]] = []

        for rec in records:
            t1_text: str = f"{rec.get('summary', '')} {' '.join(rec.get('tags', []))}"
            t2_text: str = str(rec.get("content", ""))
            full_match, score, coverage = self._score_entry(query_tokens, t1_text, t2_text)
            if score > 0.0 and coverage >= min_coverage:
                enriched: Dict[str, Any] = dict(rec)
                enriched["_match_score"] = round(score, 2)
                enriched["_coverage"] = round(coverage, 2)
                ranked.append((full_match, score, str(rec.get("updated_at", "")), enriched))

        ranked.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
        top_hits: List[Dict[str, Any]] = [row[3] for row in ranked[:max_results]]
        logger.debug(
            f"[MemoryEngine] search_memory('{clean_query}') matched {len(ranked)} entries, returning top {len(top_hits)}."
        )
        return top_hits

    def _record_access(self, memory_ids: List[str]) -> None:
        # Updates last_accessed and access_count in RAM and persists quietly to disk
        if not memory_ids:
            return
        now_str: str = _now_iso()
        with self._lock:
            for mem_id in memory_ids:
                meta: Optional[Dict[str, Any]] = self._index.get(mem_id)
                if meta is None:
                    continue
                meta["last_accessed"] = now_str
                meta["access_count"] = int(meta.get("access_count", 0) or 0) + 1
                full_rec: Optional[Dict[str, Any]] = self._read_full_memory_unlocked(mem_id)
                if full_rec is not None:
                    full_rec["last_accessed"] = now_str
                    full_rec["access_count"] = meta["access_count"]
                    try:
                        _atomic_write_json(self._memory_path(mem_id), full_rec)
                    except Exception as exc:
                        logger.debug(f"[MemoryEngine] Failed persisting access bump for {mem_id}: {exc}")

    def select_relevant_memories_for_prompt(
        self,
        user_message: str,
        prefilter_limit: int = DEFAULT_PREFILTER_LIMIT,
        max_inject: int = 5,
    ) -> List[Dict[str, Any]]:
        # Two-tier recall pipeline: Tier 1 pre-filter -> fast SLM ID picker -> Tier 2 disk load
        clean_msg: str = str(user_message or "").strip()
        if not clean_msg:
            return []

        candidates: List[Dict[str, Any]] = self.prefilter_candidates(
            clean_msg,
            limit=prefilter_limit,
        )
        if not candidates:
            return []

        valid_ids: Set[str] = {str(c["id"]) for c in candidates}
        compact_lines: List[str] = [
            f"{c['id']}: {c['summary']}" for c in candidates
        ]
        sys_prompt: str = (
            "You are a fast memory relevance selector. "
            "Given a user message and a list of saved memory summaries (id: summary), "
            "return ONLY a JSON array of the memory IDs that are genuinely helpful for answering this message. "
            "Return [] if none are relevant. Never explain or add extra text."
        )
        usr_prompt: str = (
            f"User message:\n{clean_msg}\n\n"
            f"Candidate memories:\n" + "\n".join(compact_lines) + "\n\n"
            "Return JSON array of relevant IDs:"
        )

        selected_ids: List[str] = []
        ok, raw_resp = _ollama_slm_json_call(sys_prompt, usr_prompt, timeout_sec=12, temperature=0.0)
        if ok and raw_resp:
            parsed: Any = _extract_json_block(raw_resp)
            if isinstance(parsed, list):
                for item in parsed:
                    mid: str = str(item).strip()
                    if mid in valid_ids and mid not in selected_ids:
                        selected_ids.append(mid)
            elif isinstance(parsed, dict):
                maybe_list = parsed.get("ids") or parsed.get("memory_ids") or []
                if isinstance(maybe_list, list):
                    for item in maybe_list:
                        mid = str(item).strip()
                        if mid in valid_ids and mid not in selected_ids:
                            selected_ids.append(mid)
        else:
            # Deterministic fallback if SLM is offline: inject only strong direct keyword hits
            fallback_hits: List[Dict[str, Any]] = self.search_memory(clean_msg, limit=2)
            for rec in fallback_hits:
                if float(rec.get("_coverage", 0.0)) >= 0.75:
                    selected_ids.append(str(rec["id"]))

        selected_ids = selected_ids[:max_inject]
        if not selected_ids:
            logger.debug(
                f"[MemoryEngine] Tier-1 scanned {len(candidates)} summaries -> 0 selected (0 Tier-2 tokens injected)."
            )
            return []

        loaded: List[Dict[str, Any]] = []
        for mid in selected_ids:
            rec = self.get_memory(mid)
            if rec is not None:
                loaded.append(rec)

        if loaded:
            self._record_access([str(r["id"]) for r in loaded])
            total_indexed: int = len(self._index)
            logger.info(
                f"[MemoryEngine] Recall hit: injected {len(loaded)}/{total_indexed} memories "
                f"(pre-filtered {len(candidates)} Tier-1 summaries)."
            )
        return loaded

    def build_memory_context_for_prompt(self, user_message: str) -> str:
        # Formats targeted Tier 2 memories inside a clean <user_memory> block for system injection
        selected: List[Dict[str, Any]] = self.select_relevant_memories_for_prompt(user_message)
        if not selected:
            return ""

        lines: List[str] = ["<user_memory>"]
        for rec in selected:
            mem_id: str = str(rec.get("id", ""))
            summary: str = str(rec.get("summary", ""))
            body: str = str(rec.get("content", ""))
            tags_str: str = ", ".join(rec.get("tags", []))
            tag_suffix: str = f" [tags: {tags_str}]" if tags_str else ""
            lines.append(f"- ({mem_id}) {summary}{tag_suffix}: {body}")
        lines.append("</user_memory>")
        return "\n".join(lines)

    def _group_related_memories(
        self,
        records: List[Dict[str, Any]],
    ) -> List[List[Dict[str, Any]]]:
        # Groups memories with overlapping tags or high Tier 1 summary similarity for consolidation
        n: int = len(records)
        visited: List[bool] = [False] * n
        groups: List[List[Dict[str, Any]]] = []

        for i in range(n):
            if visited[i]:
                continue
            cluster: List[Dict[str, Any]] = [records[i]]
            visited[i] = True
            queue: List[int] = [i]

            while queue:
                cur_idx: int = queue.pop(0)
                cur = records[cur_idx]
                cur_tags: Set[str] = set(cur.get("tags", []))
                cur_sum: str = str(cur.get("summary", ""))

                for j in range(n):
                    if visited[j]:
                        continue
                    other = records[j]
                    other_tags: Set[str] = set(other.get("tags", []))
                    other_sum: str = str(other.get("summary", ""))

                    shared_tag: bool = bool(cur_tags & other_tags)
                    sim: float = _summary_similarity(cur_sum, other_sum)
                    if shared_tag or sim >= 0.55:
                        visited[j] = True
                        cluster.append(other)
                        queue.append(j)
            groups.append(cluster)

        return groups

    def optimize_memories(self) -> Dict[str, Any]:
        # Consolidates duplicate/fragmented memories via local deduplication + SLM consolidation pass
        with self._lock:
            if self._optimizing:
                return {
                    "status": "skipped",
                    "message": "Memory optimization is already running.",
                    "merged_count": 0,
                    "deleted_count": 0,
                }
            self._optimizing = True

        try:
            records: List[Dict[str, Any]] = self.list_all_memories()
            initial_count: int = len(records)
            if initial_count <= 1:
                return {
                    "status": "success",
                    "message": f"Memory store already compact ({initial_count} entry).",
                    "initial_count": initial_count,
                    "final_count": initial_count,
                    "merged_count": 0,
                    "deleted_count": 0,
                }

            groups: List[List[Dict[str, Any]]] = self._group_related_memories(records)
            merged_count: int = 0
            deleted_count: int = 0

            for cluster in groups:
                if len(cluster) < 2:
                    continue

                # Sort newest first so the SLM sees freshest facts clearly
                cluster.sort(key=lambda r: str(r.get("updated_at", "")), reverse=True)
                cluster_ids: List[str] = [str(r["id"]) for r in cluster]

                sys_prompt: str = (
                    "You are Ethorax's Memory Consolidator. "
                    "Given a JSON list of related user memory entries, combine fragmented or duplicate facts "
                    "on the same topic into clean, self-contained third-person memories. "
                    "Resolve contradictions by keeping the entry with the newer 'updated_at' timestamp. "
                    "Drop redundant or expired trivial notes. "
                    "Keep every 'summary' strictly under 100 characters. "
                    "Return ONLY a JSON array of consolidated objects with keys: "
                    "{\"summary\": str, \"content\": str, \"tags\": [str]}."
                )
                usr_prompt: str = json.dumps(cluster, indent=2, ensure_ascii=False)
                ok, raw_resp = _ollama_slm_json_call(
                    sys_prompt,
                    usr_prompt,
                    timeout_sec=45,
                    temperature=0.1,
                )

                consolidated_items: Optional[List[Dict[str, Any]]] = None
                if ok and raw_resp:
                    parsed: Any = _extract_json_block(raw_resp)
                    if isinstance(parsed, list):
                        valid_parsed: List[Dict[str, Any]] = [
                            item
                            for item in parsed
                            if isinstance(item, dict)
                            and str(item.get("summary", "")).strip()
                            and str(item.get("content", "")).strip()
                        ]
                        if valid_parsed and len(valid_parsed) <= len(cluster):
                            consolidated_items = valid_parsed

                if consolidated_items is None:
                    # Deterministic exact/near-duplicate fallback if SLM is unreachable
                    kept_fallback: List[Dict[str, Any]] = []
                    for entry in cluster:
                        dup_match: Optional[Dict[str, Any]] = None
                        for kept in kept_fallback:
                            if (
                                _summary_similarity(
                                    str(entry.get("summary", "")),
                                    str(kept.get("summary", "")),
                                )
                                >= 0.80
                            ):
                                dup_match = kept
                                break
                        if dup_match is not None:
                            merged_tags = _normalize_tags(
                                list(dup_match.get("tags", [])) + list(entry.get("tags", []))
                            )
                            dup_match["tags"] = merged_tags
                            if (
                                str(entry.get("content", "")).strip().lower()
                                not in str(dup_match.get("content", "")).lower()
                            ):
                                dup_match["content"] = (
                                    f"{dup_match['content']}\n{entry['content']}"
                                ).strip()
                        else:
                            kept_fallback.append(
                                {
                                    "summary": _clean_summary(str(entry.get("summary", ""))),
                                    "content": str(entry.get("content", "")).strip(),
                                    "tags": _normalize_tags(entry.get("tags", [])),
                                }
                            )
                    if len(kept_fallback) < len(cluster):
                        consolidated_items = kept_fallback

                if consolidated_items is None or len(consolidated_items) >= len(cluster):
                    continue

                # Preserve primary IDs for merged outputs and atomically delete superseded entries
                now_str: str = _now_iso()
                with self._lock:
                    for idx, new_item in enumerate(consolidated_items):
                        reuse_id: str = cluster_ids[idx]
                        orig: Dict[str, Any] = cluster[idx]
                        new_rec: Dict[str, Any] = {
                            "id": reuse_id,
                            "summary": _clean_summary(str(new_item.get("summary", ""))),
                            "content": str(new_item.get("content", "")).strip(),
                            "tags": _normalize_tags(new_item.get("tags", [])),
                            "created_at": str(orig.get("created_at", now_str)),
                            "updated_at": now_str,
                            "last_accessed": str(orig.get("last_accessed", now_str)),
                            "access_count": int(orig.get("access_count", 0) or 0),
                        }
                        _atomic_write_json(self._memory_path(reuse_id), new_rec)
                        self._index[reuse_id] = {
                            "id": reuse_id,
                            "summary": new_rec["summary"],
                            "tags": new_rec["tags"],
                            "created_at": new_rec["created_at"],
                            "updated_at": now_str,
                            "last_accessed": new_rec["last_accessed"],
                            "access_count": new_rec["access_count"],
                        }
                        merged_count += 1

                    for stale_id in cluster_ids[len(consolidated_items) :]:
                        self._index.pop(stale_id, None)
                        stale_path: Path = self._memory_path(stale_id)
                        if stale_path.is_file():
                            try:
                                stale_path.unlink()
                                deleted_count += 1
                            except Exception as exc:
                                logger.warning(
                                    f"[MemoryEngine] Could not remove superseded file {stale_id}: {exc}"
                                )

            final_count: int = len(self._index)
            summary_msg: str = (
                f"Memory optimization complete: {initial_count} -> {final_count} memories "
                f"({merged_count} updated/merged, {deleted_count} duplicates removed)."
            )
            logger.info(f"[MemoryEngine] {summary_msg}")
            self.memories_changed.emit()
            return {
                "status": "success",
                "message": summary_msg,
                "initial_count": initial_count,
                "final_count": final_count,
                "merged_count": merged_count,
                "deleted_count": deleted_count,
            }
        finally:
            with self._lock:
                self._optimizing = False

    def optimize_memories_async(self) -> bool:
        # Triggers memory consolidation off the Qt UI thread using QThreadPool
        with self._lock:
            if self._optimizing:
                return False
        runnable = _MemoryOptimizeRunnable(self)
        QThreadPool.globalInstance().start(runnable)
        return True


# Global singleton instance shared across Chat, Tasks, Settings, and Tools
memory_engine: MemoryEngine = MemoryEngine()


def execute_memory_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    # Dispatches core LLM memory tools (save_memory, update_memory, delete_memory, search_memory)
    args: Dict[str, Any] = arguments or {}
    if tool_name == "save_memory":
        return memory_engine.save_memory(
            summary=str(args.get("summary", "")),
            content=str(args.get("content", "")),
            tags=args.get("tags"),
        )
    if tool_name == "update_memory":
        return memory_engine.update_memory(
            memory_id=str(args.get("memory_id", "")),
            summary=args.get("summary"),
            content=args.get("content"),
            tags=args.get("tags"),
        )
    if tool_name == "delete_memory":
        return memory_engine.delete_memory(
            memory_id=str(args.get("memory_id", "")),
        )
    if tool_name == "search_memory":
        query_str: str = str(args.get("query", "")).strip()
        limit_val: int = int(args.get("limit", 5) or 5)
        hits: List[Dict[str, Any]] = memory_engine.search_memory(query_str, limit=limit_val)
        return {
            "status": "success",
            "query": query_str,
            "count": len(hits),
            "memories": [
                {
                    "id": item.get("id", ""),
                    "summary": item.get("summary", ""),
                    "content": item.get("content", ""),
                    "tags": item.get("tags", []),
                    "updated_at": item.get("updated_at", ""),
                }
                for item in hits
            ],
        }
    return {"status": "error", "message": f"Unknown memory tool '{tool_name}'."}
