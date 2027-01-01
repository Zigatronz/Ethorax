from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager

IS_WINDOWS: bool = sys.platform == "win32"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "dwell_ms": 250,
    "corner_size_px": 14,
}

TARGET_PROCESS_NAMES: Set[str] = {"rustyfiles.exe", "rustyfiles"}
PROCESS_CACHE_TTL_SEC: float = 1.5

TH32CS_SNAPPROCESS: int = 0x00000002
INVALID_HANDLE_VALUE: int = ctypes.c_void_p(-1).value or -1
MAX_PATH: int = 260

ALL_KEYBOARD_VKS: Tuple[int, ...] = tuple(range(0x08, 0xFF))

if IS_WINDOWS:
    USER32 = ctypes.WinDLL("user32", use_last_error=True)
    KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    try:
        DWMAPI = ctypes.WinDLL("dwmapi")
        # Ordinal 113 in dwmapi.dll is DwmpActivateLivePreview(fActivate, hWndPeek, hWndTopMost, uType, prcTrigger)
        _DWMP_LIVE_PREVIEW = DWMAPI[113]
        _DWMP_LIVE_PREVIEW.argtypes = (
            wintypes.BOOL,
            wintypes.HWND,
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_void_p,
        )
        _DWMP_LIVE_PREVIEW.restype = ctypes.HRESULT
    except Exception as _dwm_exc:
        DWMAPI = None
        _DWMP_LIVE_PREVIEW = None
        logger.warning(f"Corner Peek DwmpActivateLivePreview unavailable: {_dwm_exc}")

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ULONG_PTR),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * MAX_PATH),
        ]

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )

    KERNEL32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    KERNEL32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    KERNEL32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    KERNEL32.Process32FirstW.restype = wintypes.BOOL
    KERNEL32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    KERNEL32.Process32NextW.restype = wintypes.BOOL
    KERNEL32.CloseHandle.argtypes = (wintypes.HANDLE,)
    KERNEL32.CloseHandle.restype = wintypes.BOOL

    USER32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    USER32.GetCursorPos.restype = wintypes.BOOL
    USER32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    USER32.GetAsyncKeyState.restype = wintypes.SHORT
    USER32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    USER32.FindWindowW.restype = wintypes.HWND
    USER32.EnumDisplayMonitors.argtypes = (
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        MONITORENUMPROC,
        wintypes.LPARAM,
    )
    USER32.EnumDisplayMonitors.restype = wintypes.BOOL
else:
    USER32 = None
    KERNEL32 = None
    DWMAPI = None
    _DWMP_LIVE_PREVIEW = None

_ACTIVE_DWM_TYPE: int = 3
_RUSTYFILES_CACHE_TS: float = 0.0
_RUSTYFILES_CACHE_VAL: bool = False

def _is_rustyfiles_running(force_refresh: bool = False) -> bool:
    global _RUSTYFILES_CACHE_TS, _RUSTYFILES_CACHE_VAL
    if not IS_WINDOWS or KERNEL32 is None:
        return False

    now: float = time.monotonic()
    if not force_refresh and (now - _RUSTYFILES_CACHE_TS) < PROCESS_CACHE_TTL_SEC:
        return _RUSTYFILES_CACHE_VAL

    snapshot: Any = KERNEL32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        logger.warning(f"Corner Peek CreateToolhelp32Snapshot failed: winerr={ctypes.get_last_error()}")
        return _RUSTYFILES_CACHE_VAL

    found: bool = False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if KERNEL32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                exe_name: str = str(entry.szExeFile).strip().lower()
                if exe_name in TARGET_PROCESS_NAMES:
                    found = True
                    break
                if not KERNEL32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        KERNEL32.CloseHandle(snapshot)

    _RUSTYFILES_CACHE_TS = now
    _RUSTYFILES_CACHE_VAL = found
    return found

def _try_dwm_live_preview(activate: bool, peek_type: int = 3) -> bool:
    if not IS_WINDOWS or USER32 is None or _DWMP_LIVE_PREVIEW is None:
        return False
    try:
        tray_hwnd: Any = USER32.FindWindowW("Shell_TrayWnd", None)
        hr: int = int(_DWMP_LIVE_PREVIEW(bool(activate), None, tray_hwnd, int(peek_type), None))
        logger.debug(
            f"Corner Peek DwmpActivateLivePreview(activate={activate}, hWndPeek=None, "
            f"uType={peek_type}) -> hr={hex(hr & 0xFFFFFFFF)} (tray_hwnd={tray_hwnd})"
        )
        return hr == 0
    except Exception as exc:
        logger.debug(f"Corner Peek DwmpActivateLivePreview exception: {exc}")
        return False

