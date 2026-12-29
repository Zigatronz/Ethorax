from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.logger import logger
from core.ui.settings.config_store import BASE_DIR


SUSPENDED_PROCESS_DATA_DIR: Path = (
    BASE_DIR / "userdata" / "suspended_processes"
)
LEGACY_PROCESS_GUARD_DATA_DIR: Path = (
    BASE_DIR / "userdata" / "process_guard"
)

# Compatibility alias for existing callers.
PROCESS_GUARD_DATA_DIR: Path = SUSPENDED_PROCESS_DATA_DIR

MAX_PROCESS_GUARD_HISTORY: int = 300
PROCESS_STATE_LOCK: threading.RLock = threading.RLock()

_RECOVERY_INTERVAL_SECONDS: float = 5.0
_RECOVERY_IDLE_THRESHOLD_SECONDS: float = 5.0

_RECOVERY_LOCK: threading.RLock = threading.RLock()
_RECOVERY_STOP: threading.Event = threading.Event()
_RECOVERY_THREAD: Optional[threading.Thread] = None


def _resolve_suspended_process_data_dir(
    create: bool = False,
) -> Path:
    """Resolve canonical storage and migrate legacy storage when present."""
    canonical = SUSPENDED_PROCESS_DATA_DIR
    legacy = LEGACY_PROCESS_GUARD_DATA_DIR

    if legacy.exists():
        if not legacy.is_dir():
            logger.error(
                f"[ProcessRecovery] Legacy storage path is not a directory: "
                f"{legacy}"
            )
        elif not canonical.exists():
            try:
                if any(legacy.iterdir()):
                    legacy.replace(canonical)
                    logger.info(
                        "[ProcessRecovery] Migrated legacy storage directory "
                        f"to '{canonical}'."
                    )
                else:
                    legacy.rmdir()
                    logger.info(
                        "[ProcessRecovery] Removed empty legacy storage "
                        f"directory '{legacy}'."
                    )
            except OSError as exc:
                logger.error(
                    "[ProcessRecovery] Legacy storage migration failed: "
                    f"{exc}"
                )
        elif canonical.is_dir():
            # Merge only known files when both directories exist.
            for filename in ("state.json", "history.json"):
                old_file = legacy / filename
                new_file = canonical / filename

                if old_file.is_file() and not new_file.exists():
                    try:
                        old_file.replace(new_file)
                        logger.info(
                            "[ProcessRecovery] Migrated legacy "
                            f"{filename} to canonical storage."
                        )
                    except OSError as exc:
                        logger.error(
                            f"[ProcessRecovery] Failed migrating "
                            f"{filename}: {exc}"
                        )
                elif old_file.exists() and new_file.exists():
                    logger.warning(
                        f"[ProcessRecovery] Both storage locations contain "
                        f"{filename}; preserved both files without "
                        "overwriting either."
                    )

            try:
                legacy.rmdir()
            except OSError:
                if legacy.exists():
                    logger.warning(
                        "[ProcessRecovery] Legacy storage directory remains "
                        "because it contains files that were not migrated."
                    )

    if create:
        try:
            canonical.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.error(
                f"[ProcessRecovery] Could not create storage directory "
                f"'{canonical}': {exc}"
            )
            raise

    return canonical


def ensure_suspended_process_data_dir() -> Path:
    path = _resolve_suspended_process_data_dir(create=True)
    logger.debug(
        f"[ProcessRecovery] Storage directory ready: {path}"
    )
    return path


def ensure_process_guard_data_dir() -> Path:
    """Compatibility wrapper for the previous storage API."""
    return ensure_suspended_process_data_dir()


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path = path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(payload, indent=4, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)


def load_process_guard_state() -> Dict[str, Any]:
    with PROCESS_STATE_LOCK:
        path: Path = _resolve_suspended_process_data_dir() / "state.json"
        if not path.is_file():
            logger.debug(
                "[ProcessRecovery] No persisted suspended-process state found."
            )
            return {"suspended": {}}
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if not isinstance(data.get("suspended"), dict):
                    data["suspended"] = {}
                return data
        except Exception as exc:
            logger.error(f"[Process] Failed reading state.json: {exc}")
        return {"suspended": {}}


