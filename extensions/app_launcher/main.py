from __future__ import annotations
import configparser
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager
from core.prompt_overlay import prompt_overlay, score_word_and_char_match


EXT_ID: str = "app_launcher"
DISPLAY_NAME: str = "App Launcher"

BLOCKED_NAME_KEYWORDS: Tuple[str, ...] = (
    "uninstall",
    "readme",
    "license",
    "release notes",
    "documentation",
    "help",
    "more...",
)


def _config_file() -> Path:
    return get_userdata_path(EXT_ID) / "config.json"


def _load_config() -> Dict[str, Any]:
    cfg_path: Path = _config_file()
    default_cfg: Dict[str, Any] = {
        "custom_apps": {},
        "noise_keywords": list(BLOCKED_NAME_KEYWORDS),
    }
    if not cfg_path.is_file():
        return default_cfg
    try:
        with open(cfg_path, "r", encoding="utf-8") as fh:
            raw: Any = json.load(fh)
        if not isinstance(raw, dict):
            return default_cfg
        custom_apps: Dict[str, str] = {
            str(k).strip(): str(v).strip()
            for k, v in dict(raw.get("custom_apps") or {}).items()
            if str(k).strip() and str(v).strip()
        }
        raw_noise = raw.get("noise_keywords")
        if isinstance(raw_noise, list):
            noise_keywords: List[str] = [
                str(item).strip().lower()
                for item in raw_noise
                if str(item).strip()
            ]
        else:
            noise_keywords = list(BLOCKED_NAME_KEYWORDS)
        return {
            "custom_apps": custom_apps,
            "noise_keywords": noise_keywords,
        }
    except Exception as exc:
        logger.warning(f"[AppLauncher] Failed to read config.json: {exc}")
        return default_cfg


def _save_config(cfg: Dict[str, Any]) -> None:
    cfg_path: Path = _config_file()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=4, ensure_ascii=False)


def _is_blocked_name(name: str, noise_keywords: List[str]) -> bool:
    low_name: str = str(name or "").strip().lower()
    if not low_name:
        return True
    for kw in noise_keywords:
        clean_kw: str = str(kw or "").strip().lower()
        if clean_kw and clean_kw in low_name:
            return True
    return False


