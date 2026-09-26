import sys
import ctypes
import ctypes.wintypes
from typing import Tuple, Dict
from PySide6.QtCore import QObject, Signal, QThread
from core.logger import get_logger

# Define Win32 message and modifier constants
WM_HOTKEY: int = 0x0312
WM_QUIT: int = 0x0012
MOD_ALT: int = 0x0001
MOD_CONTROL: int = 0x0002
MOD_SHIFT: int = 0x0004
MOD_WIN: int = 0x0008

# Setup strict C-types for Windows API
if sys.platform == "win32":
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.RegisterHotKey.argtypes = [ctypes.wintypes.HWND, ctypes.c_int, ctypes.wintypes.UINT, ctypes.wintypes.UINT]
    user32.RegisterHotKey.restype = ctypes.wintypes.BOOL

    user32.UnregisterHotKey.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = ctypes.wintypes.BOOL

    user32.GetMessageW.argtypes = [ctypes.POINTER(ctypes.wintypes.MSG), ctypes.wintypes.HWND, ctypes.wintypes.UINT, ctypes.wintypes.UINT]
    user32.GetMessageW.restype = ctypes.wintypes.BOOL

    user32.PostThreadMessageW.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.UINT, ctypes.wintypes.WPARAM, ctypes.wintypes.LPARAM]
    user32.PostThreadMessageW.restype = ctypes.wintypes.BOOL

    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = ctypes.wintypes.DWORD

# Key mapping dictionary for Windows virtual keys
VK_MAP: Dict[str, int] = {
    "A": 0x41, "B": 0x42, "C": 0x43, "D": 0x44, "E": 0x45, "F": 0x46, "G": 0x47,
    "H": 0x48, "I": 0x49, "J": 0x4A, "K": 0x4B, "L": 0x4C, "M": 0x4D, "N": 0x4E,
    "O": 0x4F, "P": 0x50, "Q": 0x51, "R": 0x52, "S": 0x53, "T": 0x54, "U": 0x55,
    "V": 0x56, "W": 0x57, "X": 0x58, "Y": 0x59, "Z": 0x5A, "SPACE": 0x20
}


class GlobalHotkeyWorker(QThread):
    # Signal emitted when global key combination is pressed
    hotkey_triggered = Signal()

    def __init__(self, hotkey_str: str) -> None:
        super().__init__()
        self.logger = get_logger()
        self.hotkey_str: str = hotkey_str
        self.running: bool = True
        self.hotkey_id: int = 1
        self.win_thread_id: int = 0

    def parse_hotkey(self, hotkey_str: str) -> Tuple[int, int]:
        # Converts input string into Win32 modifier and keycode integers
        parts = [p.strip().upper() for p in hotkey_str.split("+") if p.strip()]
        mods: int = 0
        vk: int = 0

        for part in parts:
            if part in ["CTRL", "CONTROL"]:
                mods |= MOD_CONTROL
            elif part in ["WIN", "SUPER", "META"]:
                mods |= MOD_WIN
            elif part in ["ALT", "OPTION"]:
                mods |= MOD_ALT
            elif part in ["SHIFT"]:
                mods |= MOD_SHIFT
            else:
                vk = VK_MAP.get(part, ord(part[0]) if len(part) == 1 else 0)

        return mods, vk

    def run(self) -> None:
        # Selects appropriate OS event listener loop
        if sys.platform == "win32":
            self.win_thread_id = kernel32.GetCurrentThreadId()
            self.run_windows()
        else:
            self.run_linux()

    def run_windows(self) -> None:
        # Native Win32 message loop unblocking cleanly on system event
        mods, vk = self.parse_hotkey(self.hotkey_str)

        if not user32.RegisterHotKey(None, self.hotkey_id, mods, vk):
            self.logger.error(f"Failed to register Win32 global hotkey: {self.hotkey_str}")
            return

        self.logger.info(f"Registered Win32 global hotkey: {self.hotkey_str}")

        msg = ctypes.wintypes.MSG()
        while self.running:
            # GetMessageW returns 0 on WM_QUIT, stopping loop safely
            res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if res == 0 or res == -1:
                break
            if msg.message == WM_HOTKEY and msg.wParam == self.hotkey_id:
                self.hotkey_triggered.emit()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnregisterHotKey(None, self.hotkey_id)

    def run_linux(self) -> None:
        # Fallback listener for Linux platform
        try:
            from Xlib import X, display
            disp = display.Display()
            root = disp.screen().root
            root.change_attributes(event_mask=X.KeyPressMask)

            self.logger.info(f"Registered X11 global hotkey listener for: {self.hotkey_str}")
            while self.running:
                event = disp.next_event()
                if event.type == X.KeyPress:
                    self.hotkey_triggered.emit()
        except Exception as e:
            self.logger.error(f"Failed to register Linux X11 hotkey listener: {e}")

    def stop(self) -> None:
        # Stops loop and unblocks thread safely
        self.running = False
        if sys.platform == "win32" and self.win_thread_id != 0:
            user32.PostThreadMessageW(self.win_thread_id, WM_QUIT, 0, 0)
        self.quit()


class HotkeyManager(QObject):
    # High-level QT wrapper for global hotkey engine
    triggered = Signal()

    def __init__(self, hotkey_str: str) -> None:
        super().__init__()
        self.worker: GlobalHotkeyWorker = GlobalHotkeyWorker(hotkey_str)
        self.worker.hotkey_triggered.connect(self.triggered.emit)

    def start(self) -> None:
        # Starts background worker thread
        self.worker.start()

    def stop(self) -> None:
        # Stops background worker thread cleanly
        self.worker.stop()
        self.worker.wait()