def save_process_guard_state(state: Dict[str, Any]) -> None:
    with PROCESS_STATE_LOCK:
        _atomic_write_json(ensure_suspended_process_data_dir() / "state.json", state)


def record_process_guard_history(
    action: str,
    target: str,
    details: str,
    level: str = "notify",
    rule_id: str = "",
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "timestamp": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        "epoch": time.time(),
        "action": str(action or "").strip(),
        "target": str(target or "").strip(),
        "details": str(details or "").strip(),
        "level": str(level or "notify").strip().lower(),
        "rule_id": str(rule_id or "").strip(),
    }
    with PROCESS_STATE_LOCK:
        path: Path = ensure_suspended_process_data_dir() / "history.json"
        entries: List[Dict[str, Any]] = []
        if path.is_file():
            try:
                raw: Any = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
                    entries = [dict(x) for x in raw["entries"] if isinstance(x, dict)]
            except Exception:
                entries = []
        entries.append(entry)
        if len(entries) > MAX_PROCESS_GUARD_HISTORY:
            entries = entries[-MAX_PROCESS_GUARD_HISTORY:]
        _atomic_write_json(path, {"version": 1, "entries": entries})
    return entry


def load_process_guard_history(limit: int = 50) -> List[Dict[str, Any]]:
    with PROCESS_STATE_LOCK:
        path: Path = _resolve_suspended_process_data_dir() / "history.json"
        if not path.is_file():
            logger.debug(
                "[ProcessRecovery] No persisted recovery history found."
            )
            return []
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
                entries: List[Dict[str, Any]] = [
                    dict(x) for x in raw["entries"] if isinstance(x, dict)
                ]
                if limit > 0:
                    return entries[-limit:][::-1]
                return entries[::-1]
        except Exception as exc:
            logger.error(f"[Process] Failed reading history.json: {exc}")
        return []


def notify_process_event(
    action: str,
    target: str,
    message: str,
    level: str = "notify",
    rule_id: str = "",
    emit_toast: bool = True,
) -> Dict[str, Any]:
    safe_level: str = level if level in ("notify", "warning", "error") else "notify"
    entry = record_process_guard_history(
        action=action,
        target=target,
        details=message,
        level=safe_level,
        rule_id=rule_id,
    )

    if safe_level == "error":
        logger.error(f"[Process] {action} ({target}): {message}")
    elif safe_level == "warning":
        logger.warning(f"[Process] {action} ({target}): {message}")
    else:
        logger.info(f"[Process] {action} ({target}): {message}")

    if emit_toast:
        try:
            from core.notification import notification_manager

            notification_manager.notify(
                title="Process",
                message=message[:240],
                level=safe_level,
                duration_ms=5000,
            )
        except Exception as exc:
            logger.debug(f"[Process] Notification dispatch skipped: {exc}")
    return entry


def save_suspended_process_record(record: Dict[str, Any]) -> None:
    pid = int(record["pid"])
    with PROCESS_STATE_LOCK:
        state = load_process_guard_state()
        suspended = dict(state.get("suspended", {}))
        suspended[str(pid)] = dict(record)
        state["suspended"] = suspended
        save_process_guard_state(state)


def get_validated_user_idle_seconds() -> Optional[float]:
    if sys.platform == "win32":
        try:
            class _LASTINPUTINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", ctypes.c_uint),
                    ("dwTime", ctypes.c_uint),
                ]

            info = _LASTINPUTINFO()
            info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
                return None

            tick_count = int(ctypes.windll.kernel32.GetTickCount())
            elapsed_ms = (tick_count - int(info.dwTime)) & 0xFFFFFFFF
            return float(elapsed_ms) / 1000.0
        except Exception:
            return None

    try:
        output = subprocess.check_output(
            ["xprintidle"],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        )
        return float(int(output.decode("utf-8").strip())) / 1000.0
    except Exception:
        return None