def scan_programs(noise_keywords: Optional[List[str]] = None) -> Dict[str, str]:
    # Scans installed desktop applications on Windows (.lnk Start Menu) and Linux (.desktop entries)
    active_noise: List[str] = (
        list(noise_keywords)
        if noise_keywords is not None
        else list(_load_config().get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    )
    apps: Dict[str, str] = {}

    if sys.platform == "win32":
        start_menu_paths: List[str] = [
            os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        ]
        for base_path in start_menu_paths:
            if not base_path or not os.path.exists(base_path):
                continue
            for root, _, files in os.walk(base_path):
                for file_name in files:
                    if file_name.lower().endswith(".lnk"):
                        app_name: str = os.path.splitext(file_name)[0].strip()
                        if not _is_blocked_name(app_name, active_noise):
                            apps[app_name] = os.path.join(root, file_name)

    elif sys.platform.startswith("linux"):
        desktop_paths: List[str] = [
            "/usr/share/applications",
            "/usr/local/share/applications",
            "/var/lib/snapd/desktop/applications",
            "/var/lib/flatpak/exports/share/applications",
            os.path.expanduser("~/.local/share/applications"),
        ]
        for base_path in desktop_paths:
            if not os.path.exists(base_path):
                continue
            for root, _, files in os.walk(base_path):
                for file_name in files:
                    if not file_name.endswith(".desktop"):
                        continue
                    full_path: str = os.path.join(root, file_name)
                    parser: configparser.ConfigParser = configparser.ConfigParser(interpolation=None)
                    try:
                        parser.read(full_path, encoding="utf-8")
                        if "Desktop Entry" not in parser:
                            continue
                        entry = parser["Desktop Entry"]
                        if entry.get("NoDisplay", "false").lower() == "true":
                            continue
                        if entry.get("Hidden", "false").lower() == "true":
                            continue
                        if entry.get("Type") != "Application":
                            continue

                        app_name = str(entry.get("Name", "")).strip()
                        exec_cmd: str = str(entry.get("Exec", "")).strip()
                        if app_name and exec_cmd and not _is_blocked_name(app_name, active_noise):
                            clean_cmd: str = re.sub(r"%[fFuUdDnNickvm]", "", exec_cmd).strip()
                            if clean_cmd:
                                apps[app_name] = clean_cmd
                    except Exception:
                        continue

    return apps


def _get_all_apps() -> Dict[str, str]:
    # Merges scanned OS applications with manually registered custom apps (custom entries take precedence)
    cfg: Dict[str, Any] = _load_config()
    noise_keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    merged: Dict[str, str] = scan_programs(noise_keywords=noise_keywords)
    for custom_name, custom_cmd in dict(cfg.get("custom_apps") or {}).items():
        merged[custom_name] = custom_cmd
    return merged


def _launch_command(app_name: str, command: str) -> Tuple[bool, str]:
    # Launches an application cleanly in a detached process on Windows or Linux
    target: str = str(command or "").strip()
    if not target:
        return False, f"Empty launch command for '{app_name}'."

    try:
        if sys.platform == "win32":
            if os.path.exists(target):
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(
                    target,
                    shell=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        else:
            args: List[str] = shlex.split(target)
            subprocess.Popen(
                args,
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        logger.info(f"[AppLauncher] Launched '{app_name}' -> {target}")
        return True, f"Launched '{app_name}'."
    except Exception as exc:
        logger.error(f"[AppLauncher] Failed to launch '{app_name}' ({target}): {exc}")
        return False, f"Failed to launch '{app_name}': {exc}"


def _resolve_app_match(query: str, apps: Dict[str, str]) -> Optional[Tuple[str, str]]:
    clean_q: str = str(query or "").strip()
    if not clean_q:
        return None
    low_q: str = clean_q.lower()
    for name, cmd in apps.items():
        if name.lower() == low_q:
            return name, cmd

    best_score: float = 0.0
    best_pair: Optional[Tuple[str, str]] = None
    for name, cmd in apps.items():
        sc: float = score_word_and_char_match(clean_q, name)
        if sc > best_score:
            best_score = sc
            best_pair = (name, cmd)
    if best_score > 0.0 and best_pair is not None:
        return best_pair
    return None


def on_active() -> None:
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) activated.")


def on_deactive() -> None:
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) deactivated.")


def app_launch(app: Optional[str] = None) -> Dict[str, Any]:
    # Launches an app by name, or spawns Prompt Overlay picker when app is null/omitted
    apps: Dict[str, str] = _get_all_apps()
    clean_app: str = str(app or "").strip()

    if not clean_app:
        sorted_names: List[str] = sorted(apps.keys(), key=lambda s: s.lower())
        if not sorted_names:
            return {
                "status": "error",
                "message": "No installed or registered applications were found.",
            }

        def _on_pick(selected_name: str) -> None:
            picked: str = str(selected_name or "").strip()
            if not picked:
                return
            current_apps: Dict[str, str] = _get_all_apps()
            match = _resolve_app_match(picked, current_apps)
            if match is None:
                notification_manager.notify(
                    title="App Launcher",
                    message=f"Application '{picked}' not found.",
                    level="warning",
                )
                return
            ok, msg = _launch_command(match[0], match[1])
            if not ok:
                notification_manager.notify(
                    title="App Launch Failed",
                    message=msg,
                    level="error",
                )

        prompt_overlay.enqueue_dialog(
            title="Launch Application",
            choices=sorted_names,
            callback=_on_pick,
            placeholder="Type an application name to launch...",
            show_all_on_empty=True,
        )
        return {
            "status": "success",
            "action": "quick_launch_picker",
            "available_count": len(sorted_names),
            "message": f"Opened Prompt Overlay picker with {len(sorted_names)} applications.",
        }

    match = _resolve_app_match(clean_app, apps)
    if match is None:
        return {
            "status": "error",
            "message": f"No application matching '{clean_app}' was found.",
        }

    matched_name, matched_cmd = match
    ok, msg = _launch_command(matched_name, matched_cmd)
    return {
        "status": "success" if ok else "error",
        "app": matched_name,
        "command": matched_cmd,
        "message": msg,
    }


def app_list() -> Dict[str, Any]:
    apps: Dict[str, str] = _get_all_apps()
    sorted_names: List[str] = sorted(apps.keys(), key=lambda s: s.lower())
    return {
        "status": "success",
        "count": len(sorted_names),
        "apps": [{"name": name, "command": apps[name]} for name in sorted_names],
    }


def app_search(q: str, n: int = 10) -> Dict[str, Any]:
    query: str = str(q or "").strip()
    if not query:
        return {"status": "error", "message": "Search query 'q' cannot be empty."}
    try:
        limit: int = max(1, min(100, int(n or 10)))
    except Exception:
        limit = 10

    apps: Dict[str, str] = _get_all_apps()
    scored: List[Tuple[float, str, str]] = []
    for name, cmd in apps.items():
        sc: float = score_word_and_char_match(query, name)
        if sc > 0.0:
            scored.append((sc, name, cmd))
    scored.sort(key=lambda item: (-item[0], item[1].lower()))
    top_items = [
        {"name": name, "command": cmd, "score": round(sc, 2)}
        for sc, name, cmd in scored[:limit]
    ]
    return {
        "status": "success",
        "query": query,
        "count": len(top_items),
        "results": top_items,
    }


def app_register(name: str, command: str) -> Dict[str, Any]:
    clean_name: str = str(name or "").strip()
    clean_cmd: str = str(command or "").strip()
    if not clean_name or not clean_cmd:
        return {"status": "error", "message": "Both 'name' and 'command' are required."}
    cfg: Dict[str, Any] = _load_config()
    custom_apps: Dict[str, str] = dict(cfg.get("custom_apps") or {})
    custom_apps[clean_name] = clean_cmd
    cfg["custom_apps"] = custom_apps
    _save_config(cfg)
    logger.info(f"[AppLauncher] Registered custom app '{clean_name}' -> {clean_cmd}")
    return {
        "status": "success",
        "name": clean_name,
        "command": clean_cmd,
        "message": f"Registered application '{clean_name}'.",
    }


def app_unregister(name: str) -> Dict[str, Any]:
    clean_name: str = str(name or "").strip()
    if not clean_name:
        return {"status": "error", "message": "Application 'name' is required."}
    cfg: Dict[str, Any] = _load_config()
    custom_apps: Dict[str, str] = dict(cfg.get("custom_apps") or {})
    target_key: Optional[str] = None
    for existing in custom_apps.keys():
        if existing.lower() == clean_name.lower():
            target_key = existing
            break
    if target_key is None:
        return {
            "status": "error",
            "message": f"Manually registered application '{clean_name}' not found.",
        }
    custom_apps.pop(target_key, None)
    cfg["custom_apps"] = custom_apps
    _save_config(cfg)
    logger.info(f"[AppLauncher] Unregistered custom app '{target_key}'")
    return {
        "status": "success",
        "name": target_key,
        "message": f"Unregistered application '{target_key}'.",
    }


def app_noise_keyword_list() -> Dict[str, Any]:
    cfg: Dict[str, Any] = _load_config()
    keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    return {
        "status": "success",
        "count": len(keywords),
        "keywords": keywords,
    }


def app_noise_keyword_add(key: str) -> Dict[str, Any]:
    clean_key: str = str(key or "").strip().lower()
    if not clean_key:
        return {"status": "error", "message": "Noise keyword 'key' cannot be empty."}
    cfg: Dict[str, Any] = _load_config()
    keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    if clean_key not in keywords:
        keywords.append(clean_key)
        cfg["noise_keywords"] = keywords
        _save_config(cfg)
    return {
        "status": "success",
        "key": clean_key,
        "keywords": keywords,
        "message": f"Added noise keyword '{clean_key}'.",
    }


def app_noise_keyword_remove(key: str) -> Dict[str, Any]:
    clean_key: str = str(key or "").strip().lower()
    if not clean_key:
        return {"status": "error", "message": "Noise keyword 'key' cannot be empty."}
    cfg: Dict[str, Any] = _load_config()
    keywords: List[str] = list(cfg.get("noise_keywords", list(BLOCKED_NAME_KEYWORDS)))
    if clean_key not in keywords:
        return {
            "status": "error",
            "message": f"Noise keyword '{clean_key}' is not in the filter list.",
        }
    keywords = [k for k in keywords if k != clean_key]
    cfg["noise_keywords"] = keywords
    _save_config(cfg)
    return {
        "status": "success",
        "key": clean_key,
        "keywords": keywords,
        "message": f"Removed noise keyword '{clean_key}'.",
    }


def execute(**kwargs: Any) -> Dict[str, Any]:
    return app_launch(app=kwargs.get("app"))


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
