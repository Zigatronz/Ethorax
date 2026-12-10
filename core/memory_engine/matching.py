from __future__ import annotations
import hashlib as _mem_hashlib
import json
import re as _mem_re
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.memory_engine.store import MemoryEngine, memory_engine
from core.memory_engine.utils import _clean_summary


_SELF_REF_TOKENS: set[str] = {
    "my", "mine", "i", "me", "im", "i'm", "myself", "we", "our", "ours", "us",
}
_TRIGGER_STOPWORDS: set[str] = {
    "the", "and", "for", "with", "that", "this", "from", "have", "has", "had",
    "are", "was", "were", "been", "being", "what", "when", "where", "which",
    "who", "whom", "whose", "why", "how", "can", "could", "would", "should",
    "will", "shall", "may", "might", "do", "does", "did", "is", "it", "its",
    "to", "of", "in", "on", "at", "by", "or", "an", "as", "be", "into", "about",
}


def _tokenize_memory_text(text: str) -> set[str]:
    return {
        tok
        for tok in _mem_re.findall(r"[a-z0-9_]+", str(text or "").lower())
        if len(tok) >= 2 and tok not in _TRIGGER_STOPWORDS
    }


def _memory_entry_signature(entry: Dict[str, Any]) -> str:
    payload = json.dumps(
        {
            "id": str(entry.get("id", "")),
            "title": str(entry.get("title", "")),
            "category": str(entry.get("category", "")),
            "content": str(entry.get("content", "")),
            "tags": list(entry.get("tags", []) or []),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return _mem_hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _normalize_memory_record(raw: Any, fallback_idx: int) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    mid: str = str(
        raw.get("id")
        or raw.get("mem_id")
        or raw.get("key")
        or raw.get("summary")
        or raw.get("title")
        or f"mem_{fallback_idx}"
    ).strip()
    summary_title: str = str(
        raw.get("summary")
        or raw.get("title")
        or raw.get("topic")
        or raw.get("name")
        or raw.get("key")
        or ""
    ).strip()
    body: str = str(
        raw.get("content")
        or raw.get("value")
        or raw.get("text")
        or raw.get("fact")
        or ""
    ).strip()
    if not summary_title and body:
        summary_title = _clean_summary(body)
    title: str = summary_title or "Untitled Memory" 
    category: str = str(raw.get("category") or raw.get("type") or "memory").strip()
    tags_raw: Any = raw.get("tags") or raw.get("keywords") or []
    tags: List[str] = [str(t).strip() for t in (tags_raw if isinstance(tags_raw, list) else []) if str(t).strip()]

    if not title and not body:
        return None

    item: Dict[str, Any] = dict(raw)
    item["id"] = mid
    item["title"] = title or mid
    item["category"] = category
    item["content"] = body
    item["tags"] = tags
    item["_mem_id"] = mid
    item["_mem_title"] = title or mid
    item["_mem_category"] = category
    item["_mem_content"] = body
    item["_mem_sig"] = _memory_entry_signature(item)
    return item


def _extract_records_from_json_payload(payload: Any) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    if isinstance(payload, list):
        for r in payload:
            if isinstance(r, dict):
                records.append(r)
    elif isinstance(payload, dict):
        for key in ("memories", "entries", "items", "records", "data"):
            val = payload.get(key)
            if isinstance(val, list):
                for r in val:
                    if isinstance(r, dict):
                        records.append(r)
        if not records and any(k in payload for k in ("content", "value", "text", "fact", "title")):
            records.append(payload)
    return records


def get_all_memory_entries() -> List[Dict[str, Any]]:
    # Reads stored memory entries from MemoryEngine, userdata/memory/ directory, or userdata/memory.json
    base_dir: Path = Path(__file__).resolve().parent.parent.parent
    raw_records: List[Dict[str, Any]] = []

    try:
        for obj_name in ("memory_engine", "MemoryEngine"):
            engine = globals().get(obj_name)
            if engine is None:
                continue
            for method_name in ("list_all_memories", "list_memories", "get_all_memories", "get_memories", "all_memories"):
                fn = getattr(engine, method_name, None)
                if callable(fn):
                    res = fn()
                    raw_records.extend(_extract_records_from_json_payload(res))
                    break
            if raw_records:
                break
    except Exception:
        pass

    candidate_sources: List[Path] = [
        base_dir / "userdata" / "memory.json",
    ]
    mem_dir: Path = base_dir / "userdata" / "memory"
    if mem_dir.exists() and mem_dir.is_dir():
        candidate_sources.extend(sorted(mem_dir.rglob("*.json")))

    for src in candidate_sources:
        if not src.exists() or not src.is_file():
            continue
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
            raw_records.extend(_extract_records_from_json_payload(data))
        except Exception:
            continue

    normalized: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, rec in enumerate(raw_records):
        norm = _normalize_memory_record(rec, idx)
        if norm is None:
            continue
        mid = str(norm["_mem_id"])
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        normalized.append(norm)
    return normalized
def build_dynamic_memory_trigger_terms(entries: Optional[List[Dict[str, Any]]] = None) -> set[str]:
    # Dynamically derives lookup trigger terms from stored memory titles, tags, categories, and key words
    items = entries if entries is not None else get_all_memory_entries()
    dynamic_terms: set[str] = set()
    for mem in items:
        for field in ("title", "category", "content"):
            dynamic_terms.update(_tokenize_memory_text(str(mem.get(field, ""))))
        for tag in list(mem.get("tags", []) or []):
            dynamic_terms.update(_tokenize_memory_text(str(tag)))
    return dynamic_terms


def match_memory_candidates(
    prompt: str,
    limit: int = 6,
    entries_override: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    # Scores stored memories dynamically against prompt tokens + self-referential cues (zero hardcoded memory verbs)
    clean_prompt: str = str(prompt or "").strip()
    if not clean_prompt:
        return []

    if entries_override is not None:
        entries = []
        for idx, raw_item in enumerate(entries_override):
            norm = _normalize_memory_record(raw_item, idx)
            if norm is not None:
                entries.append(norm)
    else:
        entries = get_all_memory_entries()
    if not entries:
        return []

    lower_prompt: str = clean_prompt.lower()
    prompt_tokens: set[str] = _tokenize_memory_text(lower_prompt)
    dynamic_vocab: set[str] = build_dynamic_memory_trigger_terms(entries)
    is_personal_recall_query: bool = bool(
        _mem_re.search(
            r"\b(?:who\s+am\s+i|my\s+name|my\s+matric|where\s+do\s+i|what\s+do\s+you\s+know\s+about\s+me|do\s+you\s+remember)\b",
            lower_prompt,
        )
    )
    is_explanation_query: bool = bool(
        _mem_re.search(
            r"^\s*(?:who|what)\s+(?:is|are|was|were)\b",
            lower_prompt,
        )
    )
    has_dynamic_overlap: bool = bool(prompt_tokens & dynamic_vocab)

    if not is_personal_recall_query and not is_explanation_query and not has_dynamic_overlap:
        return []

    scored: List[tuple[int, Dict[str, Any]]] = []
    for idx, mem in enumerate(entries):
        mid: str = str(mem.get("id") or mem.get("title") or f"mem_{idx}").strip()
        title: str = str(mem.get("title") or mid).strip()
        category: str = str(mem.get("category") or "general").strip()
        body: str = str(mem.get("content") or "").strip()
        tags: List[str] = [str(t).strip() for t in list(mem.get("tags", []) or []) if str(t).strip()]

        title_tokens: set[str] = _tokenize_memory_text(title)
        tag_tokens: set[str] = _tokenize_memory_text(" ".join(tags))
        cat_tokens: set[str] = _tokenize_memory_text(category)
        body_tokens: set[str] = _tokenize_memory_text(body)
        combined_text: str = f"{title} {body} {' '.join(tags)}".lower()

        score: int = 0
        if title.lower() and title.lower() in lower_prompt:
            score += 10
        score += 5 * len(prompt_tokens & title_tokens)
        score += 4 * len(prompt_tokens & tag_tokens)
        score += 3 * len(prompt_tokens & cat_tokens)
        score += 2 * len(prompt_tokens & body_tokens)
        if is_explanation_query and (
            "explain" in combined_text
            or "explanation" in combined_text
            or "clarification" in {t.lower() for t in tags}
            or "communication" in {t.lower() for t in tags}
        ):
            score += 3
        if is_personal_recall_query and score == 0:
            score += 1

        if score > 0:
            item_copy = dict(mem)
            item_copy["_mem_id"] = mid
            item_copy["_mem_title"] = title
            item_copy["_mem_category"] = category
            item_copy["_mem_content"] = body
            item_copy["_mem_score"] = score
            item_copy["_mem_sig"] = _memory_entry_signature(mem)
            scored.append((score, item_copy))

    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("_mem_title", ""))))
    return [entry for _sc, entry in scored[: max(1, int(limit))]]


