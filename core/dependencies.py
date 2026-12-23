from __future__ import annotations
import importlib.metadata
import importlib.util
import os
from pathlib import Path
import re
import sys
import threading
from typing import Any, Dict, List, Optional, Set, Tuple
from core.logger import logger


# Maps pip distribution names from requirements.txt to (import_module_name, feature_description, platform_filter)
REQUIRED_PACKAGES: List[Tuple[str, str, str, str]] = [
    ("PySide6", "PySide6", "Desktop GUI framework", "all"),
    ("requests", "requests", "HTTP client for Workspace RAD and network integrations", "all"),
    ("psutil", "psutil", "Core process monitoring, suspend/resume, close/kill, and Process Guard", "all"),
    ("Pillow", "PIL", "Image inspection and OCR fallback support", "all"),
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
    ("send2trash", "send2trash", "Non-destructive OS Trash / Recycle Bin file deletion", "all"),
    ("python-xlib", "Xlib", "Linux X11 global hotkey listener", "linux"),
]

# Maps common PyPI distribution names to their Python import module names as a fallback check
KNOWN_DIST_TO_MODULE: Dict[str, str] = {
    "pillow": "PIL",
    "pillow-heif": "pillow_heif",
    "pillow-avif-plugin": "pillow_avif",
    "pillow-jxl-plugin": "pillow_jxl",
    "pymupdf": "fitz",
    "pywebview": "webview",
    "opencv-python": "cv2",
    "opencv-python-headless": "cv2",
    "opencv-contrib-python": "cv2",
    "beautifulsoup4": "bs4",
    "scikit-learn": "sklearn",
    "scikit-image": "skimage",
    "python-dotenv": "dotenv",
    "pyyaml": "yaml",
    "python-docx": "docx",
    "python-pptx": "pptx",
    "pycryptodome": "Crypto",
    "discord.py": "discord",
    "python-xlib": "Xlib",
}

_REQ_NAME_RE: re.Pattern[str] = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
_ENV_MARKER_RE: re.Pattern[str] = re.compile(
    r"""^(sys_platform|platform_system|os_name)\s*(==|!=|in|not\s+in)\s*['"]([^'"]+)['"]$"""
)

# Tracks packages already notified in this session to prevent duplicate toast floods
_NOTIFIED_PACKAGES: Set[str] = set()
_NOTIFY_LOCK: threading.Lock = threading.Lock()


def _is_env_marker_satisfied(marker: str) -> bool:
    # Evaluates basic PEP 508 platform markers (sys_platform, platform_system, os_name)
    clean_marker: str = str(marker or "").strip()
    if not clean_marker:
        return True

    env_values: Dict[str, str] = {
        "sys_platform": sys.platform,
        "platform_system": "Windows" if sys.platform == "win32" else ("Darwin" if sys.platform == "darwin" else "Linux"),
        "os_name": os.name,
    }
    match = _ENV_MARKER_RE.match(clean_marker)
    if not match:
        return True

    var_name, op_str, target_val = match.group(1), re.sub(r"\s+", " ", match.group(2)), match.group(3)
    actual_val: str = env_values.get(var_name, "")
    if op_str == "==":
        return actual_val == target_val
    if op_str == "!=":
        return actual_val != target_val
    if op_str == "in":
        return actual_val in target_val
    if op_str == "not in":
        return actual_val not in target_val
    return True


def parse_requirements_file(req_path: Path) -> List[Dict[str, str]]:
    # Parses a pip requirements.txt file into normalized distribution names, specs, and guessed module names
    if not req_path.is_file():
        return []

    parsed: List[Dict[str, str]] = []
    seen_lower: Set[str] = set()
    try:
        raw_lines: List[str] = req_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except Exception as exc:
        logger.warning(f"[Dependencies] Could not read requirements file '{req_path}': {exc}")
        return []

    for raw_line in raw_lines:
        line: str = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Strip inline comments preceded by whitespace
        line = re.sub(r"\s+#.*$", "", line).strip()
        if not line or line.startswith("-"):
            continue
        if re.match(r"^[A-Za-z0-9+.-]+://", line):
            continue

        marker_part: str = ""
        if ";" in line:
            line, marker_part = line.split(";", 1)
            line = line.strip()
            if not _is_env_marker_satisfied(marker_part):
                continue

        if not line:
            continue

        # Remove extras bracket (e.g. 'uvicorn[standard]>=0.20' -> 'uvicorn>=0.20')
        no_extras: str = re.sub(r"\[[^\]]*\]", "", line).strip()
        name_match = _REQ_NAME_RE.match(no_extras)
        if not name_match:
            continue

        dist_name: str = name_match.group(1)
        dist_key: str = dist_name.lower().replace("_", "-")
        if dist_key in seen_lower:
            continue
        seen_lower.add(dist_key)

        module_guess: str = KNOWN_DIST_TO_MODULE.get(
            dist_key,
            KNOWN_DIST_TO_MODULE.get(dist_name.lower(), dist_name.replace("-", "_").replace(".", "_")),
        )
        parsed.append({
            "pip_name": dist_name,
            "spec": line,
            "module_name": module_guess,
        })

    return parsed


