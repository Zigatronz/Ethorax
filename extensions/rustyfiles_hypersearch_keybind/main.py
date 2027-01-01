from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from core.logger import logger
from core.notification import notification_manager

IS_WINDOWS: bool = sys.platform == "win32"

WH_KEYBOARD_LL: int = 13
WM_KEYDOWN: int = 0x0100
WM_KEYUP: int = 0x0101
WM_SYSKEYDOWN: int = 0x0104
WM_SYSKEYUP: int = 0x0105
WM_QUIT: int = 0x0012
WM_APP_DISPATCH: int = 0x8001

INPUT_KEYBOARD: int = 1
KEYEVENTF_EXTENDEDKEY: int = 0x0001
KEYEVENTF_KEYUP: int = 0x0002
MAPVK_VK_TO_VSC: int = 0

VK_SPACE: int = 0x20
VK_LWIN: int = 0x5B
VK_RWIN: int = 0x5C
VK_CONTROL: int = 0x11
VK_MENU: int = 0x12
VK_SHIFT: int = 0x10
VK_R: int = 0x52
VK_DUMMY_MASK: int = 0xFF

INJECTED_SIGNATURE: int = 0x45544858

_hook_thread: Optional[threading.Thread] = None
_hook_thread_id: Optional[int] = None
_hook_ready_event: threading.Event = threading.Event()
_hook_active: bool = False
_swallow_next_space_up: bool = False
_state_lock: threading.Lock = threading.Lock()


if IS_WINDOWS:
    ULONG_PTR = ctypes.c_size_t

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("ki", KEYBDINPUT),
            ("mi", MOUSEINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("union",)
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int,
        HOOKPROC,
        wintypes.HINSTANCE,
        wintypes.DWORD,
    ]
    _user32.SetWindowsHookExW.restype = wintypes.HHOOK

    _user32.CallNextHookEx.argtypes = [
        wintypes.HHOOK,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.CallNextHookEx.restype = ctypes.c_ssize_t

    _user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    _user32.UnhookWindowsHookEx.restype = wintypes.BOOL

    _user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.GetMessageW.restype = wintypes.BOOL

    _user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    _user32.PostThreadMessageW.restype = wintypes.BOOL

    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short

    _user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    _user32.MapVirtualKeyW.restype = wintypes.UINT

    _user32.SendInput.argtypes = [
        wintypes.UINT,
        ctypes.POINTER(INPUT),
        ctypes.c_int,
    ]
    _user32.SendInput.restype = wintypes.UINT

    _kernel32.GetCurrentThreadId.argtypes = []
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def _build_key_input(vk: int, flags: int = 0) -> INPUT:
    scan_code: int = int(_user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)) if vk != VK_DUMMY_MASK else 0
    if vk in (VK_LWIN, VK_RWIN):
        flags |= KEYEVENTF_EXTENDEDKEY

    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.ki = KEYBDINPUT(
        wVk=vk,
        wScan=scan_code,
        dwFlags=flags,
        time=0,
        dwExtraInfo=INJECTED_SIGNATURE,
    )
    return item


def _send_events(events: List[INPUT], stage: str) -> bool:
    if not events:
        return True
    array_type = INPUT * len(events)
    input_array = array_type(*events)
    sent: int = int(_user32.SendInput(len(events), input_array, ctypes.sizeof(INPUT)))
    if sent != len(events):
        err: int = ctypes.get_last_error()
        logger.error(
            f"[RustyFilesKeybind] SendInput partial/failed at '{stage}': "
            f"sent {sent}/{len(events)} (Win32 error={err})"
        )
        return False
    return True


def _dispatch_hypersearch_chord(release_win_keys: bool = True) -> None:
    if not IS_WINDOWS:
        return

    try:
        if release_win_keys:
            lwin_down: bool = bool(_user32.GetAsyncKeyState(VK_LWIN) & 0x8000)
            rwin_down: bool = bool(_user32.GetAsyncKeyState(VK_RWIN) & 0x8000)
            logger.debug(
                f"[RustyFilesKeybind] Releasing Win modifiers (LWIN={lwin_down}, RWIN={rwin_down})"
            )
            release_events: List[INPUT] = [
                _build_key_input(VK_DUMMY_MASK, 0),
                _build_key_input(VK_DUMMY_MASK, KEYEVENTF_KEYUP),
            ]
            if lwin_down:
                release_events.append(_build_key_input(VK_LWIN, KEYEVENTF_KEYUP))
            if rwin_down:
                release_events.append(_build_key_input(VK_RWIN, KEYEVENTF_KEYUP))

            _send_events(release_events, "release_win_keys")
            # Brief yield so Windows finishes clearing Win modifier state before chord fires
            time.sleep(0.015)

        chord: tuple[int, ...] = (VK_CONTROL, VK_MENU, VK_SHIFT, VK_R)
        down_events: List[INPUT] = [_build_key_input(vk, 0) for vk in chord]
        up_events: List[INPUT] = [_build_key_input(vk, KEYEVENTF_KEYUP) for vk in reversed(chord)]

        logger.info("[RustyFilesKeybind] Dispatching Ctrl+Alt+Shift+R for RustyFiles HyperSearch.")
        if _send_events(down_events, "chord_down"):
            time.sleep(0.010)
            _send_events(up_events, "chord_up")
    except Exception as exc:
        logger.error(f"[RustyFilesKeybind] _dispatch_hypersearch_chord error: {exc}", exc_info=True)

