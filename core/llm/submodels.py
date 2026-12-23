from __future__ import annotations
import base64
import json
import re
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.llm.attachments import resolve_ethorax_path, to_ethorax_relative_path
from core.logger import logger
from core.ui.settings.config_store import (
    get_configured_main_model,
    get_configured_slm_model,
    get_configured_vlm_model,
    load_settings,
)


def encode_image_path_to_base64(path_str: str) -> Optional[str]:
    # Reads an image file (relative to Ethorax root or absolute) and encodes it as raw base64 for Ollama VLM
    try:
        img_path: Path = resolve_ethorax_path(path_str)
        if not img_path.is_file():
            logger.warning(f"Chat image attachment not found on disk: {path_str}")
            return None
        raw_bytes: bytes = img_path.read_bytes()
        if not raw_bytes:
            return None
        return base64.b64encode(raw_bytes).decode("ascii")
    except Exception as exc:
        logger.error(f"Failed to encode image '{path_str}' to base64: {exc}")
        return None


def _extract_ocr_text_from_image(img_path: Path) -> str:
    # Extracts image text using RapidOCR, then PyTesseract as fallback.
    try:
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
        result, _ = engine(str(img_path))

        if isinstance(result, list) and result:
            lines: List[str] = [
                str(row[1]).strip()
                for row in result
                if isinstance(row, (list, tuple))
                and len(row) >= 2
                and str(row[1]).strip()
            ]

            joined: str = "\n".join(lines).strip()
            if joined:
                return joined[:2500]

    except ImportError:
        logger.debug("RapidOCR unavailable; falling back to PyTesseract.")
    except Exception as exc:
        logger.warning(f"RapidOCR failed: {exc}")

    try:
        import pytesseract
        from PIL import Image

        with Image.open(img_path) as pil_img:
            raw_ocr: str = str(
                pytesseract.image_to_string(pil_img) or ""
            ).strip()

        cleaned_ocr: str = re.sub(r"\n{3,}", "\n\n", raw_ocr).strip()

        if cleaned_ocr:
            return cleaned_ocr[:2500]

    except Exception as exc:
        logger.warning(f"PyTesseract OCR failed: {exc}")

    return ""


def run_vlm_image_analysis(image_path: str, question: str = "") -> Dict[str, Any]:
    # Executes hybrid OCR + VLM analysis so the Main LLM always receives both visual/illustration context and verbatim text
    settings: Dict[str, Any] = load_settings()
    vlm_model: str = get_configured_vlm_model(settings)
    if not vlm_model:
        return {
            "status": "error",
            "message": (
                "No Vision Language Model (VLM) is configured. "
                "Please set a VLM (e.g. moondream:latest) in Settings -> AI & Ollama."
            ),
        }

    rel_path: str = to_ethorax_relative_path(image_path)
    abs_path: Path = resolve_ethorax_path(rel_path)
    b64_img: Optional[str] = encode_image_path_to_base64(rel_path)
    if not b64_img:
        return {
            "status": "error",
            "image_path": rel_path,
            "message": f"Image file not found or unreadable: '{rel_path}'",
        }

    ocr_text: str = _extract_ocr_text_from_image(abs_path) if abs_path.is_file() else ""
    clean_q: str = str(question or "").strip() or "Describe and analyze this image in detail."

    # Always instruct the VLM to describe BOTH visual/illustration elements AND transcribe all visible text/handles/captions
    vlm_prompt_parts: List[str] = [
        f"Primary question: {clean_q}",
        (
            "In addition to answering the primary question, describe the overall visual/illustration content "
            "(subjects, layout, UI, objects, style) AND transcribe ALL visible text verbatim "
            "(usernames, handles, display names, titles, captions, labels, watermarks, or numbers)."
        ),
    ]
    if ocr_text:
        vlm_prompt_parts.append(f"Detected OCR text in image:\n{ocr_text[:900]}")
    augmented_vlm_prompt: str = "\n\n".join(vlm_prompt_parts)

    host: str = str(settings.get("ollama_host", "127.0.0.1"))
    port: int = int(settings.get("ollama_port", 11434))
    endpoint: str = f"http://{host}:{port}/api/chat"
    payload: Dict[str, Any] = {
        "model": vlm_model,
        "messages": [
            {
                "role": "user",
                "content": augmented_vlm_prompt,
                "images": [b64_img],
            }
        ],
        "stream": False,
        "keep_alive": "10m",
        "options": {
            "temperature": 0.2,
        },
    }

    start_ts: float = time.time()
    logger.info(
        f"[VLM Tool] Calling VLM '{vlm_model}' on '{rel_path}' "
        f"(ocr_chars={len(ocr_text)}, question={clean_q[:100]!r})"
    )
    try:
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120.0) as resp:
            resp_json: Dict[str, Any] = dict(json.loads(resp.read().decode("utf-8")))
        analysis: str = str(resp_json.get("message", {}).get("content", "")).strip()
        elapsed_ms: float = (time.time() - start_ts) * 1000.0
        logger.info(f"[VLM Tool] '{vlm_model}' analyzed '{rel_path}' in {elapsed_ms:.0f}ms ({len(analysis)} chars)")
        result_payload: Dict[str, Any] = {
            "status": "success",
            "vlm_model": vlm_model,
            "image_path": rel_path,
            "question": clean_q,
            "analysis": analysis or "No visual description returned.",
        }
        if ocr_text:
            result_payload["extracted_text"] = ocr_text
        return result_payload
    except Exception as exc:
        logger.error(f"[VLM Tool] Failed calling VLM '{vlm_model}' on '{rel_path}': {exc}")
        return {
            "status": "error",
            "vlm_model": vlm_model,
            "image_path": rel_path,
            "message": f"VLM analysis failed: {exc}",
        }


