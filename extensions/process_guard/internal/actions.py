from __future__ import annotations

import ctypes
import re
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set

from core.dependencies import notify_missing_dependency
from core.logger import logger
from core.notification import notification_manager
from extensions.process_guard.internal.constants import (
    EXT_ID,
    EXT_NAME,
    PROTECTED_PROCESS_NAMES,
)
from extensions.process_guard.internal.storage import (
    STORAGE_LOCK,
    clear_history,
    load_history,
    load_rules,
    load_state,
    record_history,
    save_rules,
    save_state,
)


TERMINATING_PIDS: Set[int] = set()
TERMINATING_LOCK: threading.RLock = threading.RLock()


def import_psutil() -> Optional[Any]:
    try:
        import psutil

        return psutil
    except ImportError:
        notify_missing_dependency("psutil", EXT_NAME)
        return None


def notify_and_record(
    action: str,
    target: str,
    message: str,
    level: str = "notify",
    rule_id: str = "",
) -> Dict[str, Any]:
    safe_level: str = level if level in ("notify", "warning", "error") else "notify"
    entry: Dict[str, Any] = record_history(
        action=action,
        target=target,
        details=message,
        level=safe_level,
        rule_id=rule_id,
    )
    if safe_level == "error":
        logger.error(f"[{EXT_ID}] {action} ({target}): {message}")
    elif safe_level == "warning":
        logger.warning(f"[{EXT_ID}] {action} ({target}): {message}")
    else:
        logger.info(f"[{EXT_ID}] {action} ({target}): {message}")

    try:
        notification_manager.notify(
            title=EXT_NAME,
            message=message[:240],
            level=safe_level,
            duration_ms=5000,
        )
    except Exception as exc:
        logger.debug(f"[{EXT_ID}] Notification dispatch skipped: {exc}")
    return entry


def send_soft_close_windows(pid: int) -> bool:
    if sys.platform != "win32":
        return False
    sent_any: bool = False
    try:
        user32 = ctypes.windll.user32
        wm_close: int = 0x0010
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: Any, _lparam: Any) -> bool:
            nonlocal sent_any
            w_pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(w_pid))
            if int(w_pid.value) == pid:
                user32.PostMessageW(hwnd, wm_close, 0, 0)
                sent_any = True
            return True

        user32.EnumWindows(enum_proc(_cb), 0)
    except Exception as exc:
        logger.debug(f"[{EXT_ID}] Windows WM_CLOSE failed for PID {pid}: {exc}")
    return sent_any


def suspend_process(proc: Any, pid: int, name: str, rule_id: str, auto_resume: bool) -> bool:
    psutil = import_psutil()
    try:
        proc.suspend()
        with STORAGE_LOCK:
            st: Dict[str, Any] = load_state()
            st["suspended"][str(pid)] = {
                "pid": pid,
                "name": name,
                "rule_id": rule_id,
                "auto_resume": bool(auto_resume),
                "suspended_at": time.time(),
            }
            save_state(st)
        notify_and_record(
            action="suspend",
            target=f"{name} (PID {pid})",
            message=f"Suspended '{name}' (PID {pid}) via rule '{rule_id}'.",
            level="notify",
            rule_id=rule_id,
        )
        return True
    except Exception as exc:
        is_no_such = bool(psutil is not None and isinstance(exc, psutil.NoSuchProcess))
        is_access_denied = bool(psutil is not None and isinstance(exc, psutil.AccessDenied))
        if is_no_such:
            logger.debug(f"[{EXT_ID}] Process '{name}' (PID {pid}) exited before suspend.")
            return False
        detail_msg: str = (
            f"Access denied suspending '{name}' (PID {pid}) (protected/elevated process or anti-cheat)."
            if is_access_denied
            else f"Failed to suspend '{name}' (PID {pid}): {exc}"
        )
        notify_and_record(
            action="suspend_error",
            target=f"{name} (PID {pid})",
            message=detail_msg,
            level="error",
            rule_id=rule_id,
        )
        return False


