from __future__ import annotations

import importlib.util
import re
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
import requests

from core.dependencies import notify_missing_dependency
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager

EXT_ID: str = "file_centipede"
EXT_NAME: str = "File Centipede"

WINDOW_CLASS: str = "Qt51519QWindowIcon"
WINDOW_TITLE: str = "File Centipede - Activation code"
ACTIVATION_PAGE_URL: str = "https://filecxx.com/en_US/activation_code.html"
TEXT_FIELD_POS: Tuple[int, int] = (277, 119)
OK_BUTTON_POS: Tuple[int, int] = (570, 378)


def _check_dependencies() -> Optional[str]:
    missing: List[str] = []
    checks: List[Tuple[str, str]] = [("requests", "requests")]
    if sys.platform == "win32":
        checks.extend([("pywin32", "win32gui"), ("pywinauto", "pywinauto")])

    for pip_name, mod_name in checks:
        try:
            spec = importlib.util.find_spec(mod_name)
        except Exception:
            spec = None
        if spec is None:
            missing.append(pip_name)

    if not missing:
        return None

    notify_missing_dependency(
        missing[0],
        EXT_NAME,
        extra_packages=missing[1:],
    )
    return (
        f"Missing required library(ies) for {EXT_NAME}: {', '.join(missing)}. "
        f"Run: pip install {' '.join(missing)}"
    )


def _is_activate_window_open() -> int:
    import win32gui

    hwnd: int = int(win32gui.FindWindow(WINDOW_CLASS, WINDOW_TITLE) or 0)
    return hwnd


def _is_user_active_use_mouse(test_delay: float = 2.0) -> bool:
    import win32api

    start_pos: Tuple[int, int] = win32api.GetCursorPos()
    time.sleep(max(0.0, float(test_delay)))
    end_pos: Tuple[int, int] = win32api.GetCursorPos()
    return start_pos != end_pos


def _scrape_file_centipede_keys() -> Dict[int, Dict[str, Any]]:
    headers: Dict[str, str] = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }
    response = requests.get(ACTIVATION_PAGE_URL, headers=headers, timeout=10)
    response.raise_for_status()

    pattern: str = (
        r"(\d{4}-\d{2}-\d{2}\s\d{2}:\d{2}:\d{2}\s-\s"
        r"\d{4}-\d{2}-\d{2}\s\d{2}:\d{2}:\d{2})\s+([A-Za-z0-9_\-]+)"
    )
    matches: List[Tuple[str, str]] = re.findall(pattern, response.text)
    if not matches:
        raise RuntimeError("No activation keys found on the File Centipede activation page.")

    dict_keys: Dict[int, Dict[str, Any]] = {}
    for idx, (date_range, key) in enumerate(matches):
        parts: List[str] = date_range.split(" - ")
        dict_keys[idx] = {
            "start": datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S"),
            "end": datetime.strptime(parts[1], "%Y-%m-%d %H:%M:%S"),
            "key": key.strip(),
        }
    return dict_keys


def _get_key_in_date(dict_keys: Dict[int, Dict[str, Any]], target_date: datetime) -> Optional[str]:
    for entry in dict_keys.values():
        if entry["start"] <= target_date <= entry["end"]:
            return str(entry["key"])
    return None


