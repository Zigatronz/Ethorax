from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from core.logger import logger
from extensions.process_guard.internal.actions import (
    TERMINATING_PIDS,
    import_psutil,
    notify_and_record,
    start_two_stage_terminate,
    suspend_process,
)
from extensions.process_guard.internal.constants import (
    ACTION_COOLDOWN_SECONDS,
    EXT_ID,
    POLL_INTERVAL_SECONDS,
    PROTECTED_PROCESS_NAMES,
)
from extensions.process_guard.internal.storage import (
    STORAGE_LOCK,
    ensure_userdata_dir,
    load_rules,
    load_state,
    save_state,
)


_WATCHDOG_LOCK: threading.RLock = threading.RLock()
_STOP_EVENT: threading.Event = threading.Event()
_WATCHDOG_THREAD: Optional[threading.Thread] = None
_NO_NET_SINCE: Dict[Tuple[str, int], float] = {}
_LAST_ACTION_TS: Dict[Tuple[str, int], float] = {}


def get_user_idle_seconds() -> float:
    if sys.platform == "win32":
        try:
            class _LASTINPUTINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

            lii = _LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                tick_count: int = int(ctypes.windll.kernel32.GetTickCount())
                elapsed_ms: int = (tick_count - int(lii.dwTime)) & 0xFFFFFFFF
                return float(elapsed_ms) / 1000.0
        except Exception:
            return 0.0
        return 0.0

    try:
        out = subprocess.check_output(["xprintidle"], stderr=subprocess.DEVNULL, timeout=1.0)
        return float(int(out.decode("utf-8").strip())) / 1000.0
    except Exception:
        return 0.0


def has_active_network(proc: Any) -> bool:
    try:
        conns = proc.net_connections(kind="inet")
    except Exception:
        try:
            conns = proc.connections(kind="inet")
        except Exception:
            return False

    for conn in conns:
        raddr = getattr(conn, "raddr", None)
        if not raddr:
            continue
        ip_str: str = str(getattr(raddr, "ip", "") or "").strip()
        if ip_str and ip_str not in ("127.0.0.1", "::1", "0.0.0.0", "::"):
            return True
    return False


def matches_rule(proc_name: str, exe_path: str, rule: Dict[str, Any]) -> bool:
    target_name: str = str(rule.get("process_name", "") or "").strip().lower()
    if not target_name or proc_name.lower() != target_name:
        return False

    exe_norm: str = os.path.normcase(exe_path) if exe_path else ""
    exe_contains: str = str(rule.get("exe_contains", "") or "").strip().lower()
    if exe_contains and exe_contains not in exe_norm.lower():
        return False

    folder_path: str = str(rule.get("folder_path", "") or "").strip()
    if folder_path:
        norm_folder: str = os.path.normcase(os.path.abspath(folder_path))
        if not exe_norm.startswith(norm_folder):
            return False

    return True


def _watchdog_tick(psutil: Any) -> None:
    now: float = time.monotonic()
    rules: List[Dict[str, Any]] = [r for r in load_rules() if bool(r.get("enabled", True))]
    idle_sec: float = get_user_idle_seconds()

    with STORAGE_LOCK:
        state: Dict[str, Any] = load_state()
        suspended_map: Dict[str, Dict[str, Any]] = dict(state.get("suspended", {}))
        state_changed: bool = False

        for pid_str, entry in list(suspended_map.items()):
            pid_int: int = int(pid_str)
            entry_name: str = str(entry.get("name", ""))
            entry_rule: str = str(entry.get("rule_id", ""))
            if not psutil.pid_exists(pid_int):
                suspended_map.pop(pid_str, None)
                state_changed = True
                continue
            if bool(entry.get("auto_resume", False)) and idle_sec < 5.0:
                try:
                    psutil.Process(pid_int).resume()
                    suspended_map.pop(pid_str, None)
                    state_changed = True
                    notify_and_record(
                        action="auto_resume",
                        target=f"{entry_name} (PID {pid_int})",
                        message=f"Auto-resumed '{entry_name}' (PID {pid_int}) on user activity.",
                        level="notify",
                        rule_id=entry_rule,
                    )
                except Exception as exc:
                    notify_and_record(
                        action="auto_resume_error",
                        target=f"{entry_name} (PID {pid_int})",
                        message=f"Failed to auto-resume '{entry_name}' (PID {pid_int}): {exc}",
                        level="error",
                        rule_id=entry_rule,
                    )

        if state_changed:
            state["suspended"] = suspended_map
            save_state(state)

    if not rules:
        return

    current_pid: int = os.getpid()
    seen_keys: Set[Tuple[str, int]] = set()

    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            info: Dict[str, Any] = dict(proc.info)
            pid: int = int(info.get("pid") or 0)
            name: str = str(info.get("name") or "")
            exe: str = str(info.get("exe") or "")

            if pid <= 0 or pid == current_pid or name.lower() in PROTECTED_PROCESS_NAMES:
                continue

            for rule in rules:
                if not matches_rule(name, exe, rule):
                    continue

                rule_id: str = str(rule.get("id", ""))
                key: Tuple[str, int] = (rule_id, pid)
                seen_keys.add(key)

                if str(pid) in suspended_map or pid in TERMINATING_PIDS:
                    continue

                last_act: float = _LAST_ACTION_TS.get(key, 0.0)
                if (now - last_act) < ACTION_COOLDOWN_SECONDS:
                    continue

                req_idle: int = max(0, int(rule.get("idle_seconds", 0) or 0))
                if req_idle > 0 and idle_sec < float(req_idle):
                    _NO_NET_SINCE.pop(key, None)
                    continue

                req_cpu: float = float(rule.get("min_cpu_pct", 0.0) or 0.0)
                if req_cpu > 0.0:
                    cpu_val: float = float(proc.cpu_percent(interval=None))
                    if cpu_val < req_cpu:
                        continue

                req_no_net: int = max(0, int(rule.get("no_net_seconds", 300) or 0))
                if req_no_net > 0:
                    if has_active_network(proc):
                        _NO_NET_SINCE.pop(key, None)
                        continue
                    since_ts: float = _NO_NET_SINCE.setdefault(key, now)
                    if (now - since_ts) < float(req_no_net):
                        continue

                action: str = str(rule.get("action", "suspend")).strip().lower()
                _NO_NET_SINCE.pop(key, None)

                if action == "suspend":
                    ok: bool = suspend_process(
                        proc=proc,
                        pid=pid,
                        name=name,
                        rule_id=rule_id,
                        auto_resume=bool(rule.get("auto_resume", False)),
                    )
                    if ok:
                        _LAST_ACTION_TS[key] = now
                    else:
                        _LAST_ACTION_TS[key] = now + (ACTION_COOLDOWN_SECONDS * 4.0)
                elif action == "kill":
                    grace_sec: int = max(1, int(rule.get("grace_seconds", 30) or 30))
                    start_two_stage_terminate(
                        pid=pid,
                        name=name,
                        grace_seconds=grace_sec,
                        rule_id=rule_id,
                    )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    for stale_key in list(_NO_NET_SINCE.keys()):
        if stale_key not in seen_keys:
            _NO_NET_SINCE.pop(stale_key, None)