def _two_stage_terminate_worker(pid: int, name: str, grace_seconds: int, rule_id: str) -> None:
    psutil = import_psutil()
    if psutil is None:
        with TERMINATING_LOCK:
            TERMINATING_PIDS.discard(pid)
        return

    try:
        proc = psutil.Process(pid)
        notify_and_record(
            action="soft_close",
            target=f"{name} (PID {pid})",
            message=f"Sending soft close to '{name}' (PID {pid}) with {grace_seconds}s grace.",
            level="notify",
            rule_id=rule_id,
        )
        if sys.platform == "win32":
            sent_wm: bool = send_soft_close_windows(pid)
            if not sent_wm:
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5.0,
                        check=False,
                    )
                except Exception:
                    proc.terminate()
        else:
            proc.terminate()

        try:
            proc.wait(timeout=max(1, int(grace_seconds)))
            notify_and_record(
                action="closed_gracefully",
                target=f"{name} (PID {pid})",
                message=f"Closed idle process '{name}' (PID {pid}) gracefully.",
                level="notify",
                rule_id=rule_id,
            )
            return
        except psutil.TimeoutExpired:
            proc.kill()
            notify_and_record(
                action="force_kill",
                target=f"{name} (PID {pid})",
                message=f"Force-killed '{name}' (PID {pid}) after {grace_seconds}s grace timeout.",
                level="warning",
                rule_id=rule_id,
            )
    except Exception as exc:
        notify_and_record(
            action="terminate_error",
            target=f"{name} (PID {pid})",
            message=f"Termination finished with warning for '{name}' (PID {pid}): {exc}",
            level="warning",
            rule_id=rule_id,
        )
    finally:
        with TERMINATING_LOCK:
            TERMINATING_PIDS.discard(pid)


def start_two_stage_terminate(pid: int, name: str, grace_seconds: int, rule_id: str) -> None:
    with TERMINATING_LOCK:
        if pid in TERMINATING_PIDS:
            return
        TERMINATING_PIDS.add(pid)
    threading.Thread(
        target=_two_stage_terminate_worker,
        args=(pid, name, max(1, int(grace_seconds)), rule_id),
        name=f"ProcessGuard-Kill-{pid}",
        daemon=True,
    ).start()


def save_or_update_rule(
    name: str,
    process_name: str,
    action: str,
    rule_id: str = "",
    exe_contains: str = "",
    folder_path: str = "",
    no_net_seconds: int = 300,
    idle_seconds: int = 0,
    min_cpu_pct: float = 0.0,
    auto_resume: bool = False,
    grace_seconds: int = 30,
    enabled: bool = True,
) -> Dict[str, Any]:
    clean_proc: str = str(process_name or "").strip()
    if not clean_proc:
        return {"status": "error", "message": "Missing required 'process_name'."}
    if clean_proc.lower() in PROTECTED_PROCESS_NAMES:
        msg: str = f"Refusing to create rule for protected system process '{clean_proc}'."
        notify_and_record("rule_rejected", clean_proc, msg, level="warning")
        return {"status": "error", "message": msg}

    clean_action: str = str(action or "").strip().lower()
    if clean_action not in ("suspend", "kill"):
        return {"status": "error", "message": "Invalid 'action'. Must be 'suspend' or 'kill'."}

    clean_id: str = str(rule_id or "").strip().lower()
    if not clean_id:
        slug_src: str = f"{name}_{clean_proc}".lower()
        clean_id = re.sub(r"[^a-z0-9]+", "_", slug_src).strip("_") or "rule"

    new_rule: Dict[str, Any] = {
        "id": clean_id,
        "name": str(name or clean_proc).strip(),
        "process_name": clean_proc,
        "exe_contains": str(exe_contains or "").strip(),
        "folder_path": str(folder_path or "").strip(),
        "action": clean_action,
        "no_net_seconds": max(0, int(no_net_seconds)),
        "idle_seconds": max(0, int(idle_seconds)),
        "min_cpu_pct": max(0.0, float(min_cpu_pct)),
        "auto_resume": bool(auto_resume),
        "grace_seconds": max(1, int(grace_seconds)),
        "enabled": bool(enabled),
    }

    with STORAGE_LOCK:
        rules: List[Dict[str, Any]] = load_rules()
        updated: bool = False
        for idx, existing in enumerate(rules):
            if str(existing.get("id", "")).lower() == clean_id:
                rules[idx] = new_rule
                updated = True
                break
        if not updated:
            rules.append(new_rule)
        save_rules(rules)

    verb: str = "Updated" if updated else "Saved"
    status_tag: str = "enabled" if new_rule["enabled"] else "disabled"
    msg = f"{verb} rule '{new_rule['name']}' for '{clean_proc}' ({clean_action}, {status_tag})."
    notify_and_record(
        action="rule_updated" if updated else "rule_created",
        target=clean_proc,
        message=msg,
        level="notify",
        rule_id=clean_id,
    )
    return {
        "status": "success",
        "rule": new_rule,
        "message": msg,
    }


