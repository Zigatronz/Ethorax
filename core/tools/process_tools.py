from __future__ import annotations

import ctypes
import os
import sys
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


def _import_psutil() -> Optional[Any]:
    try:
        import psutil

        return psutil
    except ImportError:
        notify_missing_dependency("psutil", "Process Inspection Tools")
        return None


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


def _get_windows_file_description(exe_path: str) -> str:
    if os.name != "nt" or not exe_path or not os.path.isfile(exe_path):
        return ""
    try:
        import win32api

        langs = win32api.GetFileVersionInfo(exe_path, r"\VarFileInfo\Translation")
        if langs:
            lang, codepage = langs[0]
            str_info_path: str = f"\\StringFileInfo\\{lang:04X}{codepage:04X}\\FileDescription"
            desc = win32api.GetFileVersionInfo(exe_path, str_info_path)
            if desc:
                return str(desc).strip()
    except Exception:
        return ""
    return ""


def _has_non_loopback_network(proc: Any) -> bool:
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