def _watchdog_loop() -> None:
    psutil = import_psutil()
    if psutil is None:
        logger.error(f"[{EXT_ID}] Watchdog not started: psutil is missing.")
        return

    logger.info(f"[{EXT_ID}] Always-on watchdog loop started (poll={POLL_INTERVAL_SECONDS}s).")
    while not _STOP_EVENT.is_set():
        try:
            _watchdog_tick(psutil)
        except Exception as exc:
            logger.error(f"[{EXT_ID}] Watchdog tick error: {exc}")
        _STOP_EVENT.wait(POLL_INTERVAL_SECONDS)
    logger.info(f"[{EXT_ID}] Watchdog loop stopped.")


def is_watchdog_running() -> bool:
    with _WATCHDOG_LOCK:
        return bool(_WATCHDOG_THREAD is not None and _WATCHDOG_THREAD.is_alive())


def start_watchdog(notify: bool = False) -> bool:
    global _WATCHDOG_THREAD
    ensure_userdata_dir()
    with _WATCHDOG_LOCK:
        if _WATCHDOG_THREAD is not None and _WATCHDOG_THREAD.is_alive():
            return False
        _STOP_EVENT.clear()
        _WATCHDOG_THREAD = threading.Thread(
            target=_watchdog_loop,
            name="Ethorax-ProcessGuard-Watchdog",
            daemon=True,
        )
        _WATCHDOG_THREAD.start()
    if notify:
        notify_and_record(
            action="watchdog_started",
            target="Watchdog",
            message="Process Guard watchdog started.",
            level="notify",
        )
    return True


def stop_watchdog(notify: bool = False) -> bool:
    global _WATCHDOG_THREAD
    _STOP_EVENT.set()
    with _WATCHDOG_LOCK:
        worker: Optional[threading.Thread] = _WATCHDOG_THREAD
        _WATCHDOG_THREAD = None
    was_running: bool = bool(worker is not None and worker.is_alive())
    if worker is not None and worker.is_alive():
        worker.join(timeout=2.0)
    if notify and was_running:
        notify_and_record(
            action="watchdog_stopped",
            target="Watchdog",
            message="Process Guard watchdog stopped.",
            level="warning",
        )
    return was_running


def get_watchdog_status() -> Dict[str, Any]:
    rules: List[Dict[str, Any]] = load_rules()
    state: Dict[str, Any] = load_state()
    enabled_count: int = sum(1 for r in rules if bool(r.get("enabled", True)))
    suspended_list: List[Dict[str, Any]] = list(state.get("suspended", {}).values())
    running: bool = is_watchdog_running()
    return {
        "status": "success",
        "watchdog_running": running,
        "total_rules": len(rules),
        "enabled_rules": enabled_count,
        "suspended_count": len(suspended_list),
        "suspended_processes": suspended_list,
        "message": (
            f"Watchdog {'running' if running else 'stopped'} | "
            f"{enabled_count}/{len(rules)} rules enabled | "
            f"{len(suspended_list)} suspended process(es)."
        ),
    }