def _engage_desktop_peek() -> bool:
    global _ACTIVE_DWM_TYPE
    for candidate_type in (3, 1):
        if _try_dwm_live_preview(True, peek_type=candidate_type):
            _ACTIVE_DWM_TYPE = candidate_type
            logger.debug(
                f"Corner Peek engaged via DwmpActivateLivePreview(True, hWndPeek=None, uType={candidate_type})."
            )
            return True
    return False

def _release_desktop_peek() -> bool:
    ok: bool = _try_dwm_live_preview(False, peek_type=_ACTIVE_DWM_TYPE)
    logger.debug(
        f"Corner Peek released via DwmpActivateLivePreview(False, uType={_ACTIVE_DWM_TYPE}): ok={ok}."
    )
    return ok

def _is_any_keyboard_key_pressed() -> bool:
    if not IS_WINDOWS or USER32 is None:
        return False
    get_state = USER32.GetAsyncKeyState
    for vk in ALL_KEYBOARD_VKS:
        if (get_state(vk) & 0x8000) != 0:
            return True
    return False

def _get_cursor_pos() -> Optional[Tuple[int, int]]:
    if not IS_WINDOWS or USER32 is None:
        return None
    pt = wintypes.POINT()
    if USER32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return None

def _get_all_monitor_rects() -> List[Tuple[int, int, int, int]]:
    rects: List[Tuple[int, int, int, int]] = []
    if not IS_WINDOWS or USER32 is None:
        return rects

    def _callback(
        _hmon: Any,
        _hdc: Any,
        lprc_monitor: Any,
        _lparam: Any,
    ) -> bool:
        r = lprc_monitor.contents
        rects.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
        return True

    enum_proc = MONITORENUMPROC(_callback)
    if not USER32.EnumDisplayMonitors(None, None, enum_proc, 0):
        logger.warning(f"Corner Peek EnumDisplayMonitors failed: winerr={ctypes.get_last_error()}")
    return rects

def _is_cursor_in_any_bottom_right_corner(
    x: int,
    y: int,
    monitor_rects: List[Tuple[int, int, int, int]],
    corner_size_px: int,
) -> bool:
    size: int = max(4, corner_size_px)
    for _left, _top, right, bottom in monitor_rects:
        if (right - size) <= x <= right and (bottom - size) <= y <= bottom:
            return True
    return False

