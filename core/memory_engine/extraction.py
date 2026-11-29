from __future__ import annotations
import re as _mem_re
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import QObject, QThread, Signal
from core.logger import logger
from core.memory_engine.store import memory_engine
from core.memory_engine.utils import (
    _clean_summary,
    _extract_json_block,
    _normalize_tags,
    _ollama_slm_json_call,
)


_EXPLICIT_REMEMBER_PATTERNS: Tuple[_mem_re.Pattern[str], ...] = (
    _mem_re.compile(r"\b(?:please\s+)?remember\s+(?:that\s+)?(?:i\b|my\b|we\b|our\b|to\b)", _mem_re.IGNORECASE),
    _mem_re.compile(r"\b(?:keep\s+in\s+mind|don'?t\s+forget|do\s+not\s+forget|note\s+that|save\s+(?:this\s+)?to\s+memory|memorize)\b", _mem_re.IGNORECASE),
)

_DURABLE_FACT_PATTERNS: Tuple[_mem_re.Pattern[str], ...] = (
    _mem_re.compile(r"\b(?:i\s+live\s+in|i'?m\s+living\s+in|i\s+am\s+living\s+in|i\s+moved\s+to|i\s+reside\s+in|i\s+stay\s+in|my\s+address\s+is|my\s+location\s+is|my\s+hometown\s+is)\b", _mem_re.IGNORECASE),
    _mem_re.compile(r"\b(?:my\s+name\s+is|call\s+me|my\s+nickname\s+is|i\s+was\s+born|my\s+birthday\s+is)\b", _mem_re.IGNORECASE),
    _mem_re.compile(r"\b(?:i\s+study\s+at|i\s+studied\s+at|i\s+graduated\s+from|my\s+major\s+is|my\s+degree\s+is|my\s+university\s+is|my\s+college\s+is|my\s+school\s+is)\b", _mem_re.IGNORECASE),
    _mem_re.compile(r"\b(?:i\s+work\s+at|i\s+work\s+as|my\s+job\s+is|my\s+profession\s+is|my\s+role\s+is|my\s+company\s+is)\b", _mem_re.IGNORECASE),
    _mem_re.compile(r"\b(?:i\s+prefer|my\s+favorite|my\s+favourite|i\s+always\s+use|my\s+setup\s+is|my\s+gpu\s+is|my\s+cpu\s+is|my\s+os\s+is|my\s+timezone\s+is)\b", _mem_re.IGNORECASE),
)

_RECALL_ONLY_PREFIX: _mem_re.Pattern[str] = _mem_re.compile(
    r"^(?:do|can|could|would|will)\s+you\s+remember\b",
    _mem_re.IGNORECASE,
)


def should_attempt_memory_extraction(user_prompt: str) -> bool:
    # Fast deterministic gate deciding whether a user message may contain a durable personal fact or memory directive
    clean: str = str(user_prompt or "").strip()
    if not clean or len(clean) > 1200:
        return False
    if _RECALL_ONLY_PREFIX.match(clean):
        return False
    if any(pat.search(clean) for pat in _EXPLICIT_REMEMBER_PATTERNS):
        return True
    if any(pat.search(clean) for pat in _DURABLE_FACT_PATTERNS):
        return True
    return False


def _fallback_extract_explicit_remember(user_prompt: str) -> Optional[Dict[str, Any]]:
    # Deterministic fallback when the user explicitly wrote 'remember that ...' and SLM is unavailable
    match = _mem_re.search(
        r"\b(?:please\s+)?(?:remember|keep\s+in\s+mind|don'?t\s+forget|note)\s+(?:that\s+)?(.+)$",
        user_prompt.strip(),
        flags=_mem_re.IGNORECASE,
    )
    if not match:
        return None
    fact: str = match.group(1).strip().rstrip(".!?")
    if len(fact) < 4:
        return None
    # Convert simple first-person pronouns to third-person User phrasing
    third_person: str = _mem_re.sub(r"\bI\s+am\b", "User is", fact, flags=_mem_re.IGNORECASE)
    third_person = _mem_re.sub(r"\bI'm\b", "User is", third_person, flags=_mem_re.IGNORECASE)
    third_person = _mem_re.sub(r"\bI\b", "User", third_person, flags=_mem_re.IGNORECASE)
    third_person = _mem_re.sub(r"\bmy\b", "User's", third_person, flags=_mem_re.IGNORECASE)
    third_person = third_person[0].upper() + third_person[1:]
    return {
        "summary": _clean_summary(third_person),
        "content": f"{third_person}.",
        "tags": ["user_note"],
    }


