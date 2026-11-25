from __future__ import annotations
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

from core.logger import logger
from extensions.discord_bot.internal.config import (
    DISCORD_IMAGE_EXTENSIONS,
    DISCORD_MAX_CHUNK_LEN,
)


def split_discord_message(text: str, max_len: int = DISCORD_MAX_CHUNK_LEN) -> List[str]:
    # Splits long Markdown responses under Discord's 2000-char limit while keeping fenced code blocks intact
    clean: str = str(text or "").strip()
    if not clean:
        return ["(empty response)"]
    if len(clean) <= max_len:
        return [clean]

    safe_budget: int = max(200, max_len - 24)
    chunks: List[str] = []
    remaining: str = clean
    open_fence_header: str = ""

    while len(remaining) > safe_budget:
        effective_budget: int = safe_budget - len(open_fence_header)
        split_at: int = remaining.rfind("\n", 0, effective_budget)
        if split_at < int(effective_budget * 0.4):
            split_at = remaining.rfind(" ", 0, effective_budget)
        if split_at <= 0:
            split_at = effective_budget

        piece: str = remaining[:split_at].rstrip()
        remaining = remaining[split_at:].lstrip("\n")

        if open_fence_header:
            piece = f"{open_fence_header}\n{piece}"

        active_fence: str = ""
        for line in piece.splitlines():
            stripped_ln: str = line.strip()
            if stripped_ln.startswith("```"):
                if active_fence:
                    active_fence = ""
                else:
                    active_fence = stripped_ln

        if active_fence:
            piece = f"{piece}\n```"
            open_fence_header = active_fence
        else:
            open_fence_header = ""

        chunks.append(piece)

    if remaining:
        final_piece: str = f"{open_fence_header}\n{remaining}" if open_fence_header else remaining
        chunks.append(final_piece)
    return chunks


def _is_image_attachment(attachment: Any) -> bool:
    # Returns True if a Discord Attachment object represents an image file
    content_type: str = str(getattr(attachment, "content_type", "") or "").lower()
    if content_type.startswith("image/"):
        return True
    filename: str = str(getattr(attachment, "filename", "") or "").lower()
    if Path(filename).suffix in DISCORD_IMAGE_EXTENSIONS:
        return True
    url_str: str = str(getattr(attachment, "url", "") or getattr(attachment, "proxy_url", "") or "")
    if url_str:
        url_path: str = urllib.parse.urlparse(url_str).path.lower()
        if Path(url_path).suffix in DISCORD_IMAGE_EXTENSIONS:
            return True
    return False


def _is_pdf_attachment(attachment: Any) -> bool:
    # Returns True if a Discord Attachment object represents a PDF document
    content_type: str = str(getattr(attachment, "content_type", "") or "").lower()
    if "pdf" in content_type:
        return True
    filename: str = str(getattr(attachment, "filename", "") or "").lower()
    if filename.endswith(".pdf"):
        return True
    url_str: str = str(getattr(attachment, "url", "") or "")
    if url_str and urllib.parse.urlparse(url_str).path.lower().endswith(".pdf"):
        return True
    return False


def _detect_discord_image_ext(raw_bytes: bytes, filename: str = "", content_type: str = "") -> str:
    # Detects accurate image extension from magic bytes, content-type, or filename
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
    if "gif" in ct_low:
        return "gif"
    suffix: str = Path(str(filename or "image.png")).suffix.lstrip(".").lower()
    return suffix if suffix in ("png", "jpg", "jpeg", "webp", "gif", "bmp") else "png"


def _download_url_bytes_sync(url: str, timeout: float = 20.0) -> bytes:
    # Fallback synchronous downloader for Discord CDN URLs if att.read() fails
    clean_url: str = str(url or "").strip()
    if not clean_url.lower().startswith(("http://", "https://")):
        return b""
    req = urllib.request.Request(
        clean_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(20 * 1024 * 1024)


def _ollama_post_json(url: str, payload: Dict[str, Any], timeout: float = 120.0) -> Dict[str, Any]:
    # Synchronous stdlib HTTP POST helper executed off the asyncio loop via run_in_executor
    start_ts: float = time.time()
    model_name: str = str(payload.get("model", ""))
    raw_bytes: bytes = json.dumps(payload).encode("utf-8")
    logger.debug(
        f"[discord_bot] Ollama POST {url} model='{model_name}' payload_bytes={len(raw_bytes)} timeout={timeout}s"
    )
    req: urllib.request.Request = urllib.request.Request(
        url,
        data=raw_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parsed: Dict[str, Any] = dict(json.loads(resp.read().decode("utf-8")))
            elapsed_ms: float = (time.time() - start_ts) * 1000.0
            logger.debug(
                f"[discord_bot] Ollama POST {url} model='{model_name}' completed in {elapsed_ms:.1f}ms"
            )
            return parsed
    except urllib.error.HTTPError as http_err:
        if http_err.code == 400 and "think" in payload:
            logger.debug(
                f"[discord_bot] Ollama returned HTTP 400 with 'think' flag for model='{model_name}'; retrying without 'think'."
            )
            retry_payload: Dict[str, Any] = dict(payload)
            retry_payload.pop("think", None)
            retry_req: urllib.request.Request = urllib.request.Request(
                url,
                data=json.dumps(retry_payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(retry_req, timeout=timeout) as retry_resp:
                parsed_retry: Dict[str, Any] = dict(json.loads(retry_resp.read().decode("utf-8")))
                elapsed_ms = (time.time() - start_ts) * 1000.0
                logger.debug(
                    f"[discord_bot] Ollama retry POST {url} model='{model_name}' completed in {elapsed_ms:.1f}ms"
                )
                return parsed_retry
        raise
