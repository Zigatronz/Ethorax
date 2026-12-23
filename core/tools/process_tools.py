
import ctypes
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from core.dependencies import notify_missing_dependency
from core.logger import logger


VALID_PROCESS_FIELDS: Tuple[str, ...] = (
    "pid",
    "name",
    "cpu_pct",
    "mem_mb",
    "gpu_pct",
    "net_active",
    "disk_rate",
    "exe",
    "cmdline",
    "description",
    "status",
)

DEFAULT_PROCESS_FIELDS: List[str] = ["pid", "name", "net_active"]

SORT_KEY_ALIASES: Dict[str, str] = {
    "cpu": "cpu_pct",
    "cpu_pct": "cpu_pct",
    "ram": "mem_mb",
    "mem": "mem_mb",
    "mem_mb": "mem_mb",
    "gpu": "gpu_pct",
    "gpu_pct": "gpu_pct",
    "net": "net_active",
    "net_active": "net_active",
    "disk": "disk_rate",
    "disk_rate": "disk_rate",
    "name": "name",
    "pid": "pid",
}

PROTECTED_PROCESS_NAMES: Set[str] = {
    "system",
    "system idle process",
    "registry",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "svchost.exe",
    "dwm.exe",
    "explorer.exe",
    "python.exe",
    "pythonw.exe",
    "python",
    "python3",
    "ollama.exe",
    "ollama",
    "systemd",
    "sshd",
    "tailscaled",
    "tailscale-ipn.exe",
}

from core.services.suspended_process_service import PROCESS_STATE_LOCK
TERMINATING_PIDS: Set[int] = set()
TERMINATING_LOCK: threading.RLock = threading.RLock()


def _import_psutil() -> Optional[Any]:
    try:
        import psutil

        return psutil
    except ImportError:
        notify_missing_dependency("psutil", "Process Management Tools")
        return None


def ensure_process_guard_data_dir() -> Path:
    from core.services.suspended_process_service import ensure_process_guard_data_dir as service_call

    return service_call()






def load_process_guard_state() -> Dict[str, Any]:
    from core.services.suspended_process_service import load_process_guard_state as service_call

    return service_call()



def save_process_guard_state(state: Dict[str, Any]) -> None:
    from core.services.suspended_process_service import save_process_guard_state as service_call

    service_call(state)



def record_process_guard_history(
    action: str,
    target: str,
    details: str,
    level: str = "notify",
    rule_id: str = "",
) -> Dict[str, Any]:
    from core.services.suspended_process_service import record_process_guard_history as service_call

    return service_call(action, target, details, level, rule_id)



def load_process_guard_history(limit: int = 50) -> List[Dict[str, Any]]:
    from core.services.suspended_process_service import load_process_guard_history as service_call

    return service_call(limit)



def notify_process_event(
    action: str,
    target: str,
    message: str,
    level: str = "notify",
    rule_id: str = "",
    emit_toast: bool = True,
) -> Dict[str, Any]:
    from core.services.suspended_process_service import notify_process_event as service_call

    return service_call(action, target, message, level, rule_id, emit_toast)



def is_likely_os_process(exe_path: str) -> str:
    if not exe_path:
        return "unknown"

    normalized: str = os.path.normcase(os.path.abspath(exe_path))

    if os.name == "nt":
        windows_dir: str = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows"))
        if normalized.startswith(windows_dir + os.sep):
            return "os"
        return "non-os"

    os_prefixes: Tuple[str, ...] = (
        "/usr/bin/",
        "/usr/sbin/",
        "/bin/",
        "/sbin/",
        "/lib/",
        "/usr/lib/",
    )
    if normalized.startswith(os_prefixes):
        return "os"
    return "non-os"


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


def get_active_window_pids_windows() -> Set[int]:
    pids: Set[int] = set()
    if os.name != "nt":
        return pids

    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            fg_pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(fg_pid))
            if fg_pid.value:
                pids.add(int(fg_pid.value))

        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _callback(win_hwnd: Any, _lparam: Any) -> bool:
            if user32.IsWindowVisible(win_hwnd):
                length: int = int(user32.GetWindowTextLengthW(win_hwnd))
                if length > 0:
                    w_pid = ctypes.c_ulong(0)
                    user32.GetWindowThreadProcessId(win_hwnd, ctypes.byref(w_pid))
                    if w_pid.value:
                        pids.add(int(w_pid.value))
            return True

        user32.EnumWindows(enum_proc(_callback), 0)
    except Exception as exc:
        logger.debug(f"[ProcessTools] Windows active window enumeration error: {exc}")

    return pids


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
        logger.debug(f"[ProcessTools] Windows WM_CLOSE failed for PID {pid}: {exc}")
    return sent_any