def _is_distribution_installed(pip_name: str, module_name: str = "") -> bool:
    # Verifies whether a PyPI package is installed via importlib.metadata first, then importlib.util.find_spec
    clean_pip: str = str(pip_name or "").strip()
    if clean_pip:
        try:
            importlib.metadata.distribution(clean_pip)
            return True
        except importlib.metadata.PackageNotFoundError:
            pass
        except Exception:
            pass

    candidates: List[str] = []
    norm_pip: str = clean_pip.lower().replace("_", "-")
    mapped_mod: str = KNOWN_DIST_TO_MODULE.get(norm_pip, KNOWN_DIST_TO_MODULE.get(clean_pip.lower(), ""))
    if mapped_mod:
        candidates.append(mapped_mod)
    if module_name:
        candidates.append(module_name)
    if clean_pip:
        candidates.append(clean_pip.replace("-", "_").replace(".", "_"))

    for mod in candidates:
        if not mod:
            continue
        try:
            if importlib.util.find_spec(mod) is not None:
                return True
        except Exception:
            continue

    return False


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
        f"Run: {install_cmd} or run the Ethorax setup script (core/requirements.txt)"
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


def find_missing_extension_dependencies(
    ext_id: Optional[str] = None,
    only_enabled: bool = True,
) -> List[Dict[str, Any]]:
    # Checks requirements.txt inside extensions/* folders for missing pip distributions
    try:
        from core.extension_manager import extension_manager
    except Exception as exc:
        logger.debug(f"[Dependencies] Could not import extension_manager: {exc}")
        return []

    manifests: Dict[str, Dict[str, Any]] = (
        extension_manager.get_enabled_extensions()
        if only_enabled
        else extension_manager.get_all_extensions()
    )

    results: List[Dict[str, Any]] = []
    for eid, manifest in manifests.items():
        if ext_id and eid != ext_id:
            continue
        folder_str: str = str(manifest.get("_folder", "")).strip()
        if not folder_str:
            continue
        ext_folder: Path = Path(folder_str)
        req_file: Path = ext_folder / "requirements.txt"
        if not req_file.is_file():
            continue

        reqs: List[Dict[str, str]] = parse_requirements_file(req_file)
        if not reqs:
            continue

        missing_items: List[Dict[str, str]] = [
            req
            for req in reqs
            if not _is_distribution_installed(req["pip_name"], req["module_name"])
        ]
        if missing_items:
            results.append({
                "ext_id": eid,
                "ext_name": str(manifest.get("name", eid)).strip() or eid,
                "folder_name": ext_folder.name,
                "requirements_path": str(req_file),
                "missing": missing_items,
            })

    return results


def check_and_notify_extension_dependencies(
    ext_id: Optional[str] = None,
    only_enabled: bool = True,
    force: bool = False,
) -> List[Dict[str, Any]]:
    # Audits extension requirements.txt files and notifies the user if required pip packages are missing
    ext_issues: List[Dict[str, Any]] = find_missing_extension_dependencies(
        ext_id=ext_id,
        only_enabled=only_enabled,
    )
    if not ext_issues:
        logger.debug("[Dependencies] All enabled extension requirements.txt dependencies are satisfied.")
        return []

    for issue in ext_issues:
        eid: str = str(issue["ext_id"])
        ext_name: str = str(issue["ext_name"])
        folder_name: str = str(issue["folder_name"])
        missing_list: List[Dict[str, str]] = list(issue["missing"])

        unnotified: List[Dict[str, str]] = []
        with _NOTIFY_LOCK:
            for item in missing_list:
                dedup_key: str = f"ext:{eid}:{item['pip_name'].lower()}"
                if force or dedup_key not in _NOTIFIED_PACKAGES:
                    _NOTIFIED_PACKAGES.add(dedup_key)
                    unnotified.append(item)

        if not unnotified:
            continue

        specs: List[str] = [item["spec"] for item in unnotified]
        summary_list: str = ", ".join(specs[:5])
        if len(specs) > 5:
            summary_list = f"{summary_list} (+{len(specs) - 5} more)"

        rel_req_path: str = f"extensions/{folder_name}/requirements.txt"
        err_msg: str = (
            f"Missing {len(unnotified)} pip package(s): {summary_list}. "
            f"Run: pip install -r {rel_req_path}"
        )
        logger.error(f"[Dependencies] [{ext_name}] {err_msg}")

        try:
            from core.notification import notification_manager
            notification_manager.notify(
                title=f"{ext_name}: Missing Dependencies",
                message=err_msg,
                level="error",
                duration_ms=9000,
            )
        except Exception as exc:
            logger.debug(f"[Dependencies] Extension missing dependency toast skipped for '{eid}': {exc}")

    return ext_issues


def check_and_notify_startup_dependencies() -> List[Dict[str, str]]:
    # Scans core requirements.txt and enabled extensions' requirements.txt on startup
    missing: List[Dict[str, str]] = find_missing_dependencies()
    if not missing:
        logger.debug("[Dependencies] All required Python libraries from core requirements.txt are installed.")
    else:
        missing_names: List[str] = [item["pip_name"] for item in missing]
        with _NOTIFY_LOCK:
            for pkg in missing_names:
                _NOTIFIED_PACKAGES.add(pkg.lower())

        summary_list: str = ", ".join(missing_names[:6])
        if len(missing_names) > 6:
            summary_list = f"{summary_list} (+{len(missing_names) - 6} more)"

        err_msg: str = (
            f"Missing {len(missing_names)} library(ies): {summary_list}. "
            "Run the Ethorax setup script or 'pip install -r core/requirements.txt' to enable all features."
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

    # Also inspect requirements.txt inside every enabled extension folder
    check_and_notify_extension_dependencies(only_enabled=True)
    return missing