def extract_and_save_memory_from_turn(
    user_prompt: str,
    assistant_reply: str = "",
) -> Optional[Dict[str, Any]]:
    # Uses SLM to extract durable personal facts/preferences from a user turn and saves via MemoryEngine
    clean_prompt: str = str(user_prompt or "").strip()
    if not should_attempt_memory_extraction(clean_prompt):
        return None

    sys_prompt: str = (
        "You are Ethorax's Automatic Memory Extractor. "
        "Analyze the user's message to determine if it states a durable personal fact, identity detail, "
        "location, education/work info, hardware/software setup, preference, or an explicit request to remember something. "
        "Do NOT save questions, commands, web search queries, or temporary tasks. "
        "Write 'summary' (strictly under 90 characters) and 'content' in clear third-person starting with 'User' "
        "(e.g. summary: 'User lives in Malaysia', content: 'User lives in Malaysia.'). "
        "Respond ONLY with valid JSON: "
        "{\"should_save\": true, \"summary\": \"...\", \"content\": \"...\", \"tags\": [\"tag1\", \"tag2\"]} "
        "or {\"should_save\": false}."
    )
    usr_prompt: str = f"User message:\n{clean_prompt}"
    if str(assistant_reply or "").strip():
        usr_prompt += f"\n\nAssistant reply (context only):\n{str(assistant_reply).strip()[:300]}"

    extracted: Optional[Dict[str, Any]] = None
    ok, raw_resp = _ollama_slm_json_call(sys_prompt, usr_prompt, timeout_sec=20, temperature=0.0)
    if ok and raw_resp:
        parsed: Any = _extract_json_block(raw_resp)
        if isinstance(parsed, dict):
            if not bool(parsed.get("should_save", False)):
                logger.debug(f"[MemoryAutoSave] SLM decided no durable memory to save for: '{clean_prompt[:60]}'")
                return None
            sum_txt: str = _clean_summary(str(parsed.get("summary", "")))
            body_txt: str = str(parsed.get("content", "")).strip() or sum_txt
            tags_list: List[str] = _normalize_tags(parsed.get("tags", []))
            if sum_txt:
                extracted = {
                    "summary": sum_txt,
                    "content": body_txt,
                    "tags": tags_list,
                }

    if extracted is None and not ok:
        extracted = _fallback_extract_explicit_remember(clean_prompt)

    if not extracted:
        return None

    save_res: Dict[str, Any] = memory_engine.save_memory(
        summary=extracted["summary"],
        content=extracted["content"],
        tags=extracted.get("tags", []),
        allow_auto_merge=True,
    )
    if save_res.get("status") != "success":
        return None

    mem_obj: Dict[str, Any] = dict(save_res.get("memory") or {})
    action_str: str = str(save_res.get("action", "created")).strip().lower()
    tags_joined: str = ", ".join(mem_obj.get("tags", [])) or "general"
    formatted_block: str = (
        "<saved_memory>\n"
        f"- Action: {action_str}\n"
        f"- Summary: {mem_obj.get('summary', extracted['summary'])}\n"
        f"- Details: {mem_obj.get('content', extracted['content'])}\n"
        f"- Tags: {tags_joined}\n"
        "</saved_memory>"
    )
    logger.info(
        f"[MemoryAutoSave] Automatically {action_str} memory '{mem_obj.get('id', '')}': {mem_obj.get('summary', '')}"
    )
    return {
        "action": action_str,
        "memory": mem_obj,
        "formatted_block": formatted_block,
    }