def collect_injection_for_prompt(
    prompt: str,
    already_injected: Dict[str, str],
    max_items: int = 4,
    entries_override: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    # Selects newly matched memories not yet injected with the same signature in the active session
    candidates: List[Dict[str, Any]] = match_memory_candidates(
        prompt,
        limit=max(4, max_items * 2),
        entries_override=entries_override,
    )
    selected: List[Dict[str, Any]] = []
    updated_map: Dict[str, str] = dict(already_injected or {})

    for cand in candidates:
        mid: str = str(cand.get("_mem_id", ""))
        sig: str = str(cand.get("_mem_sig", ""))
        if not mid:
            continue
        if updated_map.get(mid) == sig:
            continue
        updated_map[mid] = sig
        selected.append(cand)
        if len(selected) >= max(1, int(max_items)):
            break

    lines: List[str] = []
    titles: List[str] = []
    for m in selected:
        t = str(m.get("_mem_title", "Memory")).strip()
        c = str(m.get("_mem_content", "")).strip()
        cat = str(m.get("_mem_category", "")).strip()
        prefix = f"[{cat}] {t}" if cat else t
        lines.append(f"- {prefix}: {c}")
        titles.append(t)

    formatted_block: str = ""
    if lines:
        formatted_block = "<injected_memories>\n" + "\n".join(lines) + "\n</injected_memories>"

    return {
        "candidates": candidates,
        "injected": selected,
        "injected_map": updated_map,
        "titles": titles,
        "formatted_block": formatted_block,
    }