def _get_windows_file_description(exe_path: str) -> str:
    if os.name != "nt" or not exe_path or not os.path.isfile(exe_path):
        return ""

    try:
        import win32api

        langs_raw: Any = win32api.GetFileVersionInfo(
            exe_path,
            r"\VarFileInfo\Translation",
        )

        if isinstance(langs_raw, (list, tuple)) and langs_raw:
            first_lang: Any = langs_raw[0]

            if isinstance(first_lang, (list, tuple)) and len(first_lang) >= 2:
                lang: int = int(first_lang[0])
                codepage: int = int(first_lang[1])

                str_info_path: str = (
                    f"\\StringFileInfo\\{lang:04X}{codepage:04X}"
                    "\\FileDescription"
                )

                desc: Any = win32api.GetFileVersionInfo(
                    exe_path,
                    str_info_path,
                )

                if desc:
                    return str(desc).strip()

    except Exception:
        return ""

    return ""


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


def _has_non_loopback_network(proc: Any) -> bool:
    return has_active_network(proc)


def _normalize_fields(raw_fields: Any) -> List[str]:
    if not raw_fields:
        return list(DEFAULT_PROCESS_FIELDS)
    if isinstance(raw_fields, str):
        raw_fields = [part.strip() for part in raw_fields.split(",") if part.strip()]
    if not isinstance(raw_fields, list):
        return list(DEFAULT_PROCESS_FIELDS)

    selected: List[str] = []
    for item in raw_fields:
        token: str = str(item or "").strip().lower()
        if token in VALID_PROCESS_FIELDS and token not in selected:
            selected.append(token)
    return selected or list(DEFAULT_PROCESS_FIELDS)


def _sample_disk_rates(procs: List[Any], interval: float = 0.15) -> Dict[int, float]:
    before: Dict[int, int] = {}
    for proc in procs:
        try:
            io = proc.io_counters()
            before[int(proc.pid)] = int(io.read_bytes) + int(io.write_bytes)
        except Exception:
            continue

    if not before:
        return {}

    time.sleep(max(0.05, interval))
    rates: Dict[int, float] = {}
    for proc in procs:
        pid: int = int(proc.pid)
        if pid not in before:
            continue
        try:
            io = proc.io_counters()
            after_bytes: int = int(io.read_bytes) + int(io.write_bytes)
            delta: int = max(0, after_bytes - before[pid])
            rates[pid] = round((delta / interval) / 1024.0, 2)
        except Exception:
            rates[pid] = 0.0
    return rates