class CornerPeekController:
    def __init__(self) -> None:
        self._lock: threading.RLock = threading.RLock()
        self._stop_event: threading.Event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._is_peeking: bool = False
        self._config: Dict[str, Any] = dict(DEFAULT_CONFIG)

    def _config_path(self) -> Path:
        return get_userdata_path() / "config.json"

    def _write_config_atomic(self, cfg: Dict[str, Any]) -> None:
        path: Path = self._config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path = path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(cfg, indent=4), encoding="utf-8")
        tmp_path.replace(path)

    def load_config(self) -> Dict[str, Any]:
        with self._lock:
            cfg: Dict[str, Any] = dict(DEFAULT_CONFIG)
            path: Path = self._config_path()
            if path.exists():
                try:
                    raw: Any = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        if isinstance(raw.get("enabled"), bool):
                            cfg["enabled"] = raw["enabled"]
                        if isinstance(raw.get("dwell_ms"), int):
                            cfg["dwell_ms"] = max(100, min(5000, raw["dwell_ms"]))
                        if isinstance(raw.get("corner_size_px"), int):
                            cfg["corner_size_px"] = max(4, min(64, raw["corner_size_px"]))
                except Exception as exc:
                    logger.warning(f"Corner Peek Desktop failed to read config, using defaults: {exc}")
            else:
                try:
                    self._write_config_atomic(cfg)
                except Exception as exc:
                    logger.warning(f"Corner Peek Desktop could not create default config.json: {exc}")
            self._config = cfg
            return dict(self._config)

    def save_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            cfg: Dict[str, Any] = dict(self._config)
            if "enabled" in updates and isinstance(updates["enabled"], bool):
                cfg["enabled"] = updates["enabled"]
            if "dwell_ms" in updates and isinstance(updates["dwell_ms"], int):
                cfg["dwell_ms"] = max(100, min(5000, updates["dwell_ms"]))
            if "corner_size_px" in updates and isinstance(updates["corner_size_px"], int):
                cfg["corner_size_px"] = max(4, min(64, updates["corner_size_px"]))

            self._write_config_atomic(cfg)
            self._config = cfg

            if not cfg["enabled"] and self._is_peeking:
                self._force_release_peek(reason="disabled_via_config")
            return dict(self._config)

    def get_config(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._config)

    def _force_release_peek(self, reason: str = "unspecified") -> None:
        with self._lock:
            if self._is_peeking:
                released_cleanly: bool = _release_desktop_peek()
                self._is_peeking = False
                logger.info(
                    f"Corner Peek Desktop ended (reason={reason}, released_cleanly={released_cleanly})."
                )

    def start(self) -> None:
        if not IS_WINDOWS:
            logger.warning(
                f"Corner Peek Desktop is Windows-only and will not function on '{sys.platform}'."
            )
            return
        with self._lock:
            cfg: Dict[str, Any] = self.load_config()
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._poll_loop,
                name="CornerPeekDesktopWorker",
                daemon=True,
            )
            self._thread.start()
            monitors: List[Tuple[int, int, int, int]] = _get_all_monitor_rects()
            rusty_running: bool = _is_rustyfiles_running(force_refresh=True)
            logger.info(
                f"Corner Peek Desktop worker started (monitors={monitors}, "
                f"dwell_ms={cfg['dwell_ms']}, corner_size_px={cfg['corner_size_px']}, "
                f"rustyfiles_running={rusty_running})."
            )

    def stop(self) -> None:
        self._stop_event.set()
        self._force_release_peek(reason="extension_stop")
        thread: Optional[threading.Thread] = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        self._thread = None

    def emergency_cleanup(self) -> None:
        self._force_release_peek(reason="process_exit")

    def _poll_loop(self) -> None:
        hover_start_ts: Optional[float] = None
        interrupted_until_exit: bool = False
        logged_missing_rusty_for_hover: bool = False
        cached_monitors: List[Tuple[int, int, int, int]] = _get_all_monitor_rects()
        last_monitor_refresh: float = time.monotonic()
        last_config_refresh: float = last_monitor_refresh

        try:
            while not self._stop_event.is_set():
                now: float = time.monotonic()
                if (now - last_config_refresh) >= 2.0:
                    self.load_config()
                    last_config_refresh = now

                cfg: Dict[str, Any] = self.get_config()
                if not cfg.get("enabled", True):
                    if self._is_peeking:
                        self._force_release_peek(reason="disabled")
                    hover_start_ts = None
                    interrupted_until_exit = False
                    logged_missing_rusty_for_hover = False
                    self._stop_event.wait(0.30)
                    continue

                if (now - last_monitor_refresh) >= 3.0 or not cached_monitors:
                    cached_monitors = _get_all_monitor_rects()
                    last_monitor_refresh = now

                pos: Optional[Tuple[int, int]] = _get_cursor_pos()
                if pos is None or not cached_monitors:
                    self._stop_event.wait(0.15)
                    continue

                dwell_sec: float = float(cfg.get("dwell_ms", 250)) / 1000.0
                base_size: int = int(cfg.get("corner_size_px", 14))
                active_size: int = (base_size + 10) if self._is_peeking else base_size
                in_corner: bool = _is_cursor_in_any_bottom_right_corner(
                    pos[0],
                    pos[1],
                    cached_monitors,
                    active_size,
                )

                if not in_corner:
                    if self._is_peeking:
                        self._force_release_peek(reason=f"cursor_left_corner_{pos}")
                    if hover_start_ts is not None:
                        logger.debug(f"Corner Peek hover cancelled before dwell at pos={pos}.")
                    hover_start_ts = None
                    interrupted_until_exit = False
                    logged_missing_rusty_for_hover = False
                    self._stop_event.wait(0.12)
                    continue

                # Lazy process check: only evaluate rustyfiles.exe when cursor is actually in a corner
                if not _is_rustyfiles_running(force_refresh=False):
                    if self._is_peeking:
                        self._force_release_peek(reason="rustyfiles_not_running")
                    if not logged_missing_rusty_for_hover:
                        logger.debug(
                            f"Corner Peek skipped at pos={pos}: rustyfiles.exe is not running."
                        )
                        logged_missing_rusty_for_hover = True
                    hover_start_ts = None
                    self._stop_event.wait(0.20)
                    continue

                logged_missing_rusty_for_hover = False

                if self._is_peeking:
                    if _is_any_keyboard_key_pressed():
                        self._force_release_peek(reason="keyboard_interrupt")
                        hover_start_ts = None
                        interrupted_until_exit = True
                    self._stop_event.wait(0.03)
                    continue

                if interrupted_until_exit:
                    self._stop_event.wait(0.08)
                    continue

                if _is_any_keyboard_key_pressed():
                    if hover_start_ts is not None:
                        logger.debug("Corner Peek dwell reset because keyboard is not idle.")
                    hover_start_ts = None
                    self._stop_event.wait(0.06)
                    continue

                if hover_start_ts is None:
                    hover_start_ts = now
                    logger.debug(
                        f"Corner Peek Step 1 (Enter corner): pos={pos}, waiting {cfg['dwell_ms']}ms."
                    )
                elif (now - hover_start_ts) >= dwell_sec:
                    with self._lock:
                        if (
                            not self._stop_event.is_set()
                            and not self._is_peeking
                            and _is_rustyfiles_running(force_refresh=True)
                        ):
                            if _engage_desktop_peek():
                                self._is_peeking = True
                                held_ms: int = int((now - hover_start_ts) * 1000.0)
                                logger.info(
                                    f"Corner Peek Desktop active at pos={pos} after {held_ms}ms."
                                )
                    hover_start_ts = None

                self._stop_event.wait(0.025)
        except Exception as exc:
            logger.error(f"Corner Peek Desktop poll loop crashed: {exc}", exc_info=True)
        finally:
            self._force_release_peek(reason="poll_loop_exit")

