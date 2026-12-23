from __future__ import annotations
import re
import time
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from core.dependencies import notify_missing_dependency
from core.logger import logger


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

# Path to the persistent history folder
HISTORY_DIR: Path = BASE_DIR / "userdata" / "history"

# Directory for persisted chat image and PDF attachments
ATTACHMENTS_DIR: Path = HISTORY_DIR / "attachments"

# Ensure history and attachments directories exist
HISTORY_DIR.mkdir(parents=True, exist_ok=True)
ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)


def to_ethorax_relative_path(path_or_str: Any) -> str:
    # Converts any path inside the Ethorax directory scope into a normalized POSIX relative path
    raw_str: str = str(path_or_str or "").strip()
    if not raw_str:
        return ""
    candidate: Path = Path(raw_str)
    try:
        resolved_base: Path = BASE_DIR.resolve()
        if candidate.is_absolute():
            rel: Path = candidate.resolve().relative_to(resolved_base)
            return rel.as_posix()
        resolved_candidate: Path = (resolved_base / candidate).resolve()
        rel = resolved_candidate.relative_to(resolved_base)
        return rel.as_posix()
    except Exception:
        return raw_str.replace("\\", "/")


def resolve_ethorax_path(path_or_str: Any) -> Path:
    # Resolves an Ethorax-relative path (or legacy absolute path) into an actual filesystem Path
    raw_str: str = str(path_or_str or "").strip()
    if not raw_str:
        return BASE_DIR
    candidate: Path = Path(raw_str)
    if candidate.is_absolute():
        return candidate
    return (BASE_DIR / candidate).resolve()


def _detect_image_ext(raw_bytes: bytes) -> Optional[str]:
    # Inspects magic bytes to verify genuine raster image payloads and reject HTML/SVG error pages
    if not raw_bytes or len(raw_bytes) < 12:
        return None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "webp"
    if raw_bytes.startswith(b"BM"):
        return "bmp"
    return None


def save_chat_image_bytes(image_bytes: bytes, ext: str = "png") -> str:
    # Persists image bytes under userdata/history/attachments and strictly returns an Ethorax-relative path
    clean_ext: str = re.sub(r"[^a-z0-9]", "", str(ext or "png").lower()) or "png"
    if clean_ext == "jpeg":
        clean_ext = "jpg"
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    filename: str = f"img_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.{clean_ext}"
    target: Path = ATTACHMENTS_DIR / filename
    with open(target, "wb") as fh:
        fh.write(image_bytes)
    rel_path: str = to_ethorax_relative_path(target)
    logger.debug(f"Saved chat image attachment ({len(image_bytes)} bytes) to {rel_path}")
    return rel_path


def download_remote_image_to_attachments(
    url: str,
    timeout: float = 10.0,
    max_bytes: int = 12 * 1024 * 1024,
) -> Optional[str]:
    # Downloads a remote HTTP(S) image, verifies raster magic bytes, and persists it as a chat attachment
    clean_url: str = str(url or "").strip()
    if not clean_url.lower().startswith(("http://", "https://")):
        return None

    headers: Dict[str, str] = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
    }
    raw_bytes: bytes = b""

    # Prefer curl_cffi for TLS-fingerprint friendly image downloads, falling back to urllib
    try:
        from curl_cffi import requests as cffi_requests

        resp = cffi_requests.get(
            clean_url,
            headers=headers,
            timeout=timeout,
            impersonate="chrome",
            allow_redirects=True,
        )
        if int(getattr(resp, "status_code", 0)) == 200:
            raw_bytes = bytes(resp.content or b"")
    except Exception:
        raw_bytes = b""

    if not raw_bytes:
        try:
            req = urllib.request.Request(clean_url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_bytes = resp.read(max_bytes + 1)
        except Exception as exc:
            logger.debug(f"[ImageDownload] Failed fetching '{clean_url}': {exc}")
            return None

    if len(raw_bytes) < 1500 or len(raw_bytes) > max_bytes:
        logger.debug(f"[ImageDownload] Rejected '{clean_url}' due to size ({len(raw_bytes)} bytes).")
        return None

    detected_ext: Optional[str] = _detect_image_ext(raw_bytes)
    if not detected_ext:
        logger.debug(f"[ImageDownload] Rejected '{clean_url}' (non-raster or invalid magic bytes).")
        return None

    return save_chat_image_bytes(raw_bytes, ext=detected_ext)


def save_chat_pdf_bytes(pdf_bytes: bytes, original_name: str = "document.pdf") -> str:
    # Persists PDF bytes under userdata/history/attachments and strictly returns an Ethorax-relative path
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    raw_stem: str = Path(str(original_name or "document")).stem
    safe_stem: str = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_stem).strip("_")[:40] or "document"
    filename: str = f"pdf_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}_{safe_stem}.pdf"
    target: Path = ATTACHMENTS_DIR / filename
    with open(target, "wb") as fh:
        fh.write(pdf_bytes)
    rel_path: str = to_ethorax_relative_path(target)
    logger.debug(f"Saved chat PDF attachment ({len(pdf_bytes)} bytes) to {rel_path}")
    return rel_path


CODE_EXTENSION_LANG_MAP: Dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".less": "less",
    ".cs": "csharp",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".sql": "sql",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "zsh",
    ".bat": "bat",
    ".cmd": "bat",
    ".ps1": "powershell",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "ini",
    ".xml": "xml",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
    ".log": "log",
    ".csv": "csv",
    ".env": "dotenv",
    ".r": "r",
    ".lua": "lua",
}