def list_processes_by_category(category: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    psutil = _import_psutil()
    if psutil is None:
        return {
            "status": "error",
            "message": "Missing library 'psutil'. Run: pip install psutil",
        }

    name_contains: str = str(arguments.get("name_contains", "") or "").strip().lower()
    fields: List[str] = _normalize_fields(arguments.get("fields"))
    raw_sort: str = str(arguments.get("sort_by", "cpu") or "cpu").strip().lower()
    sort_field: str = SORT_KEY_ALIASES.get(raw_sort, "cpu_pct")
    sort_order: str = str(arguments.get("sort_order", "desc") or "desc").strip().lower()
    reverse_sort: bool = sort_order != "asc"
    collapse_by_name: bool = bool(arguments.get("collapse_by_name", False))

    try:
        limit: int = max(1, min(100, int(arguments.get("limit", 15))))
    except Exception:
        limit = 15

    min_cpu_raw: Any = arguments.get("min_cpu_pct")
    min_mem_raw: Any = arguments.get("min_mem_mb")
    has_network_filter: Any = arguments.get("has_network")

    min_cpu: Optional[float] = float(min_cpu_raw) if min_cpu_raw is not None else None
    min_mem: Optional[float] = float(min_mem_raw) if min_mem_raw is not None else None
    net_filter: Optional[bool] = (
        bool(has_network_filter) if has_network_filter is not None else None
    )

    needed_metrics: Set[str] = set(fields) | {sort_field}
    if min_cpu is not None:
        needed_metrics.add("cpu_pct")
    if min_mem is not None:
        needed_metrics.add("mem_mb")
    if net_filter is not None:
        needed_metrics.add("net_active")

    active_window_pids: Set[int] = (
        get_active_window_pids_windows() if os.name == "nt" else set()
    )

    attrs: List[str] = ["pid", "name", "exe"]
    if "mem_mb" in needed_metrics:
        attrs.append("memory_info")
    if "cmdline" in needed_metrics:
        attrs.append("cmdline")
    if "status" in needed_metrics:
        attrs.append("status")

    matched_procs: List[Tuple[Any, Dict[str, Any]]] = []
    for proc in psutil.process_iter(attrs):
        try:
            info: Dict[str, Any] = dict(proc.info)
            pid: int = int(info.get("pid") or 0)
            name: str = str(info.get("name") or "")
            exe: str = str(info.get("exe") or "")

            if name_contains and name_contains not in name.lower():
                continue

            origin: str = is_likely_os_process(exe)
            if category == "system":
                if origin != "os":
                    continue
            elif category == "active":
                if origin == "os":
                    continue
                if os.name == "nt" and pid not in active_window_pids:
                    continue
            elif category == "background":
                if origin == "os":
                    continue
                if os.name == "nt" and pid in active_window_pids:
                    continue

            matched_procs.append((proc, info))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    # Prime CPU measurement once for matched processes when CPU is requested
    if "cpu_pct" in needed_metrics and matched_procs:
        for proc, _info in matched_procs:
            try:
                proc.cpu_percent(interval=None)
            except Exception:
                continue
        time.sleep(0.12)

    disk_rates: Dict[int, float] = {}
    if "disk_rate" in needed_metrics and matched_procs:
        disk_rates = _sample_disk_rates([p for p, _i in matched_procs], interval=0.12)

    full_rows: List[Dict[str, Any]] = []
    for proc, info in matched_procs:
        try:
            pid = int(info.get("pid") or 0)
            name = str(info.get("name") or "")
            exe = str(info.get("exe") or "")

            cpu_val: float = 0.0
            if "cpu_pct" in needed_metrics:
                cpu_val = round(float(proc.cpu_percent(interval=None)), 1)
                if min_cpu is not None and cpu_val < min_cpu:
                    continue

            mem_val: float = 0.0
            if "mem_mb" in needed_metrics:
                mem_info = info.get("memory_info")
                rss_bytes: int = int(getattr(mem_info, "rss", 0) or 0)
                mem_val = round(rss_bytes / (1024.0 * 1024.0), 1)
                if min_mem is not None and mem_val < min_mem:
                    continue

            net_val: bool = False
            if "net_active" in needed_metrics:
                net_val = _has_non_loopback_network(proc)
                if net_filter is not None and net_val != net_filter:
                    continue

            row: Dict[str, Any] = {
                "pid": pid,
                "name": name,
                "cpu_pct": cpu_val,
                "mem_mb": mem_val,
                "gpu_pct": 0.0,
                "net_active": net_val,
                "disk_rate": float(disk_rates.get(pid, 0.0)),
                "exe": exe,
                "cmdline": " ".join(info.get("cmdline") or [])[:220] if "cmdline" in needed_metrics else "",
                "description": _get_windows_file_description(exe) if "description" in needed_metrics else "",
                "status": str(info.get("status") or ""),
            }
            full_rows.append(row)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if collapse_by_name:
        grouped: Dict[str, Dict[str, Any]] = {}
        for row in full_rows:
            key: str = str(row["name"]).lower()
            if key not in grouped:
                entry: Dict[str, Any] = dict(row)
                entry["instance_count"] = 1
                grouped[key] = entry
            else:
                agg: Dict[str, Any] = grouped[key]
                agg["instance_count"] = int(agg["instance_count"]) + 1
                agg["cpu_pct"] = round(float(agg["cpu_pct"]) + float(row["cpu_pct"]), 1)
                agg["mem_mb"] = round(float(agg["mem_mb"]) + float(row["mem_mb"]), 1)
                agg["disk_rate"] = round(float(agg["disk_rate"]) + float(row["disk_rate"]), 2)
                agg["net_active"] = bool(agg["net_active"]) or bool(row["net_active"])
        full_rows = list(grouped.values())

    def _sort_key(item: Dict[str, Any]) -> Any:
        val: Any = item.get(sort_field)
        if sort_field == "name":
            return str(val or "").lower()
        if isinstance(val, bool):
            return 1 if val else 0
        if isinstance(val, (int, float)):
            return float(val)
        return 0.0

    full_rows.sort(key=_sort_key, reverse=reverse_sort)
    total_matched: int = len(full_rows)
    sliced: List[Dict[str, Any]] = full_rows[:limit]

    compact_rows: List[Dict[str, Any]] = []
    for row in sliced:
        out_item: Dict[str, Any] = {f: row[f] for f in fields if f in row}
        if collapse_by_name and "instance_count" in row:
            out_item["instance_count"] = row["instance_count"]
        compact_rows.append(out_item)

    return {
        "status": "success",
        "category": category,
        "sort_by": sort_field,
        "sort_order": "desc" if reverse_sort else "asc",
        "fields": fields,
        "total_matched": total_matched,
        "returned": len(compact_rows),
        "truncated": total_matched > len(compact_rows),
        "processes": compact_rows,
    }


def find_processes(arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Find running processes using read-only metadata filters."""
    psutil = _import_psutil()
    if psutil is None:
        return {
            "status": "error",
            "message": "Missing library 'psutil'. Run: pip install psutil",
            "processes": [],
        }

    process_name: str = str(arguments.get("process_name", "") or "").strip().lower()
    exe_contains: str = str(arguments.get("exe_contains", "") or "").strip().lower()
    raw_folder: str = str(arguments.get("folder_path", "") or "").strip()

    if not process_name and not exe_contains and not raw_folder:
        return {
            "status": "error",
            "message": "Provide at least one filter: process_name, exe_contains, or folder_path.",
            "processes": [],
        }

    try:
        limit: int = max(1, min(100, int(arguments.get("limit", 50))))
    except (TypeError, ValueError, OverflowError):
        limit = 50

    folder_filter: str = ""
    if raw_folder:
        folder_filter = os.path.normcase(
            os.path.abspath(os.path.expandvars(raw_folder))
        )

    results: List[Dict[str, Any]] = []
    total_matched: int = 0

    for proc in psutil.process_iter(
        ["pid", "name", "exe", "username", "create_time"]
    ):
        try:
            info: Dict[str, Any] = proc.info
            pid: int = int(info.get("pid") or 0)
            name: str = str(info.get("name") or "")
            exe: str = str(info.get("exe") or "")
            username: str = str(info.get("username") or "")
            create_time_raw: Any = info.get("create_time")

            if process_name and process_name not in name.lower():
                continue

            if exe_contains and exe_contains not in exe.lower():
                continue

            if folder_filter:
                if not exe:
                    continue

                exe_path: str = os.path.normcase(os.path.abspath(exe))
                try:
                    if os.path.commonpath(
                        [folder_filter, exe_path]
                    ) != folder_filter:
                        continue
                except ValueError:
                    continue

            create_time: Optional[float]
            if create_time_raw is None:
                create_time = None
            else:
                create_time = float(create_time_raw)

            total_matched += 1

            if len(results) < limit:
                results.append({
                    "pid": pid,
                    "name": name,
                    "exe": exe,
                    "folder": os.path.dirname(exe) if exe else "",
                    "username": username,
                    "create_time": create_time,
                })

        except (
            psutil.NoSuchProcess,
            psutil.AccessDenied,
            psutil.ZombieProcess,
            OSError,
            TypeError,
            ValueError,
        ):
            continue

    return {
        "status": "success",
        "total_matched": total_matched,
        "returned": len(results),
        "truncated": total_matched > len(results),
        "processes": results,
    }


def is_process_exist(arguments: Dict[str, Any]) -> Dict[str, Any]:
    psutil = _import_psutil()
    if psutil is None:
        return {
            "status": "error",
            "exists": False,
            "message": "Missing library 'psutil'. Run: pip install psutil",
        }

    raw_name: str = str(arguments.get("name", "") or "").strip()
    if not raw_name:
        return {
            "status": "error",
            "exists": False,
            "message": "Missing required 'name' argument.",
        }

    query: str = raw_name.lower()
    query_stem: str = query[:-4] if query.endswith(".exe") else query
    exact_match: bool = bool(arguments.get("exact_match", False))

    for proc in psutil.process_iter(["name"]):
        try:
            proc_name: str = str(proc.info.get("name") or "").strip().lower()
            if not proc_name:
                continue
            proc_stem: str = proc_name[:-4] if proc_name.endswith(".exe") else proc_name
            if exact_match:
                if proc_name == query or proc_stem == query_stem:
                    return {"status": "success", "exists": True}
            else:
                if query in proc_name or (query_stem and query_stem in proc_stem):
                    return {"status": "success", "exists": True}
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    return {"status": "success", "exists": False}


def _is_protected_process(proc_name: str, pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return True
    low: str = str(proc_name or "").strip().lower()
    if not low:
        return False
    return low in PROTECTED_PROCESS_NAMES


def _read_expected_create_time(
    arguments: Dict[str, Any],
) -> Tuple[Optional[float], Optional[str]]:
    raw_value: Any = arguments.get("create_time")
    if raw_value is None or str(raw_value).strip() == "":
        return None, None

    try:
        expected: float = float(raw_value)
    except (TypeError, ValueError, OverflowError):
        return None, "Invalid process create_time."

    if not math.isfinite(expected) or expected <= 0:
        return None, "Invalid process create_time."

    return expected, None


def _matches_expected_create_time(
    proc: Any,
    expected_create_time: Optional[float],
) -> bool:
    if expected_create_time is None:
        return True

    try:
        actual_create_time: float = float(proc.create_time())
    except Exception:
        return False

    return (
        math.isfinite(actual_create_time)
        and abs(actual_create_time - expected_create_time) <= 0.01
    )


def _resolve_target_processes(
    psutil: Any,
    arguments: Dict[str, Any],
    allow_protected_resume: bool = False,
) -> Tuple[List[Any], Optional[str]]:
    raw_pid: Any = arguments.get("pid")
    raw_name: str = str(
        arguments.get("process_name") or arguments.get("name") or ""
    ).strip()
    exact_match: bool = bool(arguments.get("exact_match", False))
    expected_create_time, identity_error = _read_expected_create_time(arguments)
    if identity_error:
        return [], identity_error

    if raw_pid is not None and str(raw_pid).strip() != "":
        try:
            pid_int: int = int(raw_pid)
        except Exception:
            return [], f"Invalid PID '{raw_pid}'."
        if pid_int <= 0 or (not allow_protected_resume and pid_int == os.getpid()):
            return [], f"Refusing to operate on Ethorax or invalid PID {pid_int}."
        try:
            proc = psutil.Process(pid_int)
            if not _matches_expected_create_time(proc, expected_create_time):
                return [], (
                    f"Process identity mismatch for PID {pid_int}; "
                    "the target may have exited or been replaced."
                )
            p_name: str = str(proc.name() or "")
            if not allow_protected_resume and _is_protected_process(p_name, pid_int):
                return [], f"Refusing to modify protected OS/runtime process '{p_name}' (PID {pid_int})."
            return [proc], None
        except psutil.NoSuchProcess:
            return [], f"Process PID {pid_int} was not found."
        except psutil.AccessDenied:
            return [], f"Access denied inspecting PID {pid_int}."

    if not raw_name:
        return [], "Provide either 'pid' or 'process_name'."

    query: str = raw_name.lower()
    query_stem: str = query[:-4] if query.endswith(".exe") else query
    if not allow_protected_resume and query in PROTECTED_PROCESS_NAMES:
        return [], f"Refusing to modify protected OS/runtime process '{raw_name}'."

    matches: List[Any] = []
    skipped_protected: List[str] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            info: Dict[str, Any] = dict(proc.info)
            pid: int = int(info.get("pid") or 0)
            p_name = str(info.get("name") or "")
            p_low: str = p_name.lower()
            p_stem: str = p_low[:-4] if p_low.endswith(".exe") else p_low
            is_match: bool = (
                (p_low == query or p_stem == query_stem)
                if exact_match
                else (query in p_low or bool(query_stem and query_stem in p_stem))
            )
            if not is_match:
                continue
            if not allow_protected_resume and _is_protected_process(p_name, pid):
                skipped_protected.append(f"{p_name} ({pid})")
                continue
            matches.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if not matches and skipped_protected:
        return [], f"Matched protected process(es) only ({', '.join(skipped_protected)}); action blocked."
    if not matches:
        return [], f"No running process matching '{raw_name}' found."
    return matches, None


def suspend_process_record(
    proc: Any,
    rule_id: str = "manual",
    auto_resume: bool = False,
    emit_toast: bool = True,
    expected_create_time: Optional[float] = None,
) -> Tuple[bool, str]:
    psutil = _import_psutil()
    pid: int = int(proc.pid)

    try:
        name: str = str(proc.name() or f"PID-{pid}")
        create_time: float = float(proc.create_time())
    except Exception as exc:
        return False, f"Could not verify process identity for PID {pid}: {exc}"

    if _is_protected_process(name, pid):
        return False, f"Refusing to suspend protected process '{name}' (PID {pid})."

    if expected_create_time is not None and not _matches_expected_create_time(
        proc, expected_create_time
    ):
        return False, (
            f"Process identity changed for PID {pid}; suspend was cancelled."
        )

    try:
        proc.suspend()
    except Exception as exc:
        is_no_such = bool(
            psutil is not None and isinstance(exc, psutil.NoSuchProcess)
        )
        is_denied = bool(
            psutil is not None and isinstance(exc, psutil.AccessDenied)
        )
        if is_no_such:
            return False, f"Process '{name}' (PID {pid}) exited before suspend."
        if is_denied:
            return False, f"Access denied suspending '{name}' (PID {pid})."
        return False, f"Failed suspending '{name}' (PID {pid}): {exc}"

    record = {
        "pid": pid,
        "name": name,
        "create_time": create_time,
        "rule_id": rule_id,
        "auto_resume": bool(auto_resume),
        "suspended_at": time.time(),
    }

    try:
        from core.services.suspended_process_service import (
            save_suspended_process_record,
        )

        save_suspended_process_record(record)
    except Exception as exc:
        try:
            proc.resume()
            rollback_message = " The process was resumed after persistence failed."
        except Exception as rollback_exc:
            rollback_message = (
                " CRITICAL: rollback resume failed. "
                "The process may remain suspended and is not tracked. "
                f"Rollback error: {rollback_exc}"
            )

        return (
            False,
            f"Failed to persist suspended process '{name}' (PID {pid}): "
            f"{exc}.{rollback_message}",
        )

    msg = f"Suspended '{name}' (PID {pid}) via rule '{rule_id}'."

    # Notification/history failure must not undo a successfully persisted
    # suspension record or resume a process that is still tracked as suspended.
    try:
        notify_process_event(
            action="suspend",
            target=f"{name} (PID {pid})",
            message=msg,
            level="notify",
            rule_id=rule_id,
            emit_toast=emit_toast,
        )
    except Exception as exc:
        logger.warning(
            f"[Process] Suspension succeeded for PID {pid}, "
            f"but notification/history failed: {exc}"
        )

    return True, msg




def suspend_process_tool(arguments: Dict[str, Any]) -> Dict[str, Any]:
    psutil = _import_psutil()
    if psutil is None:
        return {"status": "error", "message": "Missing library 'psutil'. Run: pip install psutil"}

    targets, err = _resolve_target_processes(psutil, arguments)
    if err:
        return {"status": "error", "message": err}

    expected_create_time, identity_error = _read_expected_create_time(arguments)
    if identity_error:
        return {"status": "error", "message": identity_error}

    rule_id: str = str(arguments.get("rule_id") or "manual").strip() or "manual"
    auto_resume: bool = bool(arguments.get("auto_resume", False))
    suspended: List[Dict[str, Any]] = []
    errors: List[str] = []

    for proc in targets:
        pid: int = int(proc.pid)
        try:
            name: str = str(proc.name() or f"PID-{pid}")
        except Exception:
            name = f"PID-{pid}"
        ok, msg = suspend_process_record(
            proc,
            rule_id=rule_id,
            auto_resume=auto_resume,
            emit_toast=False,
            expected_create_time=expected_create_time,
        )
        if ok:
            suspended.append({"pid": pid, "name": name})
        else:
            errors.append(msg)

    if not suspended:
        return {"status": "error", "message": "; ".join(errors) or "Failed to suspend matching processes."}
    return {
        "status": "success" if not errors else "partial",
        "suspended": suspended,
        "count": len(suspended),
        "errors": errors,
        "message": f"Suspended {len(suspended)} process(es).",
    }


def resume_process_tool(arguments: Dict[str, Any]) -> Dict[str, Any]:
    psutil = _import_psutil()
    if psutil is None:
        return {"status": "error", "message": "Missing library 'psutil'. Run: pip install psutil"}

    raw_pid: Any = arguments.get("pid")
    raw_name: str = str(arguments.get("process_name") or arguments.get("name") or "").strip().lower()
    reason: str = str(arguments.get("reason") or "manual").strip() or "manual"
    resumed: List[Dict[str, Any]] = []
    resumed_pids: Set[int] = set()
    errors: List[str] = []

    pid_filter: Optional[int] = None
    if raw_pid is not None and str(raw_pid).strip() != "":
        try:
            pid_filter = int(raw_pid)
        except Exception:
            return {"status": "error", "message": f"Invalid PID '{raw_pid}'."}

    # First check suspended state tracking
    with PROCESS_STATE_LOCK:
        state: Dict[str, Any] = load_process_guard_state()
        suspended_map: Dict[str, Dict[str, Any]] = dict(state.get("suspended", {}))
        for pid_str, entry in list(suspended_map.items()):
            entry_pid: int = int(pid_str)
            entry_name: str = str(entry.get("name", ""))
            entry_rule: str = str(entry.get("rule_id", ""))
            if pid_filter is not None and entry_pid != pid_filter:
                continue
            if raw_name and raw_name not in entry_name.lower():
                continue
            try:
                if psutil.pid_exists(entry_pid):
                    psutil.Process(entry_pid).resume()
                    resumed.append({"pid": entry_pid, "name": entry_name, "rule_id": entry_rule})
                    resumed_pids.add(entry_pid)
                suspended_map.pop(pid_str, None)
            except Exception as exc:
                errors.append(f"PID {entry_pid} ({entry_name}): {exc}")

        state["suspended"] = suspended_map
        save_process_guard_state(state)

    # Also handle explicitly targeted PID or process_name even if suspended outside Ethorax
    if pid_filter is not None or raw_name:
        targets, err = _resolve_target_processes(psutil, arguments, allow_protected_resume=True)
        if targets:
            for proc in targets:
                p_id: int = int(proc.pid)
                if p_id in resumed_pids:
                    continue
                try:
                    p_status: str = str(proc.status() or "").lower()
                    if p_status == "stopped" or pid_filter is not None:
                        proc.resume()
                        p_name: str = str(proc.name() or f"PID-{p_id}")
                        resumed.append({"pid": p_id, "name": p_name, "rule_id": "manual"})
                        resumed_pids.add(p_id)
                except Exception as exc:
                    errors.append(f"PID {p_id}: {exc}")
        elif not resumed and err and errors:
            errors.append(err)

    if not resumed and errors:
        return {"status": "error", "message": "; ".join(errors)}
    if not resumed:
        return {
            "status": "success",
            "resumed": [],
            "count": 0,
            "message": "No matching suspended processes found to resume.",
        }

    names_str: str = ", ".join(f"{item['name']} ({item['pid']})" for item in resumed)
    prefix: str = "Auto-resumed" if reason == "auto" else "Resumed"
    msg: str = f"{prefix} {len(resumed)} process(es): {names_str}."
    notify_process_event(
        action="auto_resume" if reason == "auto" else "resume",
        target=names_str,
        message=msg,
        level="notify",
        rule_id=str(resumed[0].get("rule_id", "")),
        emit_toast=bool(arguments.get("notify", reason == "auto")),
    )
    return {
        "status": "success" if not errors else "partial",
        "resumed": resumed,
        "count": len(resumed),
        "errors": errors,
        "message": msg,
    }


def _two_stage_terminate_worker(
    pid: int,
    name: str,
    grace_seconds: int,
    rule_id: str,
    force_after_grace: bool = True,
    expected_create_time: Optional[float] = None,
) -> Dict[str, Any]:
    psutil = _import_psutil()
    if psutil is None:
        with TERMINATING_LOCK:
            TERMINATING_PIDS.discard(pid)
        return {"pid": pid, "name": name, "outcome": "error", "message": "psutil missing"}

    try:
        proc = psutil.Process(pid)
        if not _matches_expected_create_time(proc, expected_create_time):
            return {
                "pid": pid,
                "name": name,
                "outcome": "identity_mismatch",
                "message": (
                    f"Process identity changed for PID {pid}; "
                    "termination was cancelled."
                ),
            }

        notify_process_event(
            action="soft_close",
            target=f"{name} (PID {pid})",
            message=f"Sending soft close to '{name}' (PID {pid}) with {grace_seconds}s grace.",
            level="notify",
            rule_id=rule_id,
            emit_toast=False,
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
            msg: str = f"Closed '{name}' (PID {pid}) gracefully."
            notify_process_event(
                action="closed_gracefully",
                target=f"{name} (PID {pid})",
                message=msg,
                level="notify",
                rule_id=rule_id,
                emit_toast=rule_id != "manual",
            )
            return {"pid": pid, "name": name, "outcome": "closed_gracefully", "message": msg}
        except psutil.TimeoutExpired:
            if force_after_grace:
                force_proc = psutil.Process(pid)
                if not _matches_expected_create_time(
                    force_proc, expected_create_time
                ):
                    return {
                        "pid": pid,
                        "name": name,
                        "outcome": "identity_mismatch",
                        "message": (
                            f"Process identity changed for PID {pid}; "
                            "force kill was cancelled."
                        ),
                    }
                force_proc.kill()
                msg = f"Force-killed '{name}' (PID {pid}) after {grace_seconds}s grace timeout."
                notify_process_event(
                    action="force_kill",
                    target=f"{name} (PID {pid})",
                    message=msg,
                    level="warning",
                    rule_id=rule_id,
                    emit_toast=rule_id != "manual",
                )
                return {"pid": pid, "name": name, "outcome": "force_killed", "message": msg}
            msg = f"Soft-close sent to '{name}' (PID {pid}), still running after {grace_seconds}s grace."
            return {"pid": pid, "name": name, "outcome": "timeout_running", "message": msg}
    except Exception as exc:
        err_msg: str = f"Termination finished with warning for '{name}' (PID {pid}): {exc}"
        notify_process_event(
            action="terminate_error",
            target=f"{name} (PID {pid})",
            message=err_msg,
            level="warning",
            rule_id=rule_id,
            emit_toast=False,
        )
        return {"pid": pid, "name": name, "outcome": "error", "message": err_msg}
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
        args=(pid, name, max(1, int(grace_seconds)), rule_id, True),
        name=f"ProcessGuard-Kill-{pid}",
        daemon=True,
    ).start()


def close_process_tool(arguments: Dict[str, Any]) -> Dict[str, Any]:
    psutil = _import_psutil()
    if psutil is None:
        return {"status": "error", "message": "Missing library 'psutil'. Run: pip install psutil"}

    targets, err = _resolve_target_processes(psutil, arguments)
    if err:
        return {"status": "error", "message": err}

    try:
        grace_seconds: int = max(1, min(60, int(arguments.get("grace_seconds", 8) or 8)))
    except Exception:
        grace_seconds = 8
    force_after_grace: bool = bool(arguments.get("force_after_grace", True))
    expected_create_time, identity_error = _read_expected_create_time(arguments)
    if identity_error:
        return {"status": "error", "message": identity_error}

    results: List[Dict[str, Any]] = []
    for proc in targets:
        pid: int = int(proc.pid)
        try:
            name: str = str(proc.name() or f"PID-{pid}")
        except Exception:
            name = f"PID-{pid}"
        with TERMINATING_LOCK:
            TERMINATING_PIDS.add(pid)
        res = _two_stage_terminate_worker(
            pid=pid,
            name=name,
            grace_seconds=grace_seconds,
            rule_id="manual",
            force_after_grace=force_after_grace,
            expected_create_time=expected_create_time,
        )
        results.append(res)

    ok_count: int = sum(1 for r in results if r.get("outcome") in ("closed_gracefully", "force_killed"))
    return {
        "status": "success" if ok_count == len(results) else ("partial" if ok_count > 0 else "error"),
        "count": len(results),
        "results": results,
        "message": "; ".join(str(r.get("message", "")) for r in results),
    }


def kill_process_tool(arguments: Dict[str, Any]) -> Dict[str, Any]:
    psutil = _import_psutil()
    if psutil is None:
        return {"status": "error", "message": "Missing library 'psutil'. Run: pip install psutil"}

    targets, err = _resolve_target_processes(psutil, arguments)
    if err:
        return {"status": "error", "message": err}

    killed: List[Dict[str, Any]] = []
    errors: List[str] = []
    for proc in targets:
        pid: int = int(proc.pid)
        try:
            name: str = str(proc.name() or f"PID-{pid}")
        except Exception:
            name = f"PID-{pid}"
        try:
            proc.kill()
            msg: str = f"Force-killed '{name}' (PID {pid})."
            notify_process_event(
                action="force_kill",
                target=f"{name} (PID {pid})",
                message=msg,
                level="warning",
                rule_id="manual",
                emit_toast=False,
            )
            killed.append({"pid": pid, "name": name})
        except Exception as exc:
            err_msg: str = f"Failed killing '{name}' (PID {pid}): {exc}"
            errors.append(err_msg)

    if not killed:
        return {"status": "error", "message": "; ".join(errors) or "Failed to kill process."}
    return {
        "status": "success" if not errors else "partial",
        "killed": killed,
        "count": len(killed),
        "errors": errors,
        "message": f"Killed {len(killed)} process(es).",
    }