def _recover_suspended_processes_once() -> None:
    try:
        import psutil
    except ImportError:
        logger.error("[ProcessRecovery] psutil is unavailable; recovery skipped.")
        return

    idle_seconds = get_validated_user_idle_seconds()
    user_is_active = (
        idle_seconds is not None
        and idle_seconds < _RECOVERY_IDLE_THRESHOLD_SECONDS
    )

    state = load_process_guard_state()
    suspended = dict(state.get("suspended", {}))
    changed = False

    for pid_key, record in list(suspended.items()):
        if not isinstance(record, dict):
            continue

        raw_create_time = record.get("create_time")

        # Legacy entries have no reliable process identity. Keep them
        # available for explicit manual recovery; never auto-resume them.
        if isinstance(raw_create_time, bool) or not isinstance(
            raw_create_time, (int, float)
        ):
            continue

        try:
            pid = int(record.get("pid", pid_key))
            process = psutil.Process(pid)
            current_create_time = float(process.create_time())
            expected_create_time = float(raw_create_time)

            if abs(current_create_time - expected_create_time) > 0.01:
                # The original process exited and this PID now belongs
                # to another process. Remove only the stale record.
                suspended.pop(pid_key, None)
                changed = True
                continue

            if not bool(record.get("auto_resume", False)) or not user_is_active:
                continue

            process.resume()
            suspended.pop(pid_key, None)
            changed = True

            name = str(record.get("name") or process.name())
            message = f"Auto-resumed '{name}' (PID {pid}) on user activity."

            try:
                notify_process_event(
                    action="auto_resume",
                    target=f"{name} (PID {pid})",
                    message=message,
                    level="notify",
                    rule_id=str(record.get("rule_id", "")),
                    emit_toast=True,
                )
            except Exception as exc:
                logger.warning(
                    f"[ProcessRecovery] PID {pid} resumed, "
                    f"but notification/history failed: {exc}"
                )

        except psutil.NoSuchProcess:
            suspended.pop(pid_key, None)
            changed = True
        except Exception as exc:
            logger.warning(
                f"[ProcessRecovery] Failed to process tracked PID {pid_key}: {exc}"
            )

    if changed:
        state["suspended"] = suspended
        save_process_guard_state(state)



def _recovery_loop() -> None:
    logger.info("[ProcessRecovery] Recovery worker started.")
    while not _RECOVERY_STOP.is_set():
        try:
            _recover_suspended_processes_once()
        except Exception as exc:
            logger.error(f"[ProcessRecovery] Recovery cycle failed: {exc}")
        _RECOVERY_STOP.wait(_RECOVERY_INTERVAL_SECONDS)
    logger.info("[ProcessRecovery] Recovery worker stopped.")


def start_suspended_process_recovery() -> bool:
    global _RECOVERY_THREAD

    with _RECOVERY_LOCK:
        if (
            _RECOVERY_THREAD is not None
            and _RECOVERY_THREAD.is_alive()
        ):
            logger.debug(
                "[SuspendedProcess] Recovery start rejected: "
                "an existing recovery thread is still active."
            )
            return False

        _RECOVERY_STOP.clear()
        _RECOVERY_THREAD = threading.Thread(
            target=_recovery_loop,
            name="Ethorax-SuspendedProcessRecovery",
            daemon=True,
        )
        _RECOVERY_THREAD.start()

    logger.info("[SuspendedProcess] Recovery thread started.")
    return True


def stop_suspended_process_recovery(
    timeout: float = 2.0,
) -> bool:
    global _RECOVERY_THREAD

    bounded_timeout = max(0.0, float(timeout))

    with _RECOVERY_LOCK:
        _RECOVERY_STOP.set()
        worker = _RECOVERY_THREAD

    was_running = bool(
        worker is not None and worker.is_alive()
    )

    if worker is not None and worker.is_alive():
        worker.join(timeout=bounded_timeout)

    worker_alive = bool(
        worker is not None and worker.is_alive()
    )

    with _RECOVERY_LOCK:
        if (
            _RECOVERY_THREAD is worker
            and worker is not None
            and not worker_alive
        ):
            _RECOVERY_THREAD = None

    if worker_alive:
        logger.warning(
            "[SuspendedProcess] Recovery thread remains active "
            f"after its {bounded_timeout:.3f}s join allowance. "
            "Its ownership reference has been retained."
        )
    elif was_running:
        logger.info(
            "[SuspendedProcess] Recovery thread stopped cleanly."
        )
    else:
        logger.debug(
            "[SuspendedProcess] No active recovery thread required stopping."
        )

    return was_running