def infer_code_language(filename: str) -> str:
    # Maps file extension to a Markdown code-fence language hint
    ext: str = Path(str(filename or "file.txt")).suffix.lower()
    return CODE_EXTENSION_LANG_MAP.get(ext, ext.lstrip(".") or "text")


def save_chat_code_bytes(code_bytes: bytes, original_name: str = "snippet.txt") -> str:
    # Persists code/text attachment bytes under userdata/history/attachments and returns Ethorax-relative path
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    orig_path: Path = Path(str(original_name or "snippet.txt"))
    raw_stem: str = orig_path.stem or "snippet"
    safe_stem: str = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_stem).strip("_")[:40] or "snippet"
    raw_ext: str = re.sub(r"[^a-zA-Z0-9]", "", orig_path.suffix.lstrip(".").lower())[:12] or "txt"
    filename: str = f"code_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}_{safe_stem}.{raw_ext}"
    target: Path = ATTACHMENTS_DIR / filename
    with open(target, "wb") as fh:
        fh.write(code_bytes)
    rel_path: str = to_ethorax_relative_path(target)
    logger.debug(f"Saved chat code/text attachment ({len(code_bytes)} bytes) to {rel_path}")
    return rel_path


def read_code_attachment_text(code_path: str, max_chars: int = 18000) -> Dict[str, Any]:
    # Reads an attached code or text file cleanly for prompt injection
    rel_path: str = to_ethorax_relative_path(code_path)
    resolved: Path = resolve_ethorax_path(rel_path)
    if not resolved.is_file():
        return {
            "status": "error",
            "path": rel_path,
            "filename": Path(rel_path).name,
            "language": "text",
            "content": "",
            "truncated": False,
        }
    try:
        raw_text: str = resolved.read_bytes().decode("utf-8", errors="replace")
    except Exception as exc:
        logger.debug(f"[CodeAttach] Failed reading '{rel_path}': {exc}")
        return {
            "status": "error",
            "path": rel_path,
            "filename": resolved.name,
            "language": "text",
            "content": "",
            "truncated": False,
        }
    cap: int = max(500, int(max_chars or 18000))
    truncated: bool = len(raw_text) > cap
    text_out: str = raw_text[:cap].rstrip() + ("\n...(file truncated)..." if truncated else "")
    return {
        "status": "success",
        "path": rel_path,
        "filename": resolved.name,
        "language": infer_code_language(resolved.name),
        "content": text_out,
        "truncated": truncated,
    }


def _parse_pdf_page_spec(pages_spec: str) -> Optional[List[int]]:
    # Converts 1-based page spec like '1-3,5' into 0-based page indices for pymupdf4llm
    clean: str = str(pages_spec or "").strip()
    if not clean:
        return None
    indices: List[int] = []
    seen: Set[int] = set()
    for part in clean.split(","):
        token: str = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            try:
                start_p: int = max(1, int(bounds[0].strip()))
                end_p: int = max(start_p, int(bounds[1].strip()))
                for p_num in range(start_p, min(end_p, start_p + 200) + 1):
                    idx: int = p_num - 1
                    if idx not in seen:
                        seen.add(idx)
                        indices.append(idx)
            except ValueError:
                continue
        else:
            try:
                idx = max(1, int(token)) - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
            except ValueError:
                continue
    return indices if indices else None


def extract_pdf_markdown(pdf_path: str, pages: str = "", max_chars: int = 16000) -> Dict[str, Any]:
    # Extracts clean Markdown from a PDF file using PyMuPDF4LLM
    rel_path: str = to_ethorax_relative_path(pdf_path)
    resolved: Path = resolve_ethorax_path(rel_path)
    if not resolved.is_file():
        return {
            "status": "error",
            "pdf_path": rel_path,
            "message": f"PDF file not found on disk: '{rel_path}'",
        }

    try:
        import pymupdf4llm
    except ImportError:
        notify_missing_dependency("pymupdf4llm", feature_name="Chat PDF Markdown reader")
        return {
            "status": "error",
            "pdf_path": rel_path,
            "message": "Missing Python library 'pymupdf4llm'. Run: pip install pymupdf4llm",
        }

    page_list: Optional[List[int]] = _parse_pdf_page_spec(pages)
    start_ts: float = time.time()
    try:
        if page_list is not None:
            md_text: str = str(pymupdf4llm.to_markdown(str(resolved), pages=page_list) or "").strip()
        else:
            md_text = str(pymupdf4llm.to_markdown(str(resolved)) or "").strip()
    except Exception as exc:
        logger.error(f"[PDF Reader] PyMuPDF4LLM failed reading '{rel_path}': {exc}")
        return {
            "status": "error",
            "pdf_path": rel_path,
            "message": f"Failed to extract PDF Markdown: {exc}",
        }

    cap: int = max(1000, min(60000, int(max_chars or 16000)))
    truncated: bool = len(md_text) > cap
    if truncated:
        md_text = md_text[:cap].rstrip() + "\n\n...(PDF content truncated; specify 'pages' to inspect further pages)..."

    elapsed_ms: float = (time.time() - start_ts) * 1000.0
    logger.info(f"[PDF Reader] Extracted {len(md_text)} chars from '{rel_path}' in {elapsed_ms:.0f}ms")
    return {
        "status": "success",
        "pdf_path": rel_path,
        "filename": resolved.name,
        "truncated": truncated,
        "markdown": md_text or "(PDF contains no extractable text.)",
    }
