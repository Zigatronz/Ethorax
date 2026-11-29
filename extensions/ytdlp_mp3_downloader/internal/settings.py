from __future__ import annotations
from pathlib import Path
from typing import Any, Dict

from .logger import get_logger

logger = get_logger(__name__)

EXT_ID: str = "ytdlp_mp3_downloader"


def get_extension_userdata_dir() -> Path:
    try:
        from core.extension_manager import get_userdata_path

        base_dir: Path = get_userdata_path(EXT_ID)
    except ImportError:
        ethorax_root: Path = Path(__file__).resolve().parent.parent.parent.parent
        base_dir = ethorax_root / "userdata" / "extensions" / EXT_ID
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir


def get_download_folder() -> Path:
    download_dir: Path = get_extension_userdata_dir() / "download"
    download_dir.mkdir(parents=True, exist_ok=True)
    return download_dir


def get_cookie_file_path() -> Path:
    return get_extension_userdata_dir() / "cookies.txt"


def _resolve_ethorax_slm_config() -> Dict[str, Any]:
    base_url: str = "http://127.0.0.1:11434"
    model_name: str = ""
    try:
        from core.settings import get_configured_slm_model, get_ollama_base_url, load_settings

        eth_settings: Dict[str, Any] = load_settings()
        base_url = get_ollama_base_url(eth_settings).rstrip("/")
        model_name = get_configured_slm_model(eth_settings).strip()
    except Exception as exc:
        logger.warning(f"Failed to read Ethorax Ollama SLM settings: {exc}")

    return {
        "base_url": base_url,
        "model": model_name,
        "keep_alive": "5m",
        "timeout": 60,
    }


def _resolve_ethorax_searxng_config() -> Dict[str, Any]:
    searx_enabled: bool = False
    searx_url: str = ""
    try:
        from core.settings import load_settings

        eth_settings: Dict[str, Any] = load_settings()
        searx_enabled = bool(eth_settings.get("searxng_enabled", False))
        searx_url = str(eth_settings.get("searxng_url", "") or "").strip().rstrip("/")
    except Exception as exc:
        logger.warning(f"Failed to read Ethorax SearXNG settings: {exc}")

    try:
        from core.searxng import searxng_manager

        if searxng_manager.is_available():
            active_url: str = str(searxng_manager.get_active_url() or "").strip().rstrip("/")
            if active_url:
                searx_url = active_url
                searx_enabled = True
    except Exception as exc:
        logger.debug(f"Ethorax searxng_manager lookup skipped: {exc}")

    return {
        "enabled": bool(searx_enabled and searx_url),
        "base_url": searx_url,
        "timeout": 10,
        "max_results": 5,
        "categories": "general",
    }


def get_settings() -> Dict[str, Any]:
    # Builds live runtime settings backed by Ethorax settings.json and isolated userdata storage
    download_dir: Path = get_download_folder()
    cookie_path: Path = get_cookie_file_path()
    return {
        "app": {
            "download_folder": str(download_dir),
            "max_log_lines": 1000,
        },
        "yt_downloader": {
            "cookie_file": str(cookie_path),
        },
        "slm": _resolve_ethorax_slm_config(),
        "searxng": _resolve_ethorax_searxng_config(),
    }