class MemoryExtractWorker(QThread):
    # Emits (session_id, saved_result_dict) when background SLM extraction persists a memory
    memory_saved: Signal = Signal(str, dict)

    def __init__(
        self,
        session_id: str,
        user_prompt: str,
        assistant_reply: str = "",
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.session_id: str = str(session_id or "").strip()
        self.user_prompt: str = str(user_prompt or "").strip()
        self.assistant_reply: str = str(assistant_reply or "").strip()

    def run(self) -> None:
        if not self.session_id or not self.user_prompt:
            return
        try:
            result: Optional[Dict[str, Any]] = extract_and_save_memory_from_turn(
                user_prompt=self.user_prompt,
                assistant_reply=self.assistant_reply,
            )
            if result is not None:
                self.memory_saved.emit(self.session_id, result)
        except Exception as exc:
            logger.debug(f"[MemoryAutoSave] Background extraction worker error: {exc}")


MEMORY_COMMIT_TAG: str = "ethorax_mem_commit"

_MEM_TAG_COMPLETE_RE: _mem_re.Pattern[str] = _mem_re.compile(
    r"<ethorax_mem_commit>\s*([\s\S]*?)\s*</ethorax_mem_commit>",
    _mem_re.IGNORECASE,
)
_MEM_TAG_UNCLOSED_TAIL_RE: _mem_re.Pattern[str] = _mem_re.compile(
    r"<ethorax_mem_commit>\s*([\s\S]*)$",
    _mem_re.IGNORECASE,
)


def extract_and_strip_memory_commit_tag(raw_text: str) -> Tuple[str, Optional[str]]:
    # Extracts <ethorax_mem_commit>...</ethorax_mem_commit> payload and strips the tag from visible assistant text
    text: str = str(raw_text or "")
    if "<ethorax_mem_commit>" not in text.lower():
        return text.strip(), None

    matches: List[str] = _MEM_TAG_COMPLETE_RE.findall(text)
    cleaned: str = _MEM_TAG_COMPLETE_RE.sub("", text)

    if not matches:
        tail_match = _MEM_TAG_UNCLOSED_TAIL_RE.search(cleaned)
        if tail_match is not None:
            matches = [tail_match.group(1)]
            cleaned = _MEM_TAG_UNCLOSED_TAIL_RE.sub("", cleaned)

    cleaned = cleaned.strip()
    payload: Optional[str] = None
    for candidate in reversed(matches):
        cand_clean: str = str(candidate or "").strip()
        if cand_clean:
            payload = cand_clean
            break

    return cleaned, payload


def commit_tail_tag_memory(raw_payload: str) -> Optional[Dict[str, Any]]:
    # Tolerantly parses the Main LLM's <ethorax_mem_commit> payload and saves via MemoryEngine
    cleaned: str = str(raw_payload or "").strip()
    if not cleaned:
        return None

    # Strip optional markdown code fences inside the tag
    cleaned = _mem_re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=_mem_re.IGNORECASE).strip()
    if not cleaned or cleaned in ("...", "User ...", '""', "{}", "null", "none"):
        return None

    summary_val: str = ""
    content_val: str = ""
    tags_val: List[str] = []

    parsed: Any = _extract_json_block(cleaned)
    if isinstance(parsed, dict):
        raw_sum: str = str(
            parsed.get("summary")
            or parsed.get("what_to_remember")
            or parsed.get("fact")
            or parsed.get("memory")
            or ""
        ).strip()
        raw_body: str = str(parsed.get("content") or parsed.get("details") or raw_sum).strip()
        if not raw_sum or raw_sum in ("...", "User ..."):
            return None
        summary_val = _clean_summary(raw_sum)
        content_val = raw_body or summary_val
        tags_val = _normalize_tags(parsed.get("tags", []))
    else:
        # Fallback if model emitted plain text inside <ethorax_mem_commit>
        plain: str = cleaned.strip().strip('"').strip("'").rstrip(".!?")
        if len(plain) < 4 or plain.lower() in ("none", "nothing", "n/a", "user ..."):
            return None
        third_person: str = _mem_re.sub(r"\bI\s+am\b", "User is", plain, flags=_mem_re.IGNORECASE)
        third_person = _mem_re.sub(r"\bI'm\b", "User is", third_person, flags=_mem_re.IGNORECASE)
        third_person = _mem_re.sub(r"\bI\b", "User", third_person, flags=_mem_re.IGNORECASE)
        third_person = _mem_re.sub(r"\bmy\b", "User's", third_person, flags=_mem_re.IGNORECASE)
        third_person = third_person[0].upper() + third_person[1:]
        summary_val = _clean_summary(third_person)
        content_val = f"{third_person}."
        tags_val = ["user_note"]

    if not summary_val:
        return None

    save_res: Dict[str, Any] = memory_engine.save_memory(
        summary=summary_val,
        content=content_val,
        tags=tags_val,
        allow_auto_merge=True,
    )
    if save_res.get("status") != "success":
        return None

    mem_obj: Dict[str, Any] = dict(save_res.get("memory") or {})
    action_str: str = str(save_res.get("action", "created")).strip().lower()
    tags_joined: str = ", ".join(mem_obj.get("tags", [])) or "general"
    formatted_block: str = (
        "<saved_memory>\n"
        f"- Action: {action_str}\n"
        f"- Summary: {mem_obj.get('summary', summary_val)}\n"
        f"- Details: {mem_obj.get('content', content_val)}\n"
        f"- Tags: {tags_joined}\n"
        "</saved_memory>"
    )
    logger.info(
        f"[MemoryTailTag] Committed ({action_str}) memory '{mem_obj.get('id', '')}': {mem_obj.get('summary', '')}"
    )
    return {
        "action": action_str,
        "memory": mem_obj,
        "formatted_block": formatted_block,
    }
