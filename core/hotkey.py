from __future__ import annotations
import sys
import threading
import time
from typing import Optional, Dict
from PySide6.QtCore import QObject, Signal
from core.logger import logger


class GlobalHotkeyEngine(QObject):
    # Emitted when the registered global shortcut is pressed
    hotkey_triggered: Signal = Signal()

    def __init__(self, hotkey_str: str = "Alt+Space", parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.hotkey_str: str = hotkey_str
        self._is_running: bool = False
        self._worker_thread: Optional[threading.Thread] = None
        self._win_thread_id: Optional[int] = None
        self._x11_wake_target: Optional[tuple[int, int]] = None
        self._stop_lock: threading.Lock = threading.Lock()

    def start(self) -> None:
        # Launches the background native event listener
        if self._is_running:
            return
        self._is_running = True
        self._worker_thread = threading.Thread(
            target=self._run_listener,
            daemon=True,
            name="Ethorax-GlobalHotkeyThread",
        )
        self._worker_thread.start()
        logger.info(f"Global hotkey engine started for '{self.hotkey_str}'")

    def stop(self, join_timeout: float = 1.5) -> None:
        # Wakes the blocking OS event loop and waits for hotkey unregistration to complete
        with self._stop_lock:
            self._is_running = False
            if sys.platform == "win32":
                self._wake_windows_thread()
            else:
                self._wake_linux_thread()

            worker: Optional[threading.Thread] = self._worker_thread
            if worker is not None and worker.is_alive() and threading.current_thread() is not worker:
                worker.join(timeout=join_timeout)
            self._worker_thread = None

    def _wake_windows_thread(self) -> None:
        # Posts WM_QUIT to the Win32 hotkey thread so GetMessageW unblocks immediately
        tid: Optional[int] = self._win_thread_id
        if not tid:
            return
        try:
            import ctypes
            wm_quit: int = 0x0012
            ctypes.windll.user32.PostThreadMessageW(int(tid), wm_quit, 0, 0)
        except Exception as exc:
            logger.debug(f"Win32 hotkey thread wake warning: {exc}")

    def _wake_linux_thread(self) -> None:
        # Sends a dummy ClientMessage to the X11 root window so disp.next_event() unblocks immediately
        target: Optional[tuple[int, int]] = self._x11_wake_target
        if target is None:
            return
        display_name, root_id = target
        wake_disp = None
        try:
            import Xlib.display
            import Xlib.X
            import Xlib.protocol.event

            wake_disp = Xlib.display.Display(display_name if display_name else None)
            win = wake_disp.create_resource_object("window", root_id)
            atom = wake_disp.intern_atom("ETHORAX_HOTKEY_STOP")
            ev = Xlib.protocol.event.ClientMessage(
                window=win,
                client_type=atom,
                data=(32, [0, 0, 0, 0, 0]),
            )
            win.send_event(ev, event_mask=Xlib.X.NoEventMask)
            wake_disp.flush()
        except Exception as exc:
            logger.debug(f"Linux X11 hotkey thread wake warning: {exc}")
        finally:
            if wake_disp is not None:
                try:
                    wake_disp.close()
                except Exception:
                    pass

    def _run_listener(self) -> None:
        # Chooses the platform-specific zero-CPU hotkey mechanism
        if sys.platform == "win32":
            self._run_windows_hotkey()
        else:
            self._run_linux_hotkey()

    def _parse_hotkey_windows(self) -> tuple[int, int]:
        # Maps textual shortcut strings to Win32 modifier and virtual key codes
        mod_alt: int = 0x0001
        mod_ctrl: int = 0x0002
        mod_shift: int = 0x0004
        mod_win: int = 0x0008
        mod_norepeat: int = 0x4000

        vk_space: int = 0x20
        vk_return: int = 0x0D
        vk_escape: int = 0x1B

        modifiers: int = mod_norepeat
        vk_code: int = vk_space

        parts: list[str] = [p.strip().lower() for p in self.hotkey_str.split("+")]
        for p in parts:
            if p == "alt":
                modifiers |= mod_alt
            elif p in ("ctrl", "control"):
                modifiers |= mod_ctrl
            elif p == "shift":
                modifiers |= mod_shift
            elif p in ("win", "super", "cmd"):
                modifiers |= mod_win
            elif p == "space":
                vk_code = vk_space
            elif p == "enter":
                vk_code = vk_return
            elif p == "esc":
                vk_code = vk_escape
            elif len(p) == 1:
                vk_code = ord(p.upper())

        return modifiers, vk_code

    def _run_windows_hotkey(self) -> None:
        # Win32 RegisterHotKey loop blocking on GetMessageW for zero CPU utilization
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hotkey_id: int = 101
        modifiers, vk_code = self._parse_hotkey_windows()
        self._win_thread_id = int(kernel32.GetCurrentThreadId())

        # Retry briefly in case a restarting Ethorax instance is finishing UnregisterHotKey
        success: int = 0
        for _attempt in range(10):
            if not self._is_running:
                self._win_thread_id = None
                return
            success = user32.RegisterHotKey(None, hotkey_id, modifiers, vk_code)
            if success:
                break
            time.sleep(0.1)

        if not success:
            self._win_thread_id = None
            logger.error(f"Failed to register Windows global hotkey '{self.hotkey_str}'")
            return

        msg = wintypes.MSG()
        wm_hotkey: int = 0x0312

        try:
            # GetMessage blocks until an OS event or WM_QUIT arrives, consuming 0% CPU
            while self._is_running:
                result: int = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result == 0 or result == -1:
                    break
                if msg.message == wm_hotkey and msg.wParam == hotkey_id and self._is_running:
                    self.hotkey_triggered.emit()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnregisterHotKey(None, hotkey_id)
            self._win_thread_id = None
            logger.info("Windows global hotkey unregistered")

    def _run_linux_hotkey(self) -> None:
        # Linux X11 implementation via python-xlib with zero-CPU blocking on disp.next_event()
        disp = None
        root = None
        keycode: int = 0
        base_modifiers: int = 0
        lock_permutations: list[int] = []

        try:
            import Xlib
            import Xlib.display
            import Xlib.X
            import Xlib.XK

            disp = Xlib.display.Display()
            root = disp.screen().root
            self._x11_wake_target = (disp.get_display_name(), int(root.id))

            # Parse modifier tokens and target key token from hotkey string
            parts: list[str] = [p.strip().lower() for p in self.hotkey_str.split("+") if p.strip()]
            key_aliases: Dict[str, str] = {
                "space": "space",
                "enter": "Return",
                "return": "Return",
                "esc": "Escape",
                "escape": "Escape",
                "tab": "Tab",
                "backspace": "BackSpace",
            }
            modifier_tokens: set[str] = {"alt", "ctrl", "control", "shift", "super", "win", "cmd"}

            # Resolve target keysym safely and guard against Xlib.X.NoSymbol
            target_token: str = "space"
            for token in parts:
                if token not in modifier_tokens:
                    target_token = token
                    break

            mapped_name: str = key_aliases.get(target_token, target_token)
            keysym: int = Xlib.XK.string_to_keysym(mapped_name)
            if keysym == Xlib.X.NoSymbol and len(mapped_name) == 1:
                keysym = Xlib.XK.string_to_keysym(mapped_name.lower())
            if keysym == Xlib.X.NoSymbol:
                keysym = Xlib.XK.string_to_keysym(mapped_name.capitalize())
            if keysym == Xlib.X.NoSymbol:
                logger.error(
                    f"Unable to resolve X11 keysym for token '{target_token}' in hotkey '{self.hotkey_str}'"
                )
                return

            keycode = disp.keysym_to_keycode(keysym)
            if keycode == 0:
                logger.error(
                    f"X11 keysym {keysym} for '{target_token}' has no mapped keycode on this display"
                )
                return

            # Build base modifier bitmask
            if "alt" in parts:
                base_modifiers |= Xlib.X.Mod1Mask
            if "ctrl" in parts or "control" in parts:
                base_modifiers |= Xlib.X.ControlMask
            if "shift" in parts:
                base_modifiers |= Xlib.X.ShiftMask
            if "super" in parts or "win" in parts or "cmd" in parts:
                base_modifiers |= Xlib.X.Mod4Mask

            # Grab all NumLock (Mod2Mask) and CapsLock (LockMask) permutations so lock keys never block shortcuts
            lock_permutations = [
                0,
                Xlib.X.LockMask,
                Xlib.X.Mod2Mask,
                Xlib.X.LockMask | Xlib.X.Mod2Mask,
            ]
            for lock_mask in lock_permutations:
                root.grab_key(
                    keycode,
                    base_modifiers | lock_mask,
                    True,
                    Xlib.X.GrabModeAsync,
                    Xlib.X.GrabModeAsync,
                )

            # Subscribe to root KeyPress events and flush grab requests to the X11 server
            root.change_attributes(event_mask=Xlib.X.KeyPressMask)
            disp.sync()
            logger.info(
                f"Registered Linux X11 global hotkey '{self.hotkey_str}' (keycode={keycode}, base_mod={base_modifiers})"
            )

            while self._is_running:
                # Blocks on XNextEvent for 0% idle CPU utilization
                event = disp.next_event()
                if not self._is_running:
                    break
                if event.type == Xlib.X.KeyPress and event.detail == keycode:
                    self.hotkey_triggered.emit()

        except ImportError:
            from core.dependencies import notify_missing_dependency
            notify_missing_dependency("python-xlib", feature_name="Linux X11 global hotkey listener")
            logger.warning("python-xlib not installed on Linux. Falling back to background simulated listener.")
            while self._is_running:
                time.sleep(0.25)
        except Exception as exc:
            logger.error(f"Linux hotkey engine encountered error: {exc}", exc_info=True)
        finally:
            self._x11_wake_target = None
            if disp is not None and root is not None and keycode != 0:
                for lock_mask in lock_permutations:
                    try:
                        root.ungrab_key(keycode, base_modifiers | lock_mask)
                    except Exception as ungrab_exc:
                        logger.debug(f"X11 ungrab_key cleanup warning: {ungrab_exc}")
                try:
                    disp.sync()
                except Exception as sync_exc:
                    logger.debug(f"X11 sync cleanup warning: {sync_exc}")
            if disp is not None:
                try:
                    disp.close()
                except Exception as close_exc:
                    logger.debug(f"X11 display close warning: {close_exc}")