_controller: CornerPeekController = CornerPeekController()
atexit.register(_controller.emergency_cleanup)

def on_active() -> None:
    try:
        if not IS_WINDOWS:
            logger.warning(
                f"Corner Peek Desktop is Windows-only and will not function on '{sys.platform}'."
            )
            return
        _controller.start()
        logger.info("Corner Peek Desktop activated.")
    except Exception as exc:
        logger.error(f"Corner Peek Desktop failed on_active: {exc}", exc_info=True)

def on_deactive() -> None:
    try:
        if not IS_WINDOWS:
            return
        _controller.stop()
        logger.info("Corner Peek Desktop deactivated.")
    except Exception as exc:
        logger.error(f"Corner Peek Desktop failed on_deactive: {exc}", exc_info=True)

def toggle_corner_peek() -> Dict[str, Any]:
    try:
        if not IS_WINDOWS:
            logger.warning(
                f"Corner Peek Desktop is Windows-only and cannot run on '{sys.platform}'."
            )
            return {
                "status": "error",
                "message": "Corner Peek Desktop is Windows-only and will not function on this OS.",
            }
        current: Dict[str, Any] = _controller.load_config()
        new_state: bool = not bool(current.get("enabled", True))
        updated: Dict[str, Any] = _controller.save_config({"enabled": new_state})
        if new_state:
            _controller.start()
        state_label: str = "enabled" if new_state else "disabled"
        notification_manager.notify(
            title="Corner Peek Desktop",
            message=f"Bottom-right hover desktop peek is now {state_label}.",
            level="notify",
            duration_ms=5000,
        )
        return {
            "status": "success",
            "enabled": updated["enabled"],
            "config": updated,
            "message": f"Corner Peek Desktop {state_label}.",
        }
    except Exception as exc:
        logger.error(f"toggle_corner_peek failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}

def configure_corner_peek(
    enabled: Optional[bool] = None,
    dwell_ms: Optional[int] = None,
    corner_size_px: Optional[int] = None,
) -> Dict[str, Any]:
    try:
        if not IS_WINDOWS:
            logger.warning(
                f"Corner Peek Desktop is Windows-only and cannot run on '{sys.platform}'."
            )
            return {
                "status": "error",
                "message": "Corner Peek Desktop is Windows-only and will not function on this OS.",
            }
        _controller.load_config()
        updates: Dict[str, Any] = {}
        if enabled is not None:
            updates["enabled"] = bool(enabled)
        if dwell_ms is not None:
            updates["dwell_ms"] = int(dwell_ms)
        if corner_size_px is not None:
            updates["corner_size_px"] = int(corner_size_px)

        updated: Dict[str, Any] = _controller.save_config(updates)
        if updated.get("enabled", True):
            _controller.start()
        return {
            "status": "success",
            "config": updated,
            "message": (
                f"Corner Peek updated (enabled={updated['enabled']}, "
                f"dwell={updated['dwell_ms']}ms, corner={updated['corner_size_px']}px)."
            ),
        }
    except Exception as exc:
        logger.error(f"configure_corner_peek failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}

def execute(**kwargs: Any) -> Dict[str, Any]:
    if any(key in kwargs for key in ("enabled", "dwell_ms", "corner_size_px")):
        return configure_corner_peek(**kwargs)
    return toggle_corner_peek()

def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