def _sanitize_generated_title(raw_text: str) -> str:
    # Cleans SLM title output into a crisp 3-6 word single-line session title
    cleaned: str = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if not cleaned:
        return ""
    first_line: str = ""
    for line in cleaned.splitlines():
        candidate: str = line.strip()
        if candidate:
            first_line = candidate
            break
    if not first_line:
        return ""
    first_line = re.sub(r"^(?:title|session\s*title|topic|name)\s*[:\-]\s*", "", first_line, flags=re.IGNORECASE)
    first_line = first_line.strip(" \t\"'`*#-•:")
    first_line = re.sub(r"[.!?]+$", "", first_line).strip()
    first_line = re.sub(r"\s+", " ", first_line)
    if len(first_line) > 46:
        words: List[str] = first_line.split()
        trimmed: str = ""
        for word in words:
            proposal: str = f"{trimmed} {word}".strip()
            if len(proposal) > 44:
                break
            trimmed = proposal
        first_line = trimmed or first_line[:44].strip()
    return first_line


def generate_session_title_via_slm(
    messages: List[Dict[str, Any]],
    full_conversation: bool = False,
) -> str:
    # Summarizes either the initial user+assistant exchange or the full session into a short title via SLM
    transcript_lines: List[str] = []
    if not full_conversation:
        first_user: str = ""
        first_assistant: str = ""
        for msg in messages:
            role: str = str(msg.get("role", "")).strip().lower()
            content: str = str(msg.get("content", "")).strip()
            if not content:
                continue
            if role == "user" and not first_user:
                first_user = content[:500]
            elif role == "assistant" and not first_assistant:
                first_assistant = content[:500]
            if first_user and first_assistant:
                break
        if first_user:
            transcript_lines.append(f"User: {first_user}")
        if first_assistant:
            transcript_lines.append(f"Assistant: {first_assistant}")
    else:
        total_chars: int = 0
        for msg in messages:
            role = str(msg.get("role", "")).strip().lower()
            if role not in ("user", "assistant"):
                continue
            content = str(msg.get("content", "")).strip()
            if not content:
                continue
            label: str = "User" if role == "user" else "Assistant"
            snippet: str = content[:360]
            transcript_lines.append(f"{label}: {snippet}")
            total_chars += len(snippet)
            if total_chars >= 4500:
                break

    if not transcript_lines:
        return ""

    settings: Dict[str, Any] = load_settings()
    model_name: str = get_configured_slm_model(settings) or get_configured_main_model(settings)
    if not model_name:
        return ""

    host: str = str(settings.get("ollama_host", "127.0.0.1"))
    port: int = int(settings.get("ollama_port", 11434))
    endpoint: str = f"http://{host}:{port}/api/chat"
    transcript_block: str = "\n".join(transcript_lines)
    payload: Dict[str, Any] = {
        "model": model_name,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Generate a very short, descriptive chat session title (3 to 5 words, Title Case). "
                    "Output ONLY the plain title text with no quotes, no prefixes, no markdown, and no trailing punctuation."
                ),
            },
            {
                "role": "user",
                "content": f"Conversation:\n{transcript_block}\n\nShort Title:",
            },
        ],
        "stream": False,
        "keep_alive": "10m",
        "options": {
            "temperature": 0.15,
            "num_predict": 24,
        },
    }

    start_ts: float = time.time()
    try:
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25.0) as resp:
            resp_json: Dict[str, Any] = dict(json.loads(resp.read().decode("utf-8")))
        raw_reply: str = str(resp_json.get("message", {}).get("content", "")).strip()
        title: str = _sanitize_generated_title(raw_reply)
        elapsed_ms: float = (time.time() - start_ts) * 1000.0
        logger.info(
            f"[SLM Rename] Generated title '{title}' via '{model_name}' "
            f"(full={full_conversation}) in {elapsed_ms:.0f}ms"
        )
        return title
    except Exception as exc:
        logger.debug(f"[SLM Rename] Title generation via '{model_name}' failed: {exc}")
        return ""