def _hook_worker() -> None:
    global _hook_thread_id, _hook_active, _swallow_next_space_up

    thread_id: int = int(_kernel32.GetCurrentThreadId())
    _hook_thread_id = thread_id
    logger.debug(f"[RustyFilesKeybind] Hook worker thread started (tid={thread_id}).")

    def _low_level_keyboard_proc(n_code: int, w_param: int, l_param: int) -> int:
        global _swallow_next_space_up
        try:
            if n_code >= 0:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                is_self_injected: bool = kb.dwExtraInfo == INJECTED_SIGNATURE

                if kb.vkCode == VK_SPACE and not is_self_injected:
                    if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        lwin_down: bool = bool(_user32.GetAsyncKeyState(VK_LWIN) & 0x8000)
                        rwin_down: bool = bool(_user32.GetAsyncKeyState(VK_RWIN) & 0x8000)
                        if lwin_down or rwin_down:
                            _swallow_next_space_up = True
                            logger.info(
                                f"[RustyFilesKeybind] Intercepted Win+Space KEYDOWN (wParam=0x{w_param:X}, flags=0x{kb.flags:X})."
                            )
                            posted: int = int(
                                _user32.PostThreadMessageW(thread_id, WM_APP_DISPATCH, 0, 0)
                            )
                            if not posted:
                                err: int = ctypes.get_last_error()
                                logger.error(
                                    f"[RustyFilesKeybind] PostThreadMessageW(WM_APP_DISPATCH) failed (err={err})."
                                )
                            return 1

                    elif w_param in (WM_KEYUP, WM_SYSKEYUP) and _swallow_next_space_up:
                        _swallow_next_space_up = False
                        logger.debug(
                            f"[RustyFilesKeybind] Swallowed matching Space KEYUP (wParam=0x{w_param:X})."
                        )
                        return 1
        except Exception as hook_exc:
            logger.error(f"[RustyFilesKeybind] Exception inside WH_KEYBOARD_LL callback: {hook_exc}", exc_info=True)

        return _user32.CallNextHookEx(None, n_code, w_param, l_param)

    callback_ref = HOOKPROC(_low_level_keyboard_proc)
    hook_handle = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, callback_ref, None, 0)

    if not hook_handle:
        err_code: int = ctypes.get_last_error()
        logger.error(
            f"[RustyFilesKeybind] SetWindowsHookExW(WH_KEYBOARD_LL) failed (Win32 error={err_code})."
        )
        _hook_active = False
        _hook_ready_event.set()
        return

    _hook_active = True
    _hook_ready_event.set()
    logger.info("[RustyFilesKeybind] Win+Space -> Ctrl+Alt+Shift+R hook installed successfully.")

    msg = wintypes.MSG()
    try:
        while True:
            result: int = int(_user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
            if result == -1:
                err_code = ctypes.get_last_error()
                logger.error(f"[RustyFilesKeybind] GetMessageW returned -1 (Win32 error={err_code}).")
                break
            if result == 0:
                logger.debug("[RustyFilesKeybind] Received WM_QUIT in hook message loop.")
                break
            if msg.message == WM_APP_DISPATCH:
                _dispatch_hypersearch_chord(release_win_keys=True)
    except Exception as loop_exc:
        logger.error(f"[RustyFilesKeybind] Hook message loop crashed: {loop_exc}", exc_info=True)
    finally:
        unhooked: int = int(_user32.UnhookWindowsHookEx(hook_handle))
        if not unhooked:
            err_code = ctypes.get_last_error()
            logger.warning(f"[RustyFilesKeybind] UnhookWindowsHookEx failed (Win32 error={err_code}).")
        _hook_active = False
        _hook_thread_id = None
        _swallow_next_space_up = False
        logger.info("[RustyFilesKeybind] Win+Space hook uninstalled.")


def _start_hook() -> bool:
    global _hook_thread

    if not IS_WINDOWS:
        logger.warning("[RustyFilesKeybind] Win+Space hook is only supported on Windows.")
        return False

    with _state_lock:
        if _hook_thread is not None and _hook_thread.is_alive() and _hook_active:
            logger.debug("[RustyFilesKeybind] Hook already running; skipping duplicate start.")
            return True

        _hook_ready_event.clear()
        _hook_thread = threading.Thread(
            target=_hook_worker,
            name="ethorax-rustyfiles-winspace-hook",
            daemon=True,
        )
        _hook_thread.start()

    ready: bool = _hook_ready_event.wait(timeout=2.0)
    if not ready:
        logger.error("[RustyFilesKeybind] Timed out waiting for hook worker thread to initialize.")
    return _hook_active


def _stop_hook() -> None:
    global _hook_thread

    if not IS_WINDOWS:
        return

    with _state_lock:
        thread_ref: Optional[threading.Thread] = _hook_thread
        tid: Optional[int] = _hook_thread_id

        if tid is not None:
            posted: int = int(_user32.PostThreadMessageW(tid, WM_QUIT, 0, 0))
            if not posted:
                err: int = ctypes.get_last_error()
                logger.warning(f"[RustyFilesKeybind] PostThreadMessageW(WM_QUIT) failed (err={err}).")

        if thread_ref is not None and thread_ref.is_alive():
            thread_ref.join(timeout=2.0)
            if thread_ref.is_alive():
                logger.warning("[RustyFilesKeybind] Hook worker thread did not exit within timeout.")

        _hook_thread = None


def on_active() -> None:
    try:
        logger.info("[RustyFilesKeybind] Activating extension...")
        started: bool = _start_hook()
        if not started and IS_WINDOWS:
            notification_manager.notify(
                title="RustyFiles HyperSearch Keybind",
                message="Failed to register Win+Space low-level keyboard hook.",
                level="error",
                duration_ms=5000,
            )
    except Exception as exc:
        logger.error(f"[RustyFilesKeybind] on_active failed: {exc}", exc_info=True)


def on_deactive() -> None:
    try:
        logger.info("[RustyFilesKeybind] Deactivating extension...")
        _stop_hook()
    except Exception as exc:
        logger.error(f"[RustyFilesKeybind] on_deactive failed: {exc}", exc_info=True)


def get_rustyfiles_hypersearch_keybind_status() -> Dict[str, Any]:
    try:
        if not IS_WINDOWS:
            return {
                "status": "error",
                "active": False,
                "message": "Win+Space hook is only supported on Windows.",
            }
        is_running: bool = bool(_hook_thread is not None and _hook_thread.is_alive() and _hook_active)
        logger.debug(f"[RustyFilesKeybind] Status queried: active={is_running}")
        return {
            "status": "success",
            "active": is_running,
            "mapping": "Win+Space -> Ctrl+Alt+Shift+R",
            "message": (
                "Win+Space -> Ctrl+Alt+Shift+R hook is active."
                if is_running
                else "Win+Space hook is currently inactive."
            ),
        }
    except Exception as exc:
        logger.error(f"[RustyFilesKeybind] get_rustyfiles_hypersearch_keybind_status failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def trigger_rustyfiles_hypersearch() -> Dict[str, Any]:
    try:
        if not IS_WINDOWS:
            return {
                "status": "error",
                "message": "RustyFiles HyperSearch shortcut injection is only supported on Windows.",
            }
        logger.info("[RustyFilesKeybind] Manual trigger requested.")
        _dispatch_hypersearch_chord(release_win_keys=False)
        return {
            "status": "success",
            "message": "Sent Ctrl+Alt+Shift+R to trigger RustyFiles HyperSearch.",
        }
    except Exception as exc:
        logger.error(f"[RustyFilesKeybind] trigger_rustyfiles_hypersearch failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def restart_rustyfiles_hypersearch_hook() -> Dict[str, Any]:
    try:
        if not IS_WINDOWS:
            return {
                "status": "error",
                "message": "Win+Space hook is only supported on Windows.",
            }
        logger.info("[RustyFilesKeybind] Restarting hook...")
        _stop_hook()
        started: bool = _start_hook()
        if started:
            return {
                "status": "success",
                "active": True,
                "message": "Restarted Win+Space -> Ctrl+Alt+Shift+R hook successfully.",
            }
        return {
            "status": "error",
            "active": False,
            "message": "Failed to restart Win+Space keyboard hook.",
        }
    except Exception as exc:
        logger.error(f"[RustyFilesKeybind] restart_rustyfiles_hypersearch_hook failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def execute(**kwargs: Any) -> Dict[str, Any]:
    return get_rustyfiles_hypersearch_keybind_status()


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
