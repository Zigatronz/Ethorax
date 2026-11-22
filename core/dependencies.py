from __future__ import annotations
import importlib.util
import sys
import threading
from typing import Dict, List, Optional, Set, Tuple
from core.logger import logger


# Maps pip distribution names from requirements.txt to (import_module_name, feature_description, platform_filter)
REQUIRED_PACKAGES: List[Tuple[str, str, str, str]] = [
    ("PySide6", "PySide6", "Desktop GUI framework", "all"),
    ("cryptography", "cryptography", "Peer-to-Peer Mesh AES-128-GCM encryption", "all"),
    ("discord.py", "discord", "Discord Bot extension", "all"),
    ("openmeteo-requests", "openmeteo_requests", "Weather Forecast extension", "all"),
    ("requests-cache", "requests_cache", "Weather Forecast HTTP caching", "all"),
    ("retry-requests", "retry_requests", "Weather Forecast HTTP retries", "all"),
    ("curl_cffi", "curl_cffi", "Webpage reader & Deep Research fetcher", "all"),
    ("trafilatura", "trafilatura", "Webpage Markdown extraction", "all"),
    ("markdown", "markdown", "Rich Markdown chat rendering", "all"),
    ("icmplib", "icmplib", "Unprivileged LAN peer discovery", "all"),
    ("getmac", "getmac", "LAN peer MAC address lookup", "all"),
    ("geopy", "geopy", "Weather Nominatim address geocoding", "all"),
    ("neonize", "neonize", "WhatsApp Bot extension (Neonize)", "all"),
    ("pymupdf4llm", "pymupdf4llm", "Chat PDF Markdown reader", "all"),
    ("qrcode", "qrcode", "WhatsApp QR code login rendering", "all"),
    ("stop-words", "stop_words", "English stopword filtering", "all"),
    ("python-xlib", "Xlib", "Linux X11 global hotkey listener", "linux"),
]

# Tracks packages already notified in this session to prevent duplicate toast floods
_NOTIFIED_PACKAGES: Set[str] = set()
_NOTIFY_LOCK: threading.Lock = threading.Lock()


def find_missing_dependencies() -> List[Dict[str, str]]:
    # Inspects installed Python packages without importing heavy modules using importlib.util.find_spec
    missing: List[Dict[str, str]] = []
    for pip_name, module_name, feature_desc, plat_filter in REQUIRED_PACKAGES:
        if plat_filter == "linux" and not sys.platform.startswith("linux"):
            continue
        if plat_filter == "win32" and sys.platform != "win32":
            continue
        try:
            spec = importlib.util.find_spec(module_name)
        except Exception:
            spec = None
        if spec is None:
            missing.append({
                "pip_name": pip_name,
                "module_name": module_name,
                "feature": feature_desc,
            })
    return missing


def notify_missing_dependency(
    pip_package: str,
    feature_name: str = "",
    extra_packages: Optional[List[str]] = None,
    force: bool = False,
) -> None:
    # Logs and displays an error notification when a required Python library is missing
    clean_pkg: str = str(pip_package or "").strip()
    if not clean_pkg:
        return

    key: str = clean_pkg.lower()
    with _NOTIFY_LOCK:
        if not force and key in _NOTIFIED_PACKAGES:
            return
        _NOTIFIED_PACKAGES.add(key)

    pkg_list: List[str] = [clean_pkg]
    for extra in list(extra_packages or []):
        extra_str: str = str(extra or "").strip()
        if extra_str and extra_str not in pkg_list:
            pkg_list.append(extra_str)

    install_cmd: str = f"pip install {' '.join(pkg_list)}"
    feature_suffix: str = f" ({feature_name})" if feature_name else ""
    err_msg: str = (
        f"Missing Python library '{clean_pkg}'{feature_suffix}. "
        f"Run: {install_cmd} or pip install -r requirements.txt"
    )
    logger.error(f"[Dependencies] {err_msg}")

    try:
        from core.notification import notification_manager
        notification_manager.notify(
            title=f"Missing Library: {clean_pkg}",
            message=err_msg,
            level="error",
            duration_ms=8000,
        )
    except Exception as exc:
        logger.debug(f"[Dependencies] Could not dispatch missing library toast: {exc}")


def check_and_notify_startup_dependencies() -> List[Dict[str, str]]:
    # Scans all packages from requirements.txt on startup and notifies the user if any are missing
    missing: List[Dict[str, str]] = find_missing_dependencies()
    if not missing:
        logger.debug("[Dependencies] All required Python libraries from requirements.txt are installed.")
        return []

    missing_names: List[str] = [item["pip_name"] for item in missing]
    with _NOTIFY_LOCK:
        for pkg in missing_names:
            _NOTIFIED_PACKAGES.add(pkg.lower())

    summary_list: str = ", ".join(missing_names[:6])
    if len(missing_names) > 6:
        summary_list = f"{summary_list} (+{len(missing_names) - 6} more)"

    err_msg: str = (
        f"Missing {len(missing_names)} library(ies): {summary_list}. "
        "Run 'pip install -r requirements.txt' to enable all features."
    )
    logger.error(f"[Dependencies] {err_msg}")

    try:
        from core.notification import notification_manager
        notification_manager.notify(
            title="Missing Python Dependencies",
            message=err_msg,
            level="error",
            duration_ms=9000,
        )
    except Exception as exc:
        logger.debug(f"[Dependencies] Startup missing dependency toast skipped: {exc}")

    return missing