def delete_rule(rule_id: str) -> Dict[str, Any]:
    clean_id: str = str(rule_id or "").strip().lower()
    if not clean_id:
        return {"status": "error", "message": "Missing required 'rule_id'."}

    removed_rule: Optional[Dict[str, Any]] = None
    with STORAGE_LOCK:
        rules: List[Dict[str, Any]] = load_rules()
        remaining: List[Dict[str, Any]] = []
        for r in rules:
            if str(r.get("id", "")).lower() == clean_id:
                removed_rule = r
            else:
                remaining.append(r)
        if removed_rule is None:
            return {"status": "error", "message": f"Rule '{clean_id}' not found."}
        save_rules(remaining)

    target_name: str = str(removed_rule.get("process_name", clean_id))
    msg: str = f"Deleted rule '{removed_rule.get('name', clean_id)}' ({clean_id})."
    notify_and_record("rule_deleted", target_name, msg, level="notify", rule_id=clean_id)
    return {"status": "success", "message": msg}


def toggle_rule(rule_id: str, enabled: bool) -> Dict[str, Any]:
    clean_id: str = str(rule_id or "").strip().lower()
    if not clean_id:
        return {"status": "error", "message": "Missing required 'rule_id'."}

    with STORAGE_LOCK:
        rules: List[Dict[str, Any]] = load_rules()
        for rule in rules:
            if str(rule.get("id", "")).lower() == clean_id:
                rule["enabled"] = bool(enabled)
                save_rules(rules)
                state_str: str = "enabled" if bool(enabled) else "disabled"
                msg: str = f"Rule '{rule.get('name', clean_id)}' {state_str}."
                notify_and_record(
                    action=f"rule_{state_str}",
                    target=str(rule.get("process_name", clean_id)),
                    message=msg,
                    level="notify",
                    rule_id=clean_id,
                )
                return {"status": "success", "message": msg}

    return {"status": "error", "message": f"Rule '{clean_id}' not found."}


def resume_processes(
    process_name: str = "",
    pid: Optional[int] = None,
    reason: str = "manual",
) -> Dict[str, Any]:
    psutil = import_psutil()
    if psutil is None:
        return {"status": "error", "message": "Missing library 'psutil'. Run: pip install psutil"}

    target_name: str = str(process_name or "").strip().lower()
    resumed: List[Dict[str, Any]] = []

    with STORAGE_LOCK:
        state: Dict[str, Any] = load_state()
        suspended_map: Dict[str, Dict[str, Any]] = dict(state.get("suspended", {}))

        for pid_str, entry in list(suspended_map.items()):
            entry_pid: int = int(pid_str)
            entry_name: str = str(entry.get("name", ""))
            entry_rule: str = str(entry.get("rule_id", ""))
            if pid is not None and entry_pid != int(pid):
                continue
            if target_name and target_name not in entry_name.lower():
                continue

            try:
                if psutil.pid_exists(entry_pid):
                    psutil.Process(entry_pid).resume()
                    resumed.append({"pid": entry_pid, "name": entry_name, "rule_id": entry_rule})
                suspended_map.pop(pid_str, None)
            except Exception as exc:
                notify_and_record(
                    action="resume_error",
                    target=f"{entry_name} (PID {entry_pid})",
                    message=f"Failed to resume '{entry_name}' (PID {entry_pid}): {exc}",
                    level="error",
                    rule_id=entry_rule,
                )

        state["suspended"] = suspended_map
        save_state(state)

    if not resumed:
        return {
            "status": "success",
            "resumed": [],
            "message": "No matching suspended processes found to resume.",
        }

    names_str: str = ", ".join(f"{item['name']} ({item['pid']})" for item in resumed)
    prefix: str = "Auto-resumed" if reason == "auto" else "Resumed"
    msg: str = f"{prefix} {len(resumed)} process(es): {names_str}."
    notify_and_record(
        action="auto_resume" if reason == "auto" else "resume",
        target=names_str,
        message=msg,
        level="notify",
        rule_id=str(resumed[0].get("rule_id", "")),
    )
    return {
        "status": "success",
        "resumed": resumed,
        "message": msg,
    }


def get_history_entries(limit: int = 30) -> Dict[str, Any]:
    safe_limit: int = max(1, min(200, int(limit)))
    entries: List[Dict[str, Any]] = load_history(limit=safe_limit)
    return {
        "status": "success",
        "count": len(entries),
        "entries": entries,
    }


def clear_all_history() -> Dict[str, Any]:
    clear_history()
    notification_manager.notify(
        title=EXT_NAME,
        message="Cleared Process Guard action history.",
        level="notify",
        duration_ms=5000,
    )
    return {"status": "success", "message": "Cleared Process Guard action history."}