def _enter_activation_key(hwnd: int, key: str) -> None:
    import win32api
    import win32con
    import win32gui
    from pywinauto.keyboard import send_keys

    original_mouse_pos: Tuple[int, int] = win32api.GetCursorPos()

    try:
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.3)

        field_screen_pos: Tuple[int, int] = win32gui.ClientToScreen(hwnd, TEXT_FIELD_POS)
        ok_screen_pos: Tuple[int, int] = win32gui.ClientToScreen(hwnd, OK_BUTTON_POS)

        win32api.SetCursorPos(field_screen_pos)
        time.sleep(0.05)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(0.2)

        win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
        time.sleep(0.05)
        win32api.keybd_event(ord("A"), 0, 0, 0)
        win32api.keybd_event(ord("A"), 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.05)
        win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.05)
        win32api.keybd_event(win32con.VK_BACK, 0, 0, 0)
        win32api.keybd_event(win32con.VK_BACK, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.1)

        for _ in range(60):
            win32gui.SendMessage(hwnd, win32con.WM_KEYDOWN, win32con.VK_BACK, 0)
        time.sleep(0.1)

        for char in key:
            win32gui.SendMessage(hwnd, win32con.WM_CHAR, ord(char), 0)
            time.sleep(0.01)
        time.sleep(0.3)

        win32api.SetCursorPos(ok_screen_pos)
        time.sleep(0.05)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        time.sleep(0.25)
        send_keys("{SPACE}")
    finally:
        win32api.SetCursorPos(original_mouse_pos)


def on_active() -> None:
    # Lifecycle hook called when the extension is enabled or on Ethorax startup
    get_userdata_path(EXT_ID)
    logger.info(f"{EXT_NAME} extension activated.")


def on_deactive() -> None:
    # Lifecycle hook called when the extension is disabled or on Ethorax exit
    logger.info(f"{EXT_NAME} extension deactivated.")


def activate_file_centipede(skip_if_mouse_active: bool = True, **kwargs: Any) -> Dict[str, Any]:
    # Tool function matched directly by function.name in extension.json
    _ = kwargs
    try:
        if sys.platform != "win32":
            msg: str = f"{EXT_NAME} activation automation is supported on Windows only."
            logger.warning(f"[{EXT_ID}] {msg}")
            return {"status": "error", "message": msg}

        dep_err: Optional[str] = _check_dependencies()
        if dep_err is not None:
            return {"status": "error", "message": dep_err}

        hwnd: int = _is_activate_window_open()
        if not hwnd:
            msg = f"Target window '{WINDOW_TITLE}' is not open."
            logger.info(f"[{EXT_ID}] {msg}")
            notification_manager.notify(
                title=EXT_NAME,
                message=msg,
                level="warning",
                duration_ms=5000,
            )
            return {"status": "error", "message": msg}

        keys: Dict[int, Dict[str, Any]] = _scrape_file_centipede_keys()
        active_key: Optional[str] = _get_key_in_date(keys, datetime.now())
        if not active_key:
            msg = "No activation key found for the current date."
            logger.warning(f"[{EXT_ID}] {msg}")
            notification_manager.notify(
                title=EXT_NAME,
                message=msg,
                level="warning",
                duration_ms=5000,
            )
            return {"status": "error", "message": msg}

        if skip_if_mouse_active and _is_user_active_use_mouse(2.0):
            msg = "User mouse movement detected; skipped File Centipede activation."
            logger.info(f"[{EXT_ID}] {msg}")
            notification_manager.notify(
                title=EXT_NAME,
                message=msg,
                level="notify",
                duration_ms=5000,
            )
            return {"status": "skipped", "message": msg}

        _enter_activation_key(hwnd, active_key)
        success_msg: str = "Entered current File Centipede activation code."
        logger.info(f"[{EXT_ID}] {success_msg}")
        notification_manager.notify(
            title=EXT_NAME,
            message=success_msg,
            level="notify",
            duration_ms=5000,
        )
        return {
            "status": "success",
            "message": success_msg,
        }
    except Exception as exc:
        err_msg: str = f"Failed to activate File Centipede: {exc}"
        logger.error(f"[{EXT_ID}] {err_msg}")
        notification_manager.notify(
            title=EXT_NAME,
            message=err_msg[:220],
            level="error",
            duration_ms=6000,
        )
        return {"status": "error", "message": err_msg}


def execute(**kwargs: Any) -> Dict[str, Any]:
    # Primary fallback entrypoint called if no exact <tool_name> function exists
    return activate_file_centipede(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    # Secondary fallback alias expected by ToolExtractor
    return execute(**kwargs)
