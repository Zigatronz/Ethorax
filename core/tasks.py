from __future__ import annotations
import calendar
import copy
import fnmatch
import json
import os
import re
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import (
    QCoreApplication,
    QFileSystemWatcher,
    QObject,
    QRunnable,
    QThread,
    QThreadPool,
    QTimer,
    Qt,
    Signal,
)
from core.logger import logger
from core.settings import get_configured_slm_model, get_ollama_base_url
from core.task_flow import (
    contains_flow_constructs,
    describe_flow_steps,
    execute_flow_steps,
    extract_flow_move_destinations,
    normalize_flow_steps,
    render_flow_template,
)


# Base Ethorax root directory
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Storage directory for individual task JSON files
TASKS_DIR: Path = BASE_DIR / "userdata" / "tasks"

# Safe upper cap for a single QTimer interval (~23 days in milliseconds)
MAX_QTIMER_MS: int = 2_000_000_000

# Missed-schedule startup catch-up grace window (24 hours)
MISSED_GRACE_WINDOW_SEC: int = 86_400

# Built-in default Memory Optimization task identifier
DEFAULT_MEMORY_OPT_TASK_ID: str = "task_memory_auto_optimize"

# Valid guard condition comparison operators
VALID_OPERATORS: Tuple[str, ...] = ("==", "!=", ">", "<", ">=", "<=", "contains", "regex")

# Schedule type aliases mapped cleanly to lightweight OS-event folder watchdog
_WATCH_SCHEDULE_ALIASES: Set[str] = {
    "watch",
    "watchdog",
    "folder_watch",
    "file_watch",
    "fs_watch",
    "directory_watch",
}

# Incomplete/temp suffixes ignored by default during folder watch events
_TEMP_WATCH_SUFFIXES: Tuple[str, ...] = (
    ".crdownload",
    ".part",
    ".partial",
    ".tmp",
    ".opdownload",
    ".download",
    ".swp",
    "~",
)

# Directories skipped during recursive folder watching to keep OS handle count lightweight
_IGNORED_WATCH_DIRS: Set[str] = {
    "__pycache__",
    ".git",
    ".pytest_cache",
    ".mypy_cache",
    "node_modules",
}

# Safety cap for watched directories in recursive mode
_MAX_RECURSIVE_WATCH_DIRS: int = 200

# Grace window (seconds) to ignore transient delete+rename atomic saves when watching new files only
_ATOMIC_SAVE_GRACE_SEC: float = 3.0

# Aliases normalized into canonical watch event names ('created' or 'modified')
_WATCH_EVENT_ALIASES: Dict[str, str] = {
    "created": "created",
    "create": "created",
    "new": "created",
    "new_file": "created",
    "new_files": "created",
    "new_only": "created",
    "created_only": "created",
    "added": "created",
    "add": "created",
    "modified": "modified",
    "modify": "modified",
    "changed": "modified",
    "change": "modified",
    "updated": "modified",
    "update": "modified",
    "edited": "modified",
    "edit": "modified",
}


def _normalize_watch_extensions(raw_exts: Any) -> List[str]:
    # Normalizes extension specs like 'pdf', '.PDF', '*.png', or ['.pdf', 'docx'] -> ['.pdf', '.docx']
    tokens: List[str] = []
    if isinstance(raw_exts, str):
        tokens = [p.strip() for p in re.split(r"[,;\s]+", raw_exts) if p.strip()]
    elif isinstance(raw_exts, (list, tuple, set)):
        for item in raw_exts:
            for part in re.split(r"[,;\s]+", str(item or "").strip()):
                if part.strip():
                    tokens.append(part.strip())

    normalized: List[str] = []
    seen: Set[str] = set()
    for tok in tokens:
        clean: str = tok.strip().lower()
        if clean in ("*", ".*", "all", "*.*"):
            return []
        if clean.startswith("*."):
            clean = clean[1:]
        elif clean.startswith("*"):
            clean = clean.lstrip("*")
        if not clean:
            continue
        if not clean.startswith("."):
            clean = f".{clean}"
        if clean not in seen:
            seen.add(clean)
            normalized.append(clean)
    return normalized


def _resolve_watch_path(raw_path: str) -> Optional[Path]:
    clean: str = str(raw_path or "").strip()
    if not clean:
        return None
    expanded: Path = Path(clean).expanduser()
    if not expanded.is_absolute():
        expanded = BASE_DIR / expanded
    return Path(os.path.abspath(str(expanded)))


def _scan_watch_dir_snapshot(
    root_dir: Path,
    recursive: bool = False,
) -> Tuple[Dict[str, Tuple[int, int]], List[str]]:
    # Fast os.scandir snapshot returning ({full_file_path: (mtime_ns, size)}, [watched_dirs])
    files_snap: Dict[str, Tuple[int, int]] = {}
    watched_dirs: List[str] = []
    if not root_dir.is_dir():
        return files_snap, watched_dirs

    stack: List[Path] = [root_dir]
    visited_dirs: Set[str] = set()

    while stack:
        current: Path = stack.pop()
        cur_str: str = str(current)
        if cur_str in visited_dirs:
            continue
        visited_dirs.add(cur_str)
        watched_dirs.append(cur_str)
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if (
                                recursive
                                and len(watched_dirs) + len(stack) < _MAX_RECURSIVE_WATCH_DIRS
                                and entry.name not in _IGNORED_WATCH_DIRS
                                and not entry.name.startswith(".")
                            ):
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            files_snap[entry.path] = (int(st.st_mtime_ns), int(st.st_size))
                    except OSError:
                        continue
        except OSError as exc:
            logger.debug(f"[TaskEngine] Watch scandir skipped '{current}': {exc}")

    return files_snap, watched_dirs


def _extract_task_move_destinations(task: Dict[str, Any]) -> List[Path]:
    # Collects concrete destination directories used by move_path actions/flow steps to prevent recursive self-triggers
    dests: List[Path] = []
    proc: Dict[str, Any] = task.get("process", {}) or {}
    for act in list(proc.get("direct_actions", []) or []):
        if not isinstance(act, dict):
            continue
        if str(act.get("tool_name", "")).strip() != "move_path":
            continue
        t_args: Dict[str, Any] = act.get("tool_args", {}) if isinstance(act.get("tool_args"), dict) else {}
        raw_dst: str = str(t_args.get("destination") or t_args.get("dest") or t_args.get("dst") or "").strip()
        if not raw_dst or "{" in raw_dst:
            continue
        resolved: Optional[Path] = _resolve_watch_path(raw_dst)
        if resolved is not None:
            dests.append(resolved)
    flow_steps = proc.get("steps")
    if isinstance(flow_steps, list) and flow_steps:
        dests.extend(extract_flow_move_destinations(flow_steps, _resolve_watch_path))
    return dests


def _file_matches_watch_filter(
    file_path: Path,
    watch_cfg: Dict[str, Any],
    excluded_dest_dirs: Optional[List[Path]] = None,
) -> bool:
    name: str = file_path.name
    if not name:
        return False

    extensions: List[str] = list(watch_cfg.get("extensions") or [])
    pattern: str = str(watch_cfg.get("pattern", "") or "").strip()
    ignore_temp: bool = bool(watch_cfg.get("ignore_temp", True))

    # Ignore hidden dotfiles unless explicitly matched by glob pattern
    if name.startswith(".") and not pattern.startswith("."):
        return False

    low_name: str = name.lower()
    suffix: str = file_path.suffix.lower()
    if ignore_temp and suffix not in extensions:
        if any(low_name.endswith(sfx) for sfx in _TEMP_WATCH_SUFFIXES):
            return False

    if extensions and suffix not in extensions:
        return False

    if pattern and not fnmatch.fnmatch(low_name, pattern.lower()):
        return False

    if excluded_dest_dirs:
        try:
            fp_resolved: Path = file_path.resolve()
            for dest_dir in excluded_dest_dirs:
                try:
                    fp_resolved.relative_to(dest_dir.resolve())
                    return False
                except ValueError:
                    continue
        except OSError:
            pass

    return True


def _render_template_value(value: Any, event_ctx: Dict[str, str]) -> Any:
    # Recursively substitutes {file_path}, {file_name}, {file_stem}, {file_ext}, {watch_dir} in action args
    if isinstance(value, str):
        rendered: str = value
        for key, val in event_ctx.items():
            rendered = rendered.replace("{{" + key + "}}", val).replace("{" + key + "}", val)
        return rendered
    if isinstance(value, list):
        return [_render_template_value(item, event_ctx) for item in value]
    if isinstance(value, dict):
        return {k: _render_template_value(v, event_ctx) for k, v in value.items()}
    return value


def _render_watch_action_args(
    tool_name: str,
    tool_args: Dict[str, Any],
    event_ctx: Dict[str, Any],
) -> Dict[str, Any]:
    # Renders placeholders and applies safe defaults for move_path/delete_path in folder watchdog tasks
    rendered: Dict[str, Any] = render_flow_template(dict(tool_args or {}), event_ctx)
    file_path_str: str = str(event_ctx.get("file_path", "") or "")
    watch_dir_str: str = str(event_ctx.get("watch_dir", "") or "")

    if tool_name == "move_path" and file_path_str:
        raw_src: str = str(rendered.get("source") or rendered.get("src") or "").strip()
        src_resolved: Optional[Path] = _resolve_watch_path(raw_src) if raw_src else None
        watch_resolved: Optional[Path] = _resolve_watch_path(watch_dir_str) if watch_dir_str else None
        if not raw_src or (src_resolved is not None and watch_resolved is not None and src_resolved == watch_resolved):
            rendered["source"] = file_path_str
        if "conflict_policy" not in rendered and "overwrite" not in rendered:
            rendered["conflict_policy"] = "rename"
        if "create_dirs" not in rendered:
            rendered["create_dirs"] = True
        if "into_directory" not in rendered:
            raw_orig_dst: str = str((tool_args or {}).get("destination") or (tool_args or {}).get("dest") or "").strip()
            has_file_placeholder: bool = any(
                ph in raw_orig_dst for ph in ("{file_name}", "{file_stem}", "{{file_name}}", "{{file_stem}}")
            )
            dst_str: str = str(rendered.get("destination") or rendered.get("dest") or "").strip()
            if dst_str and not has_file_placeholder and Path(dst_str).suffix == "":
                rendered["into_directory"] = True
    elif tool_name == "delete_path" and file_path_str:
        raw_p: str = str(rendered.get("path") or "").strip()
        p_resolved: Optional[Path] = _resolve_watch_path(raw_p) if raw_p else None
        watch_resolved = _resolve_watch_path(watch_dir_str) if watch_dir_str else None
        if not raw_p or (p_resolved is not None and watch_resolved is not None and p_resolved == watch_resolved):
            rendered["path"] = file_path_str

    return rendered


def _now_dt() -> datetime:
    return datetime.now().replace(microsecond=0)


def _format_dt(dt: Optional[datetime]) -> str:
    if dt is None:
        return ""
    return dt.replace(microsecond=0).isoformat(timespec="seconds")


def _parse_dt(raw: Any) -> Optional[datetime]:
    text: str = str(raw or "").strip()
    if not text:
        return None
    cleaned: str = text.replace("Z", "")
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(cleaned[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(cleaned).replace(microsecond=0)
    except Exception:
        return None


def _parse_hhmm(raw_time: str) -> Tuple[int, int]:
    match = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(raw_time or "09:00"))
    if not match:
        return 9, 0
    hour: int = max(0, min(23, int(match.group(1))))
    minute: int = max(0, min(59, int(match.group(2))))
    return hour, minute


def _clamp_day_of_month(year: int, month: int, day: int) -> int:
    last_day: int = calendar.monthrange(year, month)[1]
    return max(1, min(last_day, int(day)))


def compute_next_run(
    schedule: Dict[str, Any],
    now: Optional[datetime] = None,
    after_fire: bool = False,
) -> Optional[datetime]:
    # Computes the exact next wake-up datetime for once, interval, or calendar schedules
    ref: datetime = (now or _now_dt()).replace(microsecond=0)
    sched: Dict[str, Any] = schedule or {}
    sched_type: str = str(sched.get("type", "once")).strip().lower()

    if sched_type == "once":
        run_at: Optional[datetime] = _parse_dt(sched.get("run_at"))
        if run_at is None:
            return None
        if after_fire and run_at <= ref:
            return None
        return run_at

    if sched_type == "interval":
        interval_sec: int = max(5, int(sched.get("interval_sec", 300) or 300))
        return ref + timedelta(seconds=interval_sec)

    if sched_type == "calendar":
        cal: Dict[str, Any] = sched.get("calendar") if isinstance(sched.get("calendar"), dict) else {}
        freq: str = str(cal.get("frequency", "daily")).strip().lower()
        hour, minute = _parse_hhmm(str(cal.get("time", "09:00")))
        min_target: datetime = ref + timedelta(seconds=1) if after_fire else ref

        if freq == "daily":
            candidate: datetime = ref.replace(hour=hour, minute=minute, second=0)
            if candidate < min_target:
                candidate = candidate + timedelta(days=1)
            return candidate

        if freq == "weekly":
            # Support 0=Monday..6=Sunday (or 1..7 ISO fallback if 7 given)
            raw_dow: int = int(cal.get("day_of_week", 0) or 0)
            target_dow: int = 6 if raw_dow == 7 else max(0, min(6, raw_dow))
            days_ahead: int = (target_dow - ref.weekday()) % 7
            candidate = (ref + timedelta(days=days_ahead)).replace(hour=hour, minute=minute, second=0)
            if candidate < min_target:
                candidate = candidate + timedelta(days=7)
            return candidate

        if freq == "monthly":
            target_dom: int = max(1, min(31, int(cal.get("day_of_month", 1) or 1)))
            clamped: int = _clamp_day_of_month(ref.year, ref.month, target_dom)
            candidate = ref.replace(day=clamped, hour=hour, minute=minute, second=0)
            if candidate < min_target:
                next_year: int = ref.year + (1 if ref.month == 12 else 0)
                next_month: int = 1 if ref.month == 12 else ref.month + 1
                next_clamped: int = _clamp_day_of_month(next_year, next_month, target_dom)
                candidate = datetime(next_year, next_month, next_clamped, hour, minute, 0)
            return candidate

        if freq == "annually":
            target_month: int = max(1, min(12, int(cal.get("month", 1) or 1)))
            target_dom = max(1, min(31, int(cal.get("day_of_month", 1) or 1)))
            clamped = _clamp_day_of_month(ref.year, target_month, target_dom)
            candidate = datetime(ref.year, target_month, clamped, hour, minute, 0)
            if candidate < min_target:
                next_year = ref.year + 1
                next_clamped = _clamp_day_of_month(next_year, target_month, target_dom)
                candidate = datetime(next_year, target_month, next_clamped, hour, minute, 0)
            return candidate

    return None


def describe_schedule(schedule: Dict[str, Any]) -> str:
    # Produces a human-readable summary string for Settings UI and LLM list_tasks responses
    sched: Dict[str, Any] = schedule or {}
    sched_type: str = str(sched.get("type", "once")).strip().lower()
    if sched_type == "once":
        return f"Once at {sched.get('run_at', 'unset')}"
    if sched_type == "interval":
        sec: int = max(5, int(sched.get("interval_sec", 300) or 300))
        if sec % 3600 == 0:
            hrs: int = sec // 3600
            return f"Every {hrs}h"
        if sec % 60 == 0:
            mins: int = sec // 60
            return f"Every {mins}m"
        return f"Every {sec}s"
    if sched_type == "calendar":
        cal: Dict[str, Any] = sched.get("calendar") if isinstance(sched.get("calendar"), dict) else {}
        freq: str = str(cal.get("frequency", "daily")).strip().lower()
        t_str: str = str(cal.get("time", "09:00"))
        if freq == "daily":
            return f"Daily at {t_str}"
        if freq == "weekly":
            day_names: List[str] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
            dow: int = int(cal.get("day_of_week", 0) or 0)
            day_lbl: str = day_names[6 if dow == 7 else max(0, min(6, dow))]
            return f"Weekly on {day_lbl} at {t_str}"
        if freq == "monthly":
            dom: int = int(cal.get("day_of_month", 1) or 1)
            return f"Monthly on day {dom} at {t_str}"
        if freq == "annually":
            mo: int = int(cal.get("month", 1) or 1)
            dom = int(cal.get("day_of_month", 1) or 1)
            return f"Annually on {mo:02d}-{dom:02d} at {t_str}"
    if sched_type == "watch":
        watch_cfg: Dict[str, Any] = sched.get("watch") if isinstance(sched.get("watch"), dict) else {}
        w_path: str = str(watch_cfg.get("path", "") or "unset").strip()
        exts: List[str] = list(watch_cfg.get("extensions") or [])
        pat: str = str(watch_cfg.get("pattern", "") or "").strip()
        filter_parts: List[str] = []
        if exts:
            filter_parts.append(", ".join(f"*{e}" for e in exts[:4]) + ("..." if len(exts) > 4 else ""))
        if pat:
            filter_parts.append(pat)
        filter_lbl: str = ", ".join(filter_parts) if filter_parts else "all files"
        events_list: List[str] = list(watch_cfg.get("events") or ["created"])
        proc_existing: bool = bool(watch_cfg.get("process_existing", False))
        has_mod: bool = "modified" in events_list
        if not has_mod and not proc_existing:
            mode_tag: str = ", new only"
        elif not has_mod and proc_existing:
            mode_tag = ", existing+new"
        elif has_mod and not proc_existing:
            mode_tag = ", new+modified"
        else:
            mode_tag = ", existing+new+modified"
        rec_tag: str = ", recursive" if watch_cfg.get("recursive") else ""
        return f"Watch {w_path} ({filter_lbl}{mode_tag}{rec_tag})"
    return "Custom schedule"


def describe_process(process: Optional[Dict[str, Any]]) -> str:
    # Produces a human/LLM-readable summary of direct, flow, or SLM task actions
    proc: Dict[str, Any] = process if isinstance(process, dict) else {}
    mode: str = str(proc.get("mode", "direct")).strip().lower()
    if mode == "flow" or proc.get("steps"):
        return f"flow: {describe_flow_steps(list(proc.get('steps') or []))}"
    if mode == "slm":
        return f"slm: {str(proc.get('slm_prompt', ''))[:60]}"
    acts: List[str] = [
        str(a.get("tool_name", ""))
        for a in list(proc.get("direct_actions") or [])
        if isinstance(a, dict) and str(a.get("tool_name", "")).strip()
    ]
    return f"direct: {', '.join(acts)}" if acts else "direct: none"


def describe_condition(condition: Optional[Dict[str, Any]]) -> str:
    # Formats guard condition cleanly for table display and tool output
    if not isinstance(condition, dict) or not str(condition.get("tool_name", "")).strip():
        return "None"
    tool_name: str = str(condition.get("tool_name", "")).strip()
    extract_path: str = str(condition.get("extract_path", "") or "").strip()
    op: str = str(condition.get("operator", "==")).strip()
    target: str = str(condition.get("target_value", ""))
    lhs: str = f"{tool_name}.{extract_path}" if extract_path else tool_name
    return f"{lhs} {op} {target}"


def extract_value_by_path(raw_value: Any, extract_path: Optional[str]) -> Any:
    # Parses JSON strings if needed and safely traverses dot/index paths like 'cpu.percent' or 'items.0.temp'
    current: Any = raw_value
    if isinstance(current, str):
        stripped: str = current.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                current = json.loads(stripped)
            except Exception:
                current = raw_value

    path_str: str = str(extract_path or "").strip()
    if not path_str:
        return current

    parts: List[str] = [p for p in re.split(r"\.|\[|\]", path_str) if p != ""]
    for part in parts:
        if isinstance(current, dict):
            if part in current:
                current = current[part]
            else:
                return None
        elif isinstance(current, (list, tuple)):
            try:
                idx: int = int(part)
                current = current[idx]
            except Exception:
                return None
        else:
            return None
    return current


def evaluate_operator(actual: Any, operator: str, target_value: Any) -> bool:
    # Evaluates comparison operators safely without crashing on bad casts or invalid regex
    op: str = str(operator or "==").strip().lower()
    if op in (">", "<", ">=", "<="):
        try:
            a_num: float = float(actual)
            t_num: float = float(target_value)
        except (TypeError, ValueError):
            logger.warning(
                f"[TaskEngine] Numeric comparison '{op}' failed casting actual='{actual}' or target='{target_value}'."
            )
            return False
        if op == ">":
            return a_num > t_num
        if op == "<":
            return a_num < t_num
        if op == ">=":
            return a_num >= t_num
        return a_num <= t_num

    if op in ("==", "!="):
        # Try numeric equality first if both sides are valid numbers
        try:
            if not isinstance(actual, bool) and not isinstance(target_value, bool):
                eq_num: bool = float(actual) == float(target_value)
                return eq_num if op == "==" else (not eq_num)
        except (TypeError, ValueError):
            pass_eq: bool = False
        a_norm: str = str(actual).strip().lower()
        t_norm: str = str(target_value).strip().lower()
        is_eq: bool = a_norm == t_norm
        return is_eq if op == "==" else (not is_eq)

    if op == "contains":
        return str(target_value).lower() in str(actual).lower()

    if op == "regex":
        try:
            return re.search(str(target_value), str(actual)) is not None
        except re.error as exc:
            logger.warning(f"[TaskEngine] Invalid regex pattern '{target_value}': {exc}")
            return False

    logger.warning(f"[TaskEngine] Unsupported guard operator '{op}'.")
    return False


def _atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path = target_path.with_suffix(target_path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=4, ensure_ascii=False)
    tmp_path.replace(target_path)


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    low: str = str(value).strip().lower()
    if low in ("true", "1", "yes", "on", "y"):
        return True
    if low in ("false", "0", "no", "off", "n", ""):
        return False
    return default


def _merge_task_updates(existing: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    # Deep-merges partial task updates into an existing task so omitted nested fields are preserved
    merged: Dict[str, Any] = copy.deepcopy(existing)
    patch: Dict[str, Any] = dict(updates or {})

    if "name" in patch and str(patch.get("name") or "").strip():
        merged["name"] = str(patch["name"]).strip()
    if "enabled" in patch:
        merged["enabled"] = _coerce_bool(patch["enabled"], default=bool(merged.get("enabled", True)))
    if "auto_disable_on_fire" in patch:
        merged["auto_disable_on_fire"] = _coerce_bool(
            patch["auto_disable_on_fire"],
            default=bool(merged.get("auto_disable_on_fire", False)),
        )

    def _merge_watch_dict(base_w: Dict[str, Any], patch_w: Dict[str, Any]) -> Dict[str, Any]:
        updated: Dict[str, Any] = dict(base_w or {})
        updated.update(patch_w)
        mode_raw: str = str(patch_w.get("watch_mode") or patch_w.get("mode") or "").strip().lower()
        new_only_keys: Tuple[str, ...] = ("new_only", "only_new", "only_new_files", "new_files_only")
        explicit_no_key: Optional[str] = next((k for k in new_only_keys if k in patch_w), None)

        if mode_raw in ("new_only", "only_new", "new", "created_only"):
            updated["new_only"] = True
            updated["events"] = ["created"]
            updated["process_existing"] = False
        elif mode_raw in ("existing_and_new", "existing+new"):
            updated["new_only"] = False
            updated["events"] = ["created"]
            updated["process_existing"] = True
        elif mode_raw in ("created_and_modified", "new_and_modified", "new+modified"):
            updated["new_only"] = False
            updated["events"] = ["created", "modified"]
            updated["process_existing"] = False
        elif mode_raw in ("all", "existing_new_modified"):
            updated["new_only"] = False
            updated["events"] = ["created", "modified"]
            updated["process_existing"] = True
        elif explicit_no_key is not None:
            no_val: bool = _coerce_bool(patch_w.get(explicit_no_key), default=True)
            updated["new_only"] = no_val
            if no_val:
                updated["events"] = ["created"]
                updated["process_existing"] = False
        else:
            if "process_existing" in patch_w and _coerce_bool(patch_w.get("process_existing"), default=False):
                updated["new_only"] = False
            if "events" in patch_w:
                ev_raw = patch_w.get("events")
                ev_items = [ev_raw] if isinstance(ev_raw, str) else (list(ev_raw) if isinstance(ev_raw, list) else [])
                if any(_WATCH_EVENT_ALIASES.get(str(e).strip().lower()) == "modified" for e in ev_items):
                    updated["new_only"] = False
        return updated

    # Deep-merge schedule (plus shorthand top-level 'watch' updates)
    raw_sched_patch = patch.get("schedule") if isinstance(patch.get("schedule"), dict) else None
    raw_watch_shorthand = patch.get("watch") if isinstance(patch.get("watch"), dict) else None
    if raw_sched_patch is not None or raw_watch_shorthand is not None:
        base_sched: Dict[str, Any] = copy.deepcopy(merged.get("schedule") or {})
        if raw_sched_patch is not None:
            for sk, sv in raw_sched_patch.items():
                if sk == "calendar" and isinstance(sv, dict):
                    base_cal: Dict[str, Any] = dict(base_sched.get("calendar") or {})
                    base_cal.update(sv)
                    base_sched["calendar"] = base_cal
                elif sk == "watch" and isinstance(sv, dict):
                    base_sched["watch"] = _merge_watch_dict(base_sched.get("watch") or {}, sv)
                else:
                    base_sched[sk] = sv
        if raw_watch_shorthand is not None:
            base_sched["watch"] = _merge_watch_dict(base_sched.get("watch") or {}, raw_watch_shorthand)
            if "type" not in (raw_sched_patch or {}):
                base_sched["type"] = "watch"
        merged["schedule"] = base_sched

    # Deep-merge or explicitly clear guard condition
    if _coerce_bool(patch.get("clear_condition"), default=False):
        merged["condition"] = None
    elif "condition" in patch:
        cond_patch = patch.get("condition")
        if cond_patch is None or (isinstance(cond_patch, dict) and not cond_patch):
            merged["condition"] = None
        elif isinstance(cond_patch, dict):
            base_cond: Dict[str, Any] = copy.deepcopy(merged.get("condition") or {})
            if "tool_args" in cond_patch and isinstance(cond_patch["tool_args"], dict):
                merged_cargs: Dict[str, Any] = dict(base_cond.get("tool_args") or {})
                merged_cargs.update(cond_patch["tool_args"])
                base_cond.update(cond_patch)
                base_cond["tool_args"] = merged_cargs
            else:
                base_cond.update(cond_patch)
            merged["condition"] = base_cond

    # Deep-merge fire_policy
    if isinstance(patch.get("fire_policy"), dict):
        base_fp: Dict[str, Any] = dict(merged.get("fire_policy") or {})
        base_fp.update(patch["fire_policy"])
        merged["fire_policy"] = base_fp

    # Deep-merge process (switching cleanly between direct, flow, and slm modes)
    if isinstance(patch.get("process"), dict):
        proc_patch: Dict[str, Any] = dict(patch["process"])
        base_proc: Dict[str, Any] = copy.deepcopy(merged.get("process") or {})
        new_mode: str = str(proc_patch.get("mode", "")).strip().lower()
        if new_mode == "direct" and "steps" not in proc_patch:
            base_proc["steps"] = []
        elif new_mode in ("flow", "workflow", "logic", "steps", "interactive") and "direct_actions" not in proc_patch:
            base_proc["direct_actions"] = []
        base_proc.update(proc_patch)
        merged["process"] = base_proc

    return merged


def _normalize_task_payload(raw: Dict[str, Any], existing_id: Optional[str] = None) -> Dict[str, Any]:
    # Sanitizes and normalizes a task dictionary to the strict Ethorax task schema
    task_id: str = str(existing_id or raw.get("id") or f"task_{uuid.uuid4().hex[:8]}").strip()
    name: str = str(raw.get("name", "Untitled Task")).strip() or "Untitled Task"
    enabled: bool = _coerce_bool(raw.get("enabled", True), default=True)
    auto_disable: bool = _coerce_bool(raw.get("auto_disable_on_fire", False), default=False)

    raw_sched: Dict[str, Any] = raw.get("schedule") if isinstance(raw.get("schedule"), dict) else {}
    sched_type: str = str(raw_sched.get("type", "once")).strip().lower()
    if sched_type in _WATCH_SCHEDULE_ALIASES:
        sched_type = "watch"
    elif sched_type not in ("once", "interval", "calendar", "watch"):
        sched_type = "once"

    raw_cal: Dict[str, Any] = (
        raw_sched.get("calendar") if isinstance(raw_sched.get("calendar"), dict) else {}
    )
    cal_freq: str = str(raw_cal.get("frequency", "daily")).strip().lower()
    if cal_freq not in ("daily", "weekly", "monthly", "annually"):
        cal_freq = "daily"

    raw_watch: Dict[str, Any] = (
        raw_sched.get("watch")
        if isinstance(raw_sched.get("watch"), dict)
        else (raw.get("watch") if isinstance(raw.get("watch"), dict) else {})
    )
    watch_path_raw: str = str(
        raw_watch.get("path")
        or raw_watch.get("folder")
        or raw_watch.get("directory")
        or raw_sched.get("path")
        or raw_sched.get("watch_path")
        or raw_sched.get("folder")
        or ""
    ).strip()
    raw_watch_exts: Any = (
        raw_watch.get("extensions")
        if "extensions" in raw_watch
        else (
            raw_watch.get("extension")
            if "extension" in raw_watch
            else (
                raw_watch.get("ext")
                if "ext" in raw_watch
                else raw_sched.get("extensions", raw_sched.get("extension", []))
            )
        )
    )
    watch_exts: List[str] = _normalize_watch_extensions(raw_watch_exts)
    raw_events: Any = raw_watch.get("events", raw_sched.get("events", ["created"]))
    if isinstance(raw_events, str):
        raw_events = [p.strip() for p in re.split(r"[,;\s]+", raw_events) if p.strip()]
    watch_events: List[str] = []
    if isinstance(raw_events, list):
        for ev in raw_events:
            ev_mapped: Optional[str] = _WATCH_EVENT_ALIASES.get(str(ev or "").strip().lower())
            if ev_mapped and ev_mapped not in watch_events:
                watch_events.append(ev_mapped)
    if not watch_events:
        watch_events = ["created"]

    watch_process_existing: bool = _coerce_bool(
        raw_watch.get("process_existing", raw_sched.get("process_existing", False)),
        default=False,
    )

    watch_mode_str: str = str(
        raw_watch.get("watch_mode")
        or raw_watch.get("mode")
        or raw_sched.get("watch_mode")
        or ""
    ).strip().lower()

    new_only_keys: Tuple[str, ...] = ("new_only", "only_new", "only_new_files", "new_files_only")
    explicit_new_only_val: Optional[bool] = None
    for nk in new_only_keys:
        if nk in raw_watch:
            explicit_new_only_val = _coerce_bool(raw_watch.get(nk), default=True)
            break
        if nk in raw_sched:
            explicit_new_only_val = _coerce_bool(raw_sched.get(nk), default=True)
            break

    if watch_mode_str in ("new_only", "only_new", "new", "created_only"):
        watch_events = ["created"]
        watch_process_existing = False
        watch_new_only: bool = True
    elif watch_mode_str in ("existing_and_new", "existing+new"):
        watch_events = ["created"]
        watch_process_existing = True
        watch_new_only = False
    elif watch_mode_str in ("created_and_modified", "new_and_modified", "new+modified"):
        watch_events = ["created", "modified"]
        watch_process_existing = False
        watch_new_only = False
    elif watch_mode_str in ("all", "existing_new_modified"):
        watch_events = ["created", "modified"]
        watch_process_existing = True
        watch_new_only = False
    elif explicit_new_only_val is True:
        watch_events = ["created"]
        watch_process_existing = False
        watch_new_only = True
    else:
        watch_new_only = (watch_events == ["created"]) and (not watch_process_existing)

    try:
        debounce_ms_val: int = max(100, min(30000, int(raw_watch.get("debounce_ms", raw_sched.get("debounce_ms", 600)) or 600)))
    except Exception:
        debounce_ms_val = 600

    schedule: Dict[str, Any] = {
        "type": sched_type,
        "run_at": str(raw_sched.get("run_at", "") or ""),
        "interval_sec": max(5, int(raw_sched.get("interval_sec", 300) or 300)),
        "calendar": {
            "frequency": cal_freq,
            "time": str(raw_cal.get("time", "09:00") or "09:00"),
            "day_of_week": int(raw_cal.get("day_of_week", 0) or 0),
            "day_of_month": max(1, min(31, int(raw_cal.get("day_of_month", 1) or 1))),
            "month": max(1, min(12, int(raw_cal.get("month", 1) or 1))),
        },
        "watch": {
            "path": watch_path_raw,
            "extensions": watch_exts,
            "pattern": str(raw_watch.get("pattern", raw_sched.get("pattern", "")) or "").strip(),
            "events": watch_events,
            "new_only": watch_new_only,
            "recursive": _coerce_bool(raw_watch.get("recursive", raw_sched.get("recursive", False)), default=False),
            "process_existing": watch_process_existing,
            "debounce_ms": debounce_ms_val,
            "ignore_temp": _coerce_bool(raw_watch.get("ignore_temp", raw_sched.get("ignore_temp", True)), default=True),
        },
    }

    condition: Optional[Dict[str, Any]] = None
    raw_cond = raw.get("condition")
    if isinstance(raw_cond, dict) and str(raw_cond.get("tool_name", "")).strip():
        cond_op: str = str(raw_cond.get("operator", "==")).strip().lower()
        if cond_op not in VALID_OPERATORS:
            cond_op = "=="
        condition = {
            "tool_name": str(raw_cond.get("tool_name", "")).strip(),
            "tool_args": dict(raw_cond.get("tool_args", {}))
            if isinstance(raw_cond.get("tool_args"), dict)
            else {},
            "extract_path": str(raw_cond.get("extract_path", "") or "").strip(),
            "operator": cond_op,
            "target_value": str(raw_cond.get("target_value", "")),
        }

    raw_fp: Dict[str, Any] = (
        raw.get("fire_policy") if isinstance(raw.get("fire_policy"), dict) else {}
    )
    fp_mode: str = str(raw_fp.get("mode", "always")).strip().lower()
    if fp_mode not in ("always", "on_change", "cooldown"):
        fp_mode = "always"
    fire_policy: Dict[str, Any] = {
        "mode": fp_mode,
        "cooldown_sec": max(1, int(raw_fp.get("cooldown_sec", 1800) or 1800)),
    }

    raw_proc: Dict[str, Any] = raw.get("process") if isinstance(raw.get("process"), dict) else {}
    proc_mode: str = str(raw_proc.get("mode", "direct")).strip().lower()
    if proc_mode in ("workflow", "logic", "steps", "interactive"):
        proc_mode = "flow"
    elif proc_mode not in ("direct", "flow", "slm"):
        proc_mode = "direct"

    raw_steps_src: Any = raw_proc.get("steps")
    raw_direct_src: Any = raw_proc.get("direct_actions")

    steps: List[Dict[str, Any]] = normalize_flow_steps(raw_steps_src) if isinstance(raw_steps_src, list) else []
    if not steps and isinstance(raw_direct_src, list) and (proc_mode == "flow" or contains_flow_constructs(raw_direct_src)):
        steps = normalize_flow_steps(raw_direct_src)

    if steps and proc_mode == "direct":
        proc_mode = "flow"

    direct_actions: List[Dict[str, Any]] = []
    if proc_mode != "flow" and isinstance(raw_direct_src, list):
        for act in raw_direct_src:
            if isinstance(act, dict) and str(act.get("tool_name", "")).strip():
                direct_actions.append(
                    {
                        "tool_name": str(act.get("tool_name", "")).strip(),
                        "tool_args": dict(act.get("tool_args", {}))
                        if isinstance(act.get("tool_args"), dict)
                        else {},
                    }
                )

    allowed_tools: List[str] = []
    if isinstance(raw_proc.get("allowed_tools"), list):
        for t in raw_proc.get("allowed_tools", []):
            ts: str = str(t or "").strip()
            if ts and ts not in allowed_tools:
                allowed_tools.append(ts)

    process: Dict[str, Any] = {
        "mode": proc_mode,
        "direct_actions": direct_actions,
        "steps": steps,
        "slm_prompt": str(raw_proc.get("slm_prompt", "") or "").strip(),
        "allowed_tools": allowed_tools,
    }

    return {
        "id": task_id,
        "name": name,
        "enabled": enabled,
        "auto_disable_on_fire": auto_disable,
        "schedule": schedule,
        "condition": condition,
        "fire_policy": fire_policy,
        "process": process,
        "last_run": str(raw.get("last_run", "") or ""),
        "next_run": str(raw.get("next_run", "") or ""),
    }


class _TaskMainThreadDispatcher(QObject):
    dispatch_requested: Signal = Signal(object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.dispatch_requested.connect(self._on_dispatch, Qt.ConnectionType.QueuedConnection)

    def _on_dispatch(self, fn: Any) -> None:
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                logger.error(f"[TaskEngine] Main-thread dispatch error: {exc}", exc_info=True)


_TASK_MAIN_DISPATCHER: Optional[_TaskMainThreadDispatcher] = None
_TASK_DISPATCHER_LOCK: threading.Lock = threading.Lock()


def _run_on_main_thread(fn: Any) -> None:
    # Safely executes a callable on the Qt main GUI thread from any QThreadPool / background thread
    global _TASK_MAIN_DISPATCHER
    app = QCoreApplication.instance()
    if app is None or QThread.currentThread() == app.thread():
        fn()
        return
    with _TASK_DISPATCHER_LOCK:
        if _TASK_MAIN_DISPATCHER is None:
            _TASK_MAIN_DISPATCHER = _TaskMainThreadDispatcher()
        if _TASK_MAIN_DISPATCHER.thread() != app.thread():
            _TASK_MAIN_DISPATCHER.moveToThread(app.thread())
        dispatcher = _TASK_MAIN_DISPATCHER
    dispatcher.dispatch_requested.emit(fn)


def _execute_tool_safely(tool_name: str, tool_args: Dict[str, Any]) -> Any:
    # Executes internal task hooks or registered Ethorax core/extension tools safely
    clean_name: str = str(tool_name or "").strip()
    if clean_name == "optimize_memories":
        from core.memory import memory_engine

        return memory_engine.optimize_memories()

    from core.toolextractor import is_ui_bound_tool, tool_extractor

    app = QCoreApplication.instance()
    if (
        is_ui_bound_tool(clean_name)
        and app is not None
        and QThread.currentThread() != app.thread()
    ):
        # Marshal UI-bound core & extension tools onto the Qt main thread via QueuedConnection
        done_evt = threading.Event()
        box: Dict[str, Any] = {"result": None, "error": None}

        def _invoke_ui() -> None:
            try:
                box["result"] = tool_extractor.execute_tool(clean_name, tool_args)
            except Exception as exc:
                box["error"] = str(exc)
            finally:
                done_evt.set()

        _run_on_main_thread(_invoke_ui)
        if not done_evt.wait(timeout=30.0):
            return {"status": "error", "message": f"UI tool '{clean_name}' timed out."}
        if box["error"] is not None:
            return {"status": "error", "message": str(box["error"])}
        res_ui: Any = box["result"]
        if isinstance(res_ui, tuple) and len(res_ui) == 2 and isinstance(res_ui[0], dict) and isinstance(res_ui[1], bool):
            return res_ui[0]
        return res_ui

    res_direct: Any = tool_extractor.execute_tool(clean_name, tool_args)
    if isinstance(res_direct, tuple) and len(res_direct) == 2 and isinstance(res_direct[0], dict) and isinstance(res_direct[1], bool):
        return res_direct[0]
    return res_direct


def _run_slm_agentic_process(
    slm_prompt: str,
    allowed_tools: List[str],
    max_rounds: int = 4,
) -> Dict[str, Any]:
    # Runs a restricted mini-ReAct SLM agent loop using only allowed_tools via core/toolextractor.py
    slm_model: str = get_configured_slm_model()
    if not slm_model:
        return {"status": "error", "message": "No SLM model configured for agentic task execution."}

    from core.toolextractor import tool_extractor

    all_tools: List[Dict[str, Any]] = tool_extractor.get_all_tool_schemas()
    allowed_set = set(allowed_tools)
    filtered_tools: List[Dict[str, Any]] = [
        t
        for t in all_tools
        if str(t.get("function", {}).get("name", "")) in allowed_set
    ]

    today_str: str = datetime.now().strftime("%A, %d/%m/%Y")
    messages: List[Dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                f"You are Ethorax's Autonomous Task Agent. Current date: {today_str}. "
                "Execute the assigned automation objective concisely using only the provided tools."
            ),
        },
        {
            "role": "user",
            "content": f"[{datetime.now().strftime('%d/%m/%Y %H:%M')}] {slm_prompt}",
        },
    ]

    base_url: str = get_ollama_base_url()
    executed_steps: List[Dict[str, Any]] = []
    final_text: str = ""

    for _round_idx in range(max_rounds):
        payload: Dict[str, Any] = {
            "model": slm_model,
            "messages": messages,
            "stream": False,
            "keep_alive": "10m",
            "options": {"temperature": 0.2, "num_ctx": 4096},
        }
        if filtered_tools:
            payload["tools"] = filtered_tools

        req = urllib.request.Request(
            f"{base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))

        msg: Dict[str, Any] = raw.get("message", {}) or {}
        content: str = re.sub(
            r"<think>.*?</think>",
            "",
            str(msg.get("content", "")),
            flags=re.DOTALL,
        ).strip()
        tool_calls: List[Dict[str, Any]] = list(msg.get("tool_calls") or [])

        if not tool_calls:
            final_text = content
            break

        messages.append(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
        )

        for tc in tool_calls:
            fn: Dict[str, Any] = tc.get("function", {}) or {}
            t_name: str = str(fn.get("name", "")).strip()
            t_args: Any = fn.get("arguments", {})
            if isinstance(t_args, str):
                try:
                    t_args = json.loads(t_args)
                except Exception:
                    t_args = {}
            if not isinstance(t_args, dict):
                t_args = {}

            if t_name not in allowed_set:
                t_res: Any = {
                    "status": "error",
                    "message": f"Tool '{t_name}' is not in this task's allowed_tools list.",
                }
            else:
                t_res = _execute_tool_safely(t_name, t_args)

            executed_steps.append(
                {
                    "tool_name": t_name,
                    "tool_args": t_args,
                    "result": t_res,
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "name": t_name,
                    "content": json.dumps(t_res, ensure_ascii=False, default=str)[:3000],
                }
            )

    return {
        "status": "success",
        "mode": "slm",
        "model": slm_model,
        "steps": executed_steps,
        "response": final_text,
    }


class _TaskExecutionRunnable(QRunnable):
    # Executes guard condition evaluation and/or process actions inside QThreadPool
    def __init__(
        self,
        engine: "TaskEngine",
        task_id: str,
        bypass_condition: bool = False,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._task_id = task_id
        self._bypass_condition = bypass_condition

    def run(self) -> None:
        self._engine._run_task_worker(self._task_id, bypass_condition=self._bypass_condition)


class _WatchTaskRunnable(QRunnable):
    # Evaluates debounced OS folder watch events and runs matching actions off the GUI thread
    def __init__(
        self,
        engine: "TaskEngine",
        task_id: str,
        force_existing: bool = False,
        bypass_condition: bool = False,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._task_id = task_id
        self._force_existing = force_existing
        self._bypass_condition = bypass_condition

    def run(self) -> None:
        self._engine._run_watch_task_worker(
            self._task_id,
            force_existing=self._force_existing,
            bypass_condition=self._bypass_condition,
        )


class TaskEngine(QObject):
    # Emitted when a task successfully fires its process payload (task_id, outcome_dict)
    task_fired: Signal = Signal(str, dict)

    # Emitted whenever tasks are created, modified, toggled, deleted, or fired
    tasks_changed: Signal = Signal()

    # Emitted when a task evaluation or execution encounters an error (task_id, error_msg)
    task_error: Signal = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self._lock: threading.RLock = threading.RLock()
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._runtime_state: Dict[str, Dict[str, Any]] = {}
        self._timer: QTimer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timer_wake)
        self._fs_watcher: Optional[QFileSystemWatcher] = None
        self._watch_dir_to_tasks: Dict[str, Set[str]] = {}
        self._task_watch_dirs: Dict[str, Set[str]] = {}
        self._task_watch_snapshots: Dict[str, Dict[str, Tuple[int, int]]] = {}
        self._watch_debounce_timers: Dict[str, QTimer] = {}
        self._watch_pending_recheck: Set[str] = set()
        self._watch_retry_counts: Dict[Tuple[str, str], int] = {}
        self._task_watch_removed_grace: Dict[str, Dict[str, float]] = {}
        self._running: bool = False

    def start(self) -> None:
        # Loads tasks, guarantees the built-in memory optimizer task, handles missed runs, and arms timer + OS watcher
        TASKS_DIR.mkdir(parents=True, exist_ok=True)
        self._load_all_tasks_from_disk()
        self._ensure_default_memory_optimization_task()
        self._running = True

        if self._fs_watcher is None:
            self._fs_watcher = QFileSystemWatcher(self)
            self._fs_watcher.directoryChanged.connect(self._on_watch_directory_changed)

        now: datetime = _now_dt()
        catchup_ids: List[str] = []

        with self._lock:
            for task_id, task in self._tasks.items():
                if not task.get("enabled", True):
                    continue
                sched: Dict[str, Any] = task.get("schedule", {})
                sched_type: str = str(sched.get("type", "once")).lower()
                if sched_type == "watch":
                    task["next_run"] = ""
                    continue
                stored_next: Optional[datetime] = _parse_dt(task.get("next_run"))

                if stored_next is not None and stored_next <= now:
                    missed_sec: float = (now - stored_next).total_seconds()
                    if sched_type in ("once", "calendar") and missed_sec <= MISSED_GRACE_WINDOW_SEC:
                        catchup_ids.append(task_id)
                        logger.info(
                            f"[TaskEngine] Missed-schedule catch-up queued for '{task['name']}' "
                            f"(was due at {task.get('next_run')})."
                        )
                        next_dt: Optional[datetime] = compute_next_run(sched, now=now, after_fire=True)
                        task["next_run"] = _format_dt(next_dt)
                    else:
                        next_dt = compute_next_run(sched, now=now, after_fire=True)
                        task["next_run"] = _format_dt(next_dt)
                        if sched_type == "once" and next_dt is None and task.get("auto_disable_on_fire"):
                            task["enabled"] = False
                            _atomic_write_json(self._task_path(task_id), task)
                elif stored_next is None:
                    next_dt = compute_next_run(sched, now=now, after_fire=False)
                    task["next_run"] = _format_dt(next_dt)

        for tid in catchup_ids:
            self._dispatch_task_worker(tid, bypass_condition=False)

        self._arm_next_timer_threadsafe()
        self._sync_watchers_threadsafe()
        logger.info(
            f"[TaskEngine] Started with {len(self._tasks)} task(s) loaded (single-timer + OS event watcher, 0% idle CPU)."
        )

    def stop(self) -> None:
        # Cleanly halts the single-shot scheduler timer and OS folder watcher on app shutdown
        self._running = False
        try:
            self._timer.stop()
        except Exception as exc:
            logger.debug(f"[TaskEngine] Timer stop notice: {exc}")
        for tmr in list(self._watch_debounce_timers.values()):
            try:
                tmr.stop()
                tmr.deleteLater()
            except Exception:
                pass
        self._watch_debounce_timers.clear()
        if self._fs_watcher is not None:
            try:
                existing_dirs: List[str] = self._fs_watcher.directories()
                if existing_dirs:
                    self._fs_watcher.removePaths(existing_dirs)
                self._fs_watcher.deleteLater()
            except Exception as exc:
                logger.debug(f"[TaskEngine] Watcher stop notice: {exc}")
            self._fs_watcher = None
        with self._lock:
            self._watch_dir_to_tasks.clear()
            self._task_watch_dirs.clear()
            self._task_watch_snapshots.clear()
            self._watch_pending_recheck.clear()
            self._watch_retry_counts.clear()
            self._task_watch_removed_grace.clear()
        logger.info("[TaskEngine] Stopped cleanly.")

    def _task_path(self, task_id: str) -> Path:
        safe_id: str = re.sub(r"[^a-zA-Z0-9_-]", "", str(task_id or "").strip())
        return TASKS_DIR / f"{safe_id}.json"

    def _get_runtime_state_unlocked(self, task_id: str) -> Dict[str, Any]:
        state = self._runtime_state.get(task_id)
        if state is None:
            state = {
                "last_condition": False,
                "last_fired_ts": 0.0,
                "is_running": False,
            }
            self._runtime_state[task_id] = state
        return state

    def _load_all_tasks_from_disk(self) -> None:
        TASKS_DIR.mkdir(parents=True, exist_ok=True)
        loaded: Dict[str, Dict[str, Any]] = {}
        for file_path in sorted(TASKS_DIR.glob("*.json")):
            try:
                with open(file_path, "r", encoding="utf-8") as fh:
                    raw: Dict[str, Any] = json.load(fh)
                task: Dict[str, Any] = _normalize_task_payload(raw, existing_id=raw.get("id") or file_path.stem)
                loaded[task["id"]] = task
            except Exception as exc:
                logger.warning(f"[TaskEngine] Failed loading task file {file_path.name}: {exc}")

        with self._lock:
            self._tasks = loaded

    def _ensure_default_memory_optimization_task(self) -> None:
        # Registers the default daily 00:00 Memory Optimization task if absent on first startup
        with self._lock:
            if DEFAULT_MEMORY_OPT_TASK_ID in self._tasks:
                return
            for existing in self._tasks.values():
                proc = existing.get("process", {})
                for act in proc.get("direct_actions", []):
                    if act.get("tool_name") == "optimize_memories":
                        return

        now: datetime = _now_dt()
        default_sched: Dict[str, Any] = {
            "type": "calendar",
            "run_at": "",
            "interval_sec": 86400,
            "calendar": {
                "frequency": "daily",
                "time": "00:00",
                "day_of_week": 0,
                "day_of_month": 1,
                "month": 1,
            },
        }
        next_dt: Optional[datetime] = compute_next_run(default_sched, now=now, after_fire=False)
        default_task: Dict[str, Any] = _normalize_task_payload(
            {
                "id": DEFAULT_MEMORY_OPT_TASK_ID,
                "name": "Daily Memory Optimization",
                "enabled": True,
                "auto_disable_on_fire": False,
                "schedule": default_sched,
                "condition": None,
                "fire_policy": {"mode": "always", "cooldown_sec": 3600},
                "process": {
                    "mode": "direct",
                    "direct_actions": [
                        {
                            "tool_name": "optimize_memories",
                            "tool_args": {},
                        }
                    ],
                    "slm_prompt": "",
                    "allowed_tools": [],
                },
                "last_run": "",
                "next_run": _format_dt(next_dt),
            },
            existing_id=DEFAULT_MEMORY_OPT_TASK_ID,
        )
        with self._lock:
            _atomic_write_json(self._task_path(DEFAULT_MEMORY_OPT_TASK_ID), default_task)
            self._tasks[DEFAULT_MEMORY_OPT_TASK_ID] = default_task
        logger.info("[TaskEngine] Created default Daily Memory Optimization task (daily 00:00).")

    def _arm_next_timer_threadsafe(self) -> None:
        # Guarantees QTimer arming happens safely on the Qt main thread
        _run_on_main_thread(self._arm_next_timer)

    def _arm_next_timer(self) -> None:
        # Computes the single earliest next_run across all enabled tasks and sleeps cleanly
        if not self._running:
            return
        self._timer.stop()

        now: datetime = _now_dt()
        earliest_dt: Optional[datetime] = None
        earliest_name: str = ""

        with self._lock:
            for task in self._tasks.values():
                if not task.get("enabled", True):
                    continue
                if str(task.get("schedule", {}).get("type", "")).lower() == "watch":
                    continue
                next_dt: Optional[datetime] = _parse_dt(task.get("next_run"))
                if next_dt is None:
                    next_dt = compute_next_run(task.get("schedule", {}), now=now, after_fire=False)
                    if next_dt is not None:
                        task["next_run"] = _format_dt(next_dt)
                if next_dt is None:
                    continue
                if earliest_dt is None or next_dt < earliest_dt:
                    earliest_dt = next_dt
                    earliest_name = str(task.get("name", task.get("id", "")))

        if earliest_dt is None:
            logger.debug("[TaskEngine] No enabled tasks scheduled; sleeping indefinitely (0% CPU).")
            return

        delta_ms: int = int(max(0.0, (earliest_dt - now).total_seconds() * 1000.0))
        sleep_ms: int = min(MAX_QTIMER_MS, max(250, delta_ms))
        self._timer.start(sleep_ms)
        logger.debug(
            f"[TaskEngine] Armed single QTimer for '{earliest_name}' at {_format_dt(earliest_dt)} "
            f"(sleep {sleep_ms} ms)."
        )

    def _on_timer_wake(self) -> None:
        # Processes all tasks whose next_run <= now, advances their schedules, and re-arms the single timer
        if not self._running:
            return

        now: datetime = _now_dt()
        due_ids: List[str] = []

        with self._lock:
            for task_id, task in self._tasks.items():
                if not task.get("enabled", True):
                    continue
                next_dt: Optional[datetime] = _parse_dt(task.get("next_run"))
                if next_dt is not None and next_dt <= now + timedelta(seconds=1):
                    due_ids.append(task_id)
                    next_after: Optional[datetime] = compute_next_run(
                        task.get("schedule", {}),
                        now=now,
                        after_fire=True,
                    )
                    task["next_run"] = _format_dt(next_after)

        if due_ids:
            logger.debug(f"[TaskEngine] Timer wake-up: {len(due_ids)} due task(s) dispatched.")
            for tid in due_ids:
                self._dispatch_task_worker(tid, bypass_condition=False)

        self._arm_next_timer()

    def _sync_watchers_threadsafe(self) -> None:
        # Marshals QFileSystemWatcher updates safely onto the Qt main thread
        if not self._running:
            return
        _run_on_main_thread(self._sync_watchers)

    def _sync_watchers(self) -> None:
        # Synchronizes OS-level QFileSystemWatcher paths for all enabled 'watch' tasks (0% idle CPU)
        if not self._running:
            return
        if self._fs_watcher is None:
            self._fs_watcher = QFileSystemWatcher(self)
            self._fs_watcher.directoryChanged.connect(self._on_watch_directory_changed)

        desired_dir_to_tasks: Dict[str, Set[str]] = {}
        desired_task_dirs: Dict[str, Set[str]] = {}
        process_existing_ids: List[str] = []

        with self._lock:
            enabled_watch_tasks: List[Tuple[str, Dict[str, Any]]] = [
                (tid, copy.deepcopy(t))
                for tid, t in self._tasks.items()
                if t.get("enabled", True) and str(t.get("schedule", {}).get("type", "")).lower() == "watch"
            ]

        active_watch_ids: Set[str] = set()
        for tid, task in enabled_watch_tasks:
            watch_cfg: Dict[str, Any] = task.get("schedule", {}).get("watch", {}) or {}
            root_dir: Optional[Path] = _resolve_watch_path(str(watch_cfg.get("path", "")))
            if root_dir is None or not root_dir.is_dir():
                logger.warning(
                    f"[TaskEngine] Watch task '{task.get('name', tid)}' skipped: directory not found ({watch_cfg.get('path')})."
                )
                continue

            active_watch_ids.add(tid)
            recursive: bool = bool(watch_cfg.get("recursive", False))
            files_snap, dirs_list = _scan_watch_dir_snapshot(root_dir, recursive=recursive)

            with self._lock:
                is_newly_attached: bool = tid not in self._task_watch_snapshots
                if is_newly_attached:
                    self._task_watch_snapshots[tid] = files_snap
                    if bool(watch_cfg.get("process_existing", False)):
                        process_existing_ids.append(tid)

            dir_set: Set[str] = set(dirs_list)
            desired_task_dirs[tid] = dir_set
            for d_str in dir_set:
                desired_dir_to_tasks.setdefault(d_str, set()).add(tid)

        # Clean up disabled/deleted watch tasks' snapshots and debounce timers
        with self._lock:
            stale_ids: List[str] = [tid for tid in list(self._task_watch_snapshots.keys()) if tid not in active_watch_ids]
            for tid in stale_ids:
                self._task_watch_snapshots.pop(tid, None)
                self._task_watch_removed_grace.pop(tid, None)
                self._watch_pending_recheck.discard(tid)
                for rk in [k for k in list(self._watch_retry_counts.keys()) if k[0] == tid]:
                    self._watch_retry_counts.pop(rk, None)
            self._watch_dir_to_tasks = desired_dir_to_tasks
            self._task_watch_dirs = desired_task_dirs

        for tid in [t for t in list(self._watch_debounce_timers.keys()) if t not in active_watch_ids]:
            tmr = self._watch_debounce_timers.pop(tid, None)
            if tmr is not None:
                tmr.stop()
                tmr.deleteLater()

        current_watched: Set[str] = set(self._fs_watcher.directories())
        desired_watched: Set[str] = set(desired_dir_to_tasks.keys())

        to_remove: List[str] = list(current_watched - desired_watched)
        if to_remove:
            self._fs_watcher.removePaths(to_remove)

        to_add: List[str] = list(desired_watched - current_watched)
        if to_add:
            self._fs_watcher.addPaths(to_add)

        if active_watch_ids:
            logger.debug(
                f"[TaskEngine] Synced OS folder watcher: {len(active_watch_ids)} watch task(s), "
                f"{len(desired_watched)} directory handle(s)."
            )

        for tid in process_existing_ids:
            self._dispatch_watch_worker(tid, force_existing=True, bypass_condition=False)

    def _schedule_watch_debounce_threadsafe(self, task_id: str, delay_ms: Optional[int] = None) -> None:
        if not self._running:
            return
        _run_on_main_thread(lambda tid=task_id, ms=delay_ms: self._schedule_watch_debounce(tid, ms))

    def _schedule_watch_debounce(self, task_id: str, delay_ms: Optional[int] = None) -> None:
        if not self._running:
            return
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or not task.get("enabled", True):
                return
            watch_cfg: Dict[str, Any] = task.get("schedule", {}).get("watch", {}) or {}
            wait_ms: int = int(delay_ms) if delay_ms is not None else max(100, int(watch_cfg.get("debounce_ms", 600) or 600))

        tmr = self._watch_debounce_timers.get(task_id)
        if tmr is None:
            tmr = QTimer(self)
            tmr.setSingleShot(True)
            tmr.timeout.connect(lambda tid=task_id: self._on_watch_debounce_timeout(tid))
            self._watch_debounce_timers[task_id] = tmr
        tmr.start(max(100, wait_ms))

    def _on_watch_directory_changed(self, changed_dir: str) -> None:
        # Native OS directory event callback — simply arms lightweight per-task debounce timers
        if not self._running:
            return
        with self._lock:
            task_ids: List[str] = list(self._watch_dir_to_tasks.get(changed_dir, set()))
            if not task_ids:
                norm_changed: str = os.path.normcase(os.path.abspath(changed_dir))
                for d_key, tids in self._watch_dir_to_tasks.items():
                    if os.path.normcase(os.path.abspath(d_key)) == norm_changed:
                        task_ids.extend(tids)
        for tid in set(task_ids):
            self._schedule_watch_debounce(tid)

    def _on_watch_debounce_timeout(self, task_id: str) -> None:
        if not self._running:
            return
        self._dispatch_watch_worker(task_id, force_existing=False, bypass_condition=False)

    def _dispatch_watch_worker(
        self,
        task_id: str,
        force_existing: bool = False,
        bypass_condition: bool = False,
    ) -> bool:
        with self._lock:
            if task_id not in self._tasks:
                return False
            rt = self._get_runtime_state_unlocked(task_id)
            if rt["is_running"]:
                self._watch_pending_recheck.add(task_id)
                return False
            rt["is_running"] = True

        runnable = _WatchTaskRunnable(
            self,
            task_id,
            force_existing=force_existing,
            bypass_condition=bypass_condition,
        )
        QThreadPool.globalInstance().start(runnable)
        return True

    def _run_watch_task_worker(
        self,
        task_id: str,
        force_existing: bool = False,
        bypass_condition: bool = False,
    ) -> None:
        # Processes debounced folder watchdog events in QThreadPool with zero idle CPU and zero LLM overhead in direct mode
        deferred_retry_needed: bool = False
        try:
            with self._lock:
                raw_task: Optional[Dict[str, Any]] = self._tasks.get(task_id)
                if raw_task is None:
                    return
                task_snapshot: Dict[str, Any] = copy.deepcopy(raw_task)
                prev_snap: Dict[str, Tuple[int, int]] = dict(self._task_watch_snapshots.get(task_id, {}))

            if not force_existing and not task_snapshot.get("enabled", True):
                return

            task_name: str = str(task_snapshot.get("name", task_id))
            watch_cfg: Dict[str, Any] = task_snapshot.get("schedule", {}).get("watch", {}) or {}
            root_dir: Optional[Path] = _resolve_watch_path(str(watch_cfg.get("path", "")))
            if root_dir is None or not root_dir.is_dir():
                return

            recursive: bool = bool(watch_cfg.get("recursive", False))
            events: Set[str] = set(watch_cfg.get("events") or ["created"])
            new_snap, dirs_list = _scan_watch_dir_snapshot(root_dir, recursive=recursive)

            if recursive:
                with self._lock:
                    known_dirs: Set[str] = set(self._task_watch_dirs.get(task_id, set()))
                if set(dirs_list) != known_dirs:
                    self._sync_watchers_threadsafe()

            now_mono: float = time.monotonic()
            removed_now: Set[str] = set(prev_snap.keys()) - set(new_snap.keys())
            with self._lock:
                grace_map: Dict[str, float] = {
                    p: ts
                    for p, ts in (self._task_watch_removed_grace.get(task_id) or {}).items()
                    if (now_mono - ts) <= _ATOMIC_SAVE_GRACE_SEC
                }
                for rem_p in removed_now:
                    grace_map[rem_p] = now_mono
                self._task_watch_removed_grace[task_id] = grace_map
                recent_removed: Set[str] = set(grace_map.keys())

            is_new_only_mode: bool = bool(watch_cfg.get("new_only", False)) or (
                "created" in events and "modified" not in events
            )

            if force_existing:
                candidate_paths: List[str] = sorted(new_snap.keys())
            else:
                changed_set: Set[str] = set()
                if "created" in events:
                    added_paths: Set[str] = set(new_snap.keys()) - set(prev_snap.keys())
                    if is_new_only_mode:
                        # Filter transient delete+rename atomic saves of already-existing files
                        added_paths = {p for p in added_paths if p not in recent_removed}
                    changed_set.update(added_paths)
                if "modified" in events and not bool(watch_cfg.get("new_only", False)):
                    for fp_key in (set(new_snap.keys()) & set(prev_snap.keys())):
                        if new_snap[fp_key] != prev_snap[fp_key]:
                            changed_set.add(fp_key)
                candidate_paths = sorted(changed_set)

            excluded_dests: List[Path] = _extract_task_move_destinations(task_snapshot)
            matched_files: List[Path] = []
            for fp_str in candidate_paths:
                fp_obj: Path = Path(fp_str)
                if not fp_obj.is_file():
                    continue
                if _file_matches_watch_filter(fp_obj, watch_cfg, excluded_dest_dirs=excluded_dests):
                    matched_files.append(fp_obj)

            if not matched_files:
                with self._lock:
                    self._task_watch_snapshots[task_id] = new_snap
                return

            condition: Optional[Dict[str, Any]] = task_snapshot.get("condition")
            fire_policy: Dict[str, Any] = task_snapshot.get("fire_policy", {}) or {}
            fp_mode: str = str(fire_policy.get("mode", "always")).lower()
            cooldown_sec: int = max(1, int(fire_policy.get("cooldown_sec", 1800) or 1800))
            process: Dict[str, Any] = task_snapshot.get("process", {}) or {}
            proc_mode: str = str(process.get("mode", "direct")).lower()

            file_outcomes: List[Dict[str, Any]] = []
            locked_paths: Set[str] = set()

            for fp_obj in matched_files:
                if not fp_obj.is_file():
                    continue

                event_ctx: Dict[str, Any] = {
                    "task_id": task_id,
                    "task_name": task_name,
                    "file_path": str(fp_obj),
                    "filepath": str(fp_obj),
                    "path": str(fp_obj),
                    "file_name": fp_obj.name,
                    "filename": fp_obj.name,
                    "file_stem": fp_obj.stem,
                    "file_ext": fp_obj.suffix,
                    "ext": fp_obj.suffix,
                    "watch_dir": str(root_dir),
                    "folder": str(root_dir),
                }

                should_fire: bool = True
                if not bypass_condition and isinstance(condition, dict) and str(condition.get("tool_name", "")).strip():
                    cond_tool: str = str(condition.get("tool_name", "")).strip()
                    cond_args: Dict[str, Any] = _render_template_value(
                        dict(condition.get("tool_args", {})),
                        event_ctx,
                    )
                    extract_path: str = str(condition.get("extract_path", "") or "")
                    operator: str = str(condition.get("operator", "=="))
                    target_val: str = str(condition.get("target_value", ""))

                    tool_out: Any = _execute_tool_safely(cond_tool, cond_args)
                    actual_val: Any = extract_value_by_path(tool_out, extract_path)
                    cond_passed: bool = evaluate_operator(actual_val, operator, target_val)

                    now_ts: float = time.time()
                    with self._lock:
                        rt = self._get_runtime_state_unlocked(task_id)
                        prev_cond: bool = bool(rt["last_condition"])
                        last_fired_ts: float = float(rt["last_fired_ts"])
                        if fp_mode == "always":
                            should_fire = cond_passed
                        elif fp_mode == "on_change":
                            if cond_passed and not prev_cond:
                                rt["last_condition"] = True
                                should_fire = True
                            elif cond_passed and prev_cond:
                                should_fire = False
                            else:
                                rt["last_condition"] = False
                                should_fire = False
                        elif fp_mode == "cooldown":
                            if cond_passed and (now_ts - last_fired_ts) >= float(cooldown_sec):
                                rt["last_fired_ts"] = now_ts
                                should_fire = True
                            else:
                                should_fire = False
                        else:
                            should_fire = cond_passed

                if not should_fire:
                    continue

                if proc_mode == "flow" or process.get("steps"):
                    flow_res: Dict[str, Any] = execute_flow_steps(
                        steps=list(process.get("steps") or []),
                        initial_ctx=event_ctx,
                        tool_executor=_execute_tool_safely,
                        slm_executor=_run_slm_agentic_process,
                        arg_preparer=_render_watch_action_args,
                        task_name=task_name,
                    )
                    if flow_res.get("locked"):
                        retry_key = (task_id, str(fp_obj))
                        with self._lock:
                            retries: int = int(self._watch_retry_counts.get(retry_key, 0)) + 1
                            if retries <= 5:
                                self._watch_retry_counts[retry_key] = retries
                                locked_paths.add(str(fp_obj))
                                deferred_retry_needed = True
                            else:
                                self._watch_retry_counts.pop(retry_key, None)
                    else:
                        with self._lock:
                            self._watch_retry_counts.pop((task_id, str(fp_obj)), None)
                        file_outcomes.append({"file_path": str(fp_obj), "flow": flow_res})
                elif proc_mode == "direct":
                    action_results: List[Dict[str, Any]] = []
                    was_locked: bool = False
                    for act in list(process.get("direct_actions", [])):
                        t_name: str = str(act.get("tool_name", "")).strip()
                        raw_t_args: Dict[str, Any] = dict(act.get("tool_args", {}))
                        if not t_name:
                            continue
                        t_args: Dict[str, Any] = _render_watch_action_args(t_name, raw_t_args, event_ctx)
                        res: Any = _execute_tool_safely(t_name, t_args)
                        if isinstance(res, dict) and res.get("locked"):
                            was_locked = True
                        action_results.append({"tool_name": t_name, "tool_args": t_args, "result": res})

                    if was_locked:
                        retry_key = (task_id, str(fp_obj))
                        with self._lock:
                            retries = int(self._watch_retry_counts.get(retry_key, 0)) + 1
                            if retries <= 5:
                                self._watch_retry_counts[retry_key] = retries
                                locked_paths.add(str(fp_obj))
                                deferred_retry_needed = True
                            else:
                                self._watch_retry_counts.pop(retry_key, None)
                    else:
                        with self._lock:
                            self._watch_retry_counts.pop((task_id, str(fp_obj)), None)
                        file_outcomes.append({"file_path": str(fp_obj), "actions": action_results})
                else:
                    base_prompt: str = str(process.get("slm_prompt", "")).strip()
                    enriched_prompt: str = (
                        f"{_render_template_value(base_prompt, event_ctx)}\n\n"
                        f"[Folder Watchdog Event] Matched file: {fp_obj} "
                        f"(name={fp_obj.name}, ext={fp_obj.suffix}, watch_dir={root_dir})"
                    ).strip()
                    allowed_tools: List[str] = list(process.get("allowed_tools", []))
                    slm_res: Dict[str, Any] = _run_slm_agentic_process(enriched_prompt, allowed_tools)
                    file_outcomes.append({"file_path": str(fp_obj), "slm_result": slm_res})

                if task_snapshot.get("auto_disable_on_fire", False) and file_outcomes:
                    break

            # Refresh snapshot AFTER our own move/delete actions so we never self-trigger
            post_snap, _ = _scan_watch_dir_snapshot(root_dir, recursive=recursive)
            for lp in locked_paths:
                post_snap.pop(lp, None)
            with self._lock:
                self._task_watch_snapshots[task_id] = post_snap

            if not file_outcomes:
                return

            now_dt: datetime = _now_dt()
            auto_disabled: bool = False
            with self._lock:
                live_task: Optional[Dict[str, Any]] = self._tasks.get(task_id)
                if live_task is not None:
                    live_task["last_run"] = _format_dt(now_dt)
                    if not bypass_condition and live_task.get("auto_disable_on_fire", False):
                        live_task["enabled"] = False
                        live_task["next_run"] = ""
                        auto_disabled = True
                    _atomic_write_json(self._task_path(task_id), live_task)

            outcome: Dict[str, Any] = {
                "status": "success",
                "mode": proc_mode,
                "trigger": "watch",
                "matched_count": len(file_outcomes),
                "files": file_outcomes,
            }
            logger.info(
                f"[TaskEngine] Watch task '{task_name}' ({task_id}) processed {len(file_outcomes)} file(s) ({proc_mode} mode)."
            )
            self.task_fired.emit(task_id, outcome)
            self.tasks_changed.emit()
            if auto_disabled:
                self._sync_watchers_threadsafe()

        except Exception as exc:
            err_msg: str = f"Watch task '{task_id}' execution error: {exc}"
            logger.error(f"[TaskEngine] {err_msg}")
            self.task_error.emit(task_id, err_msg)
        finally:
            recheck_needed: bool = False
            with self._lock:
                rt = self._runtime_state.get(task_id)
                if rt is not None:
                    rt["is_running"] = False
                if task_id in self._watch_pending_recheck:
                    self._watch_pending_recheck.discard(task_id)
                    recheck_needed = True
            if self._running:
                if deferred_retry_needed:
                    self._schedule_watch_debounce_threadsafe(task_id, delay_ms=1500)
                elif recheck_needed:
                    self._schedule_watch_debounce_threadsafe(task_id, delay_ms=250)

    def _dispatch_task_worker(self, task_id: str, bypass_condition: bool = False) -> bool:
        # Queues task evaluation/execution into QThreadPool with per-task is_running lock
        with self._lock:
            if task_id not in self._tasks:
                return False
            rt = self._get_runtime_state_unlocked(task_id)
            if rt["is_running"]:
                logger.debug(f"[TaskEngine] Skipping overlapping run for '{task_id}' (already running).")
                return False
            rt["is_running"] = True

        runnable = _TaskExecutionRunnable(self, task_id, bypass_condition=bypass_condition)
        QThreadPool.globalInstance().start(runnable)
        return True

    def _run_task_worker(self, task_id: str, bypass_condition: bool = False) -> None:
        # Worker thread pipeline: Guard Condition -> Fire Policy State Machine -> Process Execution
        try:
            with self._lock:
                raw_task: Optional[Dict[str, Any]] = self._tasks.get(task_id)
                if raw_task is None:
                    return
                task_snapshot: Dict[str, Any] = copy.deepcopy(raw_task)

            task_name: str = str(task_snapshot.get("name", task_id))
            condition: Optional[Dict[str, Any]] = task_snapshot.get("condition")
            fire_policy: Dict[str, Any] = task_snapshot.get("fire_policy", {}) or {}
            fp_mode: str = str(fire_policy.get("mode", "always")).lower()
            cooldown_sec: int = max(1, int(fire_policy.get("cooldown_sec", 1800) or 1800))

            should_fire: bool = True

            if not bypass_condition and isinstance(condition, dict) and str(condition.get("tool_name", "")).strip():
                cond_tool: str = str(condition.get("tool_name", "")).strip()
                cond_args: Dict[str, Any] = dict(condition.get("tool_args", {}))
                extract_path: str = str(condition.get("extract_path", "") or "")
                operator: str = str(condition.get("operator", "=="))
                target_val: str = str(condition.get("target_value", ""))

                tool_out: Any = _execute_tool_safely(cond_tool, cond_args)
                actual_val: Any = extract_value_by_path(tool_out, extract_path)
                cond_passed: bool = evaluate_operator(actual_val, operator, target_val)

                logger.debug(
                    f"[TaskEngine] Condition for '{task_name}': {cond_tool} -> "
                    f"actual={actual_val!r} {operator} {target_val!r} => {cond_passed}"
                )

                now_ts: float = time.time()
                with self._lock:
                    rt = self._get_runtime_state_unlocked(task_id)
                    prev_cond: bool = bool(rt["last_condition"])
                    last_fired_ts: float = float(rt["last_fired_ts"])

                    if fp_mode == "always":
                        should_fire = cond_passed
                    elif fp_mode == "on_change":
                        if cond_passed and not prev_cond:
                            rt["last_condition"] = True
                            should_fire = True
                            logger.info(
                                f"[TaskEngine] Rising-edge transition (False -> True) for '{task_name}': FIRING."
                            )
                        elif cond_passed and prev_cond:
                            should_fire = False
                            logger.debug(
                                f"[TaskEngine] Rising-edge hold (True -> True) for '{task_name}': SKIP."
                            )
                        else:
                            if prev_cond:
                                logger.info(
                                    f"[TaskEngine] Rising-edge reset (True -> False) for '{task_name}': RE-ARMED."
                                )
                            rt["last_condition"] = False
                            should_fire = False
                    elif fp_mode == "cooldown":
                        if cond_passed and (now_ts - last_fired_ts) >= float(cooldown_sec):
                            rt["last_fired_ts"] = now_ts
                            should_fire = True
                        else:
                            should_fire = False
                    else:
                        should_fire = cond_passed

            if not should_fire:
                return

            # Execute process payload (direct mode or restricted SLM agentic mode)
            process: Dict[str, Any] = task_snapshot.get("process", {}) or {}
            proc_mode: str = str(process.get("mode", "direct")).lower()
            outcome: Dict[str, Any] = {}

            if proc_mode == "flow" or process.get("steps"):
                outcome = execute_flow_steps(
                    steps=list(process.get("steps") or []),
                    initial_ctx={"task_id": task_id, "task_name": task_name},
                    tool_executor=_execute_tool_safely,
                    slm_executor=_run_slm_agentic_process,
                    task_name=task_name,
                )
            elif proc_mode == "direct":
                action_results: List[Dict[str, Any]] = []
                sched_ctx: Dict[str, Any] = {"task_id": task_id, "task_name": task_name}
                for act in list(process.get("direct_actions", [])):
                    t_name: str = str(act.get("tool_name", "")).strip()
                    t_args: Dict[str, Any] = render_flow_template(dict(act.get("tool_args", {})), sched_ctx)
                    if not t_name:
                        continue
                    res: Any = _execute_tool_safely(t_name, t_args)
                    action_results.append(
                        {
                            "tool_name": t_name,
                            "result": res,
                        }
                    )
                outcome = {
                    "status": "success",
                    "mode": "direct",
                    "actions": action_results,
                }
            else:
                slm_prompt: str = str(process.get("slm_prompt", "")).strip()
                allowed_tools: List[str] = list(process.get("allowed_tools", []))
                outcome = _run_slm_agentic_process(slm_prompt, allowed_tools)

            # Persist disk state ONLY when task actually fires (or auto-disables)
            now_dt: datetime = _now_dt()
            with self._lock:
                live_task: Optional[Dict[str, Any]] = self._tasks.get(task_id)
                if live_task is not None:
                    live_task["last_run"] = _format_dt(now_dt)
                    if not bypass_condition:
                        if live_task.get("auto_disable_on_fire", False) or (
                            str(live_task.get("schedule", {}).get("type", "")) == "once"
                        ):
                            live_task["enabled"] = False
                            live_task["next_run"] = ""
                        else:
                            next_dt: Optional[datetime] = compute_next_run(
                                live_task.get("schedule", {}),
                                now=now_dt,
                                after_fire=True,
                            )
                            live_task["next_run"] = _format_dt(next_dt)
                    _atomic_write_json(self._task_path(task_id), live_task)

            logger.info(f"[TaskEngine] Task '{task_name}' ({task_id}) fired successfully ({proc_mode} mode).")
            self.task_fired.emit(task_id, outcome)
            self.tasks_changed.emit()
            self._arm_next_timer_threadsafe()

        except Exception as exc:
            err_msg: str = f"Task '{task_id}' execution error: {exc}"
            logger.error(f"[TaskEngine] {err_msg}")
            self.task_error.emit(task_id, err_msg)
        finally:
            with self._lock:
                rt = self._runtime_state.get(task_id)
                if rt is not None:
                    rt["is_running"] = False

    def list_tasks(self, filter_enabled: Optional[bool] = None) -> List[Dict[str, Any]]:
        # Returns normalized copies of all tasks (optionally filtered by enabled state)
        with self._lock:
            items: List[Dict[str, Any]] = [copy.deepcopy(t) for t in self._tasks.values()]

        if filter_enabled is not None:
            want: bool = bool(filter_enabled)
            items = [t for t in items if bool(t.get("enabled", True)) == want]

        items.sort(key=lambda t: (not bool(t.get("enabled", True)), str(t.get("name", "")).lower()))
        return items

    def _resolve_task_id_unlocked(self, identifier: str) -> Tuple[Optional[str], Optional[str]]:
        # Resolves a task by exact task_id, exact case-insensitive name, or unique name substring
        clean: str = str(identifier or "").strip()
        if not clean:
            return None, "task_id (or task_name) is required."
        if clean in self._tasks:
            return clean, None

        low: str = clean.lower()
        exact_matches: List[str] = [
            tid for tid, t in self._tasks.items() if str(t.get("name", "")).strip().lower() == low
        ]
        if len(exact_matches) == 1:
            return exact_matches[0], None
        if len(exact_matches) > 1:
            choices: str = ", ".join(f"{tid} ('{self._tasks[tid]['name']}')" for tid in exact_matches)
            return None, f"Multiple tasks match '{clean}': {choices}. Specify the exact task_id."

        partial_matches: List[str] = [
            tid for tid, t in self._tasks.items() if low in str(t.get("name", "")).strip().lower()
        ]
        if len(partial_matches) == 1:
            return partial_matches[0], None
        if len(partial_matches) > 1:
            choices = ", ".join(f"{tid} ('{self._tasks[tid]['name']}')" for tid in partial_matches)
            return None, f"Ambiguous task name '{clean}'. Matching tasks: {choices}. Specify the exact task_id."

        return None, f"Task '{clean}' not found."

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            resolved_id, _err = self._resolve_task_id_unlocked(task_id)
            if resolved_id is None:
                return None
            task = self._tasks.get(resolved_id)
            return copy.deepcopy(task) if task is not None else None

    def get_task_details(self, identifier: str) -> Dict[str, Any]:
        # Returns full task configuration plus human-readable summaries for LLM inspection prior to modification
        with self._lock:
            resolved_id, err = self._resolve_task_id_unlocked(identifier)
            if resolved_id is None:
                return {"status": "error", "message": err or f"Task '{identifier}' not found."}
            task: Dict[str, Any] = copy.deepcopy(self._tasks[resolved_id])
        return {
            "status": "success",
            "schedule_summary": describe_schedule(task.get("schedule", {})),
            "process_summary": describe_process(task.get("process")),
            "condition_summary": describe_condition(task.get("condition")),
            "task": task,
        }

    def create_task(
        self,
        name: str,
        schedule: Dict[str, Any],
        process: Dict[str, Any],
        condition: Optional[Dict[str, Any]] = None,
        fire_policy: Optional[Dict[str, Any]] = None,
        auto_disable_on_fire: bool = False,
        enabled: bool = True,
    ) -> Dict[str, Any]:
        # Creates a new task, computes initial next_run, persists atomically, and re-arms timer
        task_payload: Dict[str, Any] = _normalize_task_payload(
            {
                "name": name,
                "enabled": enabled,
                "auto_disable_on_fire": auto_disable_on_fire,
                "schedule": schedule,
                "condition": condition,
                "fire_policy": fire_policy or {"mode": "always", "cooldown_sec": 1800},
                "process": process,
            }
        )
        sched_type: str = str(task_payload.get("schedule", {}).get("type", "")).lower()
        if sched_type == "watch":
            watch_cfg: Dict[str, Any] = task_payload["schedule"].get("watch", {}) or {}
            watch_dir: Optional[Path] = _resolve_watch_path(str(watch_cfg.get("path", "")))
            if watch_dir is None:
                return {
                    "status": "error",
                    "message": "Watch task requires a non-empty 'schedule.watch.path' directory.",
                }
            if not watch_dir.exists():
                return {
                    "status": "error",
                    "message": f"Watch folder does not exist: '{watch_dir}'. Verify the path with list_dir first.",
                }
            if not watch_dir.is_dir():
                return {
                    "status": "error",
                    "message": f"Watch path is not a directory: '{watch_dir}'.",
                }
            task_payload["schedule"]["watch"]["path"] = str(watch_dir)
            task_payload["next_run"] = ""
            initial_watch_snap: Optional[Dict[str, Tuple[int, int]]] = None
            if task_payload["enabled"] and not bool(watch_cfg.get("process_existing", False)):
                initial_watch_snap, _ = _scan_watch_dir_snapshot(
                    watch_dir,
                    recursive=bool(watch_cfg.get("recursive", False)),
                )
        else:
            initial_watch_snap = None
            next_dt: Optional[datetime] = (
                compute_next_run(task_payload["schedule"], now=_now_dt(), after_fire=False)
                if task_payload["enabled"]
                else None
            )
            task_payload["next_run"] = _format_dt(next_dt)

        with self._lock:
            _atomic_write_json(self._task_path(task_payload["id"]), task_payload)
            self._tasks[task_payload["id"]] = task_payload
            if initial_watch_snap is not None:
                # Immediately baseline existing files so new_only tasks never miss rapid additions or fire on old files
                self._task_watch_snapshots[task_payload["id"]] = initial_watch_snap

        logger.info(
            f"[TaskEngine] Created task '{task_payload['name']}' ({task_payload['id']}), "
            f"schedule='{describe_schedule(task_payload['schedule'])}', "
            f"next_run={task_payload['next_run'] or ('event-driven' if sched_type == 'watch' else 'none')}."
        )
        self.tasks_changed.emit()
        self._arm_next_timer_threadsafe()
        self._sync_watchers_threadsafe()
        return {
            "status": "success",
            "schedule_summary": describe_schedule(task_payload["schedule"]),
            "process_summary": describe_process(task_payload.get("process")),
            "task": copy.deepcopy(task_payload),
        }

    def update_task(self, task_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        # Applies deep-merged partial or full updates to an existing task and re-arms timer/watchers
        raw_updates: Dict[str, Any] = dict(updates or {})
        if not raw_updates:
            return {
                "status": "error",
                "message": (
                    "No update fields provided. Pass fields to modify such as name, schedule, watch, "
                    "process, condition, clear_condition, fire_policy, enabled, or auto_disable_on_fire."
                ),
            }

        with self._lock:
            resolved_id, err = self._resolve_task_id_unlocked(task_id)
            if resolved_id is None:
                return {"status": "error", "message": err or f"Task '{task_id}' not found."}
            clean_id: str = resolved_id
            existing: Dict[str, Any] = self._tasks[clean_id]

            merged: Dict[str, Any] = _merge_task_updates(existing, raw_updates)
            normalized: Dict[str, Any] = _normalize_task_payload(merged, existing_id=clean_id)
            sched_type: str = str(normalized.get("schedule", {}).get("type", "")).lower()
            if sched_type == "watch":
                watch_cfg: Dict[str, Any] = normalized["schedule"].get("watch", {}) or {}
                watch_dir: Optional[Path] = _resolve_watch_path(str(watch_cfg.get("path", "")))
                if watch_dir is None or not watch_dir.is_dir():
                    return {
                        "status": "error",
                        "message": f"Watch folder does not exist or is not a directory: '{watch_cfg.get('path', '')}'.",
                    }
                normalized["schedule"]["watch"]["path"] = str(watch_dir)
                normalized["next_run"] = ""
            elif normalized["enabled"]:
                next_dt: Optional[datetime] = compute_next_run(
                    normalized["schedule"],
                    now=_now_dt(),
                    after_fire=False,
                )
                normalized["next_run"] = _format_dt(next_dt)
            else:
                normalized["next_run"] = ""

            old_sched: Dict[str, Any] = existing.get("schedule", {}) or {}
            old_watch: Dict[str, Any] = old_sched.get("watch", {}) or {}
            new_watch: Dict[str, Any] = normalized.get("schedule", {}).get("watch", {}) or {}
            watch_target_changed: bool = (
                str(old_sched.get("type", "")).lower() != sched_type
                or str(old_watch.get("path", "")) != str(new_watch.get("path", ""))
                or bool(old_watch.get("recursive", False)) != bool(new_watch.get("recursive", False))
                or (not bool(existing.get("enabled", True)) and bool(normalized.get("enabled", True)))
                or (not bool(old_watch.get("process_existing", False)) and bool(new_watch.get("process_existing", False)))
            )

            _atomic_write_json(self._task_path(clean_id), normalized)
            self._tasks[clean_id] = normalized
            # Reset transient rising-edge state; only re-baseline watch snapshot when watch target/enable state changed
            self._runtime_state.pop(clean_id, None)
            if not normalized["enabled"]:
                self._task_watch_snapshots.pop(clean_id, None)
                self._task_watch_removed_grace.pop(clean_id, None)
            elif sched_type == "watch" and watch_target_changed:
                self._task_watch_removed_grace.pop(clean_id, None)
                if bool(new_watch.get("process_existing", False)):
                    self._task_watch_snapshots.pop(clean_id, None)
                else:
                    re_dir: Optional[Path] = _resolve_watch_path(str(new_watch.get("path", "")))
                    if re_dir is not None and re_dir.is_dir():
                        re_snap, _ = _scan_watch_dir_snapshot(
                            re_dir,
                            recursive=bool(new_watch.get("recursive", False)),
                        )
                        self._task_watch_snapshots[clean_id] = re_snap
                    else:
                        self._task_watch_snapshots.pop(clean_id, None)

        logger.info(
            f"[TaskEngine] Updated task '{normalized['name']}' ({clean_id}), "
            f"schedule='{describe_schedule(normalized['schedule'])}'."
        )
        self.tasks_changed.emit()
        self._arm_next_timer_threadsafe()
        self._sync_watchers_threadsafe()
        return {
            "status": "success",
            "schedule_summary": describe_schedule(normalized["schedule"]),
            "process_summary": describe_process(normalized.get("process")),
            "task": copy.deepcopy(normalized),
        }

    def toggle_task(self, task_id: str, enabled: bool) -> Dict[str, Any]:
        # Enables or disables a task and recalculates its next_run timestamp
        return self.update_task(task_id, {"enabled": _coerce_bool(enabled, default=True)})

    def delete_task(self, task_id: str) -> Dict[str, Any]:
        # Deletes a task file from disk, clears RAM runtime state, and re-arms the single timer
        with self._lock:
            resolved_id, err = self._resolve_task_id_unlocked(task_id)
            if resolved_id is not None:
                clean_id: str = resolved_id
            else:
                fallback_id: str = str(task_id or "").strip()
                if not fallback_id or not self._task_path(fallback_id).is_file():
                    return {"status": "error", "message": err or f"Task '{task_id}' not found."}
                clean_id = fallback_id
            self._tasks.pop(clean_id, None)
            self._runtime_state.pop(clean_id, None)
            path: Path = self._task_path(clean_id)
            if path.is_file():
                try:
                    path.unlink()
                except Exception as exc:
                    return {"status": "error", "message": f"Failed deleting task file: {exc}"}

        logger.info(f"[TaskEngine] Deleted task '{clean_id}'.")
        self.tasks_changed.emit()
        self._arm_next_timer_threadsafe()
        self._sync_watchers_threadsafe()
        return {
            "status": "success",
            "deleted_id": clean_id,
        }

    def run_task_now(self, task_id: str) -> Dict[str, Any]:
        # Immediately executes a task's process in a background QThreadPool worker (used by Settings 'Run Now')
        clean_id: str = str(task_id or "").strip()
        with self._lock:
            task = self._tasks.get(clean_id)
            if task is None:
                return {"status": "error", "message": f"Task '{clean_id}' not found."}
            is_watch: bool = str(task.get("schedule", {}).get("type", "")).lower() == "watch"
        if is_watch:
            started = self._dispatch_watch_worker(clean_id, force_existing=True, bypass_condition=True)
            if not started:
                return {"status": "warning", "message": "Watch task is already scanning."}
            return {"status": "success", "message": f"Scanning watched folder for task '{clean_id}' in background worker."}
        started = self._dispatch_task_worker(clean_id, bypass_condition=True)
        if not started:
            return {"status": "warning", "message": "Task is already running."}
        return {"status": "success", "message": f"Triggered task '{clean_id}' in background worker."}


# Global singleton instance shared across app startup, Settings UI, Memory Engine, and LLM tools
task_engine: TaskEngine = TaskEngine()


def _parse_json_object_arg(raw: Any) -> Dict[str, Any]:
    # Accepts dicts or JSON-encoded object strings (with Windows backslash repair fallback)
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        cleaned: str = raw.strip()
        if not cleaned:
            return {}
        try:
            decoded: Any = json.loads(cleaned)
            if isinstance(decoded, dict):
                return decoded
        except Exception:
            try:
                repaired: str = re.sub(
                    r'(?<!\\)\\(?!(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))',
                    r"\\\\",
                    cleaned,
                )
                decoded = json.loads(repaired)
                if isinstance(decoded, dict):
                    return decoded
            except Exception:
                return {}
    return {}


_FLAT_FLOW_ACTION_KEYS: Tuple[str, ...] = (
    "notify_title",
    "notify_message",
    "notify_click_required",
    "notify_level",
    "notify_duration_ms",
    "prompt_question",
    "prompt_options",
    "prompt_placeholder",
    "on_blank",
    "allow_custom",
    "custom_var_name",
    "var_name",
    "launch_app",
    "launch_args",
    "move_to",
    "destination",
    "conflict_policy",
    "action_tool",
    "action_args",
    "on_yes_tool",
    "on_yes_args",
    "on_no_tool",
    "on_no_args",
    "on_custom_tool",
    "on_custom_args",
)

_FLAT_WATCH_KEYS: Tuple[str, ...] = (
    "watch_path",
    "extensions",
    "extension",
    "ext",
    "file_extension",
    "pattern",
    "new_only",
    "only_new",
    "recursive",
    "process_existing",
    "debounce_ms",
    "events",
)


def _extract_primary_tool_steps_from_task(task: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    # Extracts existing non-notification tool steps from a task so modify_task can wrap them cleanly in a flow
    if not isinstance(task, dict):
        return []
    proc: Dict[str, Any] = task.get("process") if isinstance(task.get("process"), dict) else {}
    found: List[Dict[str, Any]] = []

    for act in list(proc.get("direct_actions") or []):
        if not isinstance(act, dict):
            continue
        t_name: str = str(act.get("tool_name", "")).strip()
        if t_name and t_name != "send_notification":
            found.append({
                "type": "tool",
                "tool_name": t_name,
                "tool_args": dict(act.get("tool_args") or {}),
            })
    if found:
        return found

    def _walk(step_list: Any) -> None:
        if not isinstance(step_list, list):
            return
        for st in step_list:
            if not isinstance(st, dict):
                continue
            st_type: str = str(st.get("type", "")).lower()
            if st_type == "tool":
                t_name_inner: str = str(st.get("tool_name", "")).strip()
                if t_name_inner and t_name_inner != "send_notification":
                    found.append({
                        "type": "tool",
                        "tool_name": t_name_inner,
                        "tool_args": dict(st.get("tool_args") or {}),
                    })
            elif st_type == "notify":
                _walk(st.get("on_click"))
            elif st_type == "prompt":
                cases = st.get("cases") if isinstance(st.get("cases"), dict) else {}
                if isinstance(cases.get("yes"), list):
                    _walk(cases.get("yes"))
                else:
                    for b_val in cases.values():
                        if isinstance(b_val, list):
                            _walk(b_val)
            elif st_type == "if":
                _walk(st.get("then"))

    _walk(proc.get("steps"))
    return found


def _build_process_from_flat_args(
    args: Dict[str, Any],
    existing_task: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    # Deterministically builds a nested flow or direct process payload from flat LLM arguments
    action_tool: str = str(args.get("action_tool") or args.get("on_yes_tool") or "").strip()
    action_args: Dict[str, Any] = _parse_json_object_arg(
        args.get("action_args") if "action_args" in args else args.get("on_yes_args")
    )
    launch_app_name: str = str(args.get("launch_app") or "").strip()
    launch_args_raw: Any = args.get("launch_args")
    move_to_dir: str = str(args.get("move_to") or args.get("destination") or "").strip()

    primary_steps: List[Dict[str, Any]] = []
    if action_tool:
        if action_tool == "app_launch" and not action_args and launch_app_name:
            action_args = {
                "app": launch_app_name,
                "args": launch_args_raw if launch_args_raw is not None else "{file_path}",
            }
        elif action_tool == "move_path" and move_to_dir and "destination" not in action_args:
            action_args.setdefault("source", "{file_path}")
            action_args["destination"] = move_to_dir
            action_args.setdefault("conflict_policy", "rename")
            action_args.setdefault("into_directory", True)
        primary_steps.append({
            "type": "tool",
            "tool_name": action_tool,
            "tool_args": action_args,
        })
    elif launch_app_name:
        eff_launch_args: Any = (
            "{file_path}" if launch_args_raw in (None, "", "filepath", "file_path") else launch_args_raw
        )
        primary_steps.append({
            "type": "tool",
            "tool_name": "app_launch",
            "tool_args": {
                "app": launch_app_name,
                "args": eff_launch_args,
            },
        })
    elif move_to_dir:
        primary_steps.append({
            "type": "tool",
            "tool_name": "move_path",
            "tool_args": {
                "source": "{file_path}",
                "destination": move_to_dir,
                "conflict_policy": str(args.get("conflict_policy", "rename") or "rename"),
                "into_directory": True,
            },
        })
    elif existing_task is not None:
        # Preserve existing task's core tool action (e.g., move_path) when wrapping in notify/prompt
        primary_steps = _extract_primary_tool_steps_from_task(existing_task)

    on_no_tool: str = str(args.get("on_no_tool") or "").strip()
    on_no_args: Dict[str, Any] = _parse_json_object_arg(args.get("on_no_args"))
    on_no_steps: List[Dict[str, Any]] = (
        [{"type": "tool", "tool_name": on_no_tool, "tool_args": on_no_args}] if on_no_tool else []
    )

    on_custom_tool: str = str(args.get("on_custom_tool") or "").strip()
    on_custom_args: Dict[str, Any] = _parse_json_object_arg(args.get("on_custom_args"))
    on_custom_steps: List[Dict[str, Any]] = (
        [{"type": "tool", "tool_name": on_custom_tool, "tool_args": on_custom_args}] if on_custom_tool else []
    )

    prompt_question: str = str(args.get("prompt_question") or "").strip()
    notify_title: str = str(args.get("notify_title") or "").strip()
    notify_message: str = str(args.get("notify_message") or "").strip()

    next_steps: List[Dict[str, Any]] = list(primary_steps)
    if prompt_question:
        raw_opts: Any = args.get("prompt_options")
        if isinstance(raw_opts, list) and raw_opts:
            opts_list: List[str] = [str(o).strip() for o in raw_opts if str(o).strip()]
        elif isinstance(raw_opts, str) and raw_opts.strip():
            opts_list = [o.strip() for o in raw_opts.split(",") if o.strip()]
        else:
            opts_list = ["yes", "no"]

        var_name: str = str(args.get("custom_var_name") or args.get("var_name") or "custom_var").strip() or "custom_var"
        raw_on_blank: Any = args.get("on_blank")
        on_blank_val: Optional[str] = str(raw_on_blank).strip().lower() if raw_on_blank not in (None, "") else None

        prompt_step: Dict[str, Any] = {
            "type": "prompt",
            "question": prompt_question,
            "options": opts_list,
            "placeholder": str(args.get("prompt_placeholder") or ""),
            "var_name": var_name,
            "show_all_on_empty": True,
            "allow_custom": bool(on_custom_steps) or _coerce_bool(args.get("allow_custom", True), default=True),
            "cases": {
                "yes": primary_steps,
                "no": on_no_steps,
            },
            "on_custom": on_custom_steps,
            "on_dismiss": [],
        }
        if on_blank_val is not None:
            prompt_step["on_blank"] = on_blank_val
        next_steps = [prompt_step]

    if notify_message or notify_title:
        click_required: bool = _coerce_bool(
            args.get("notify_click_required", bool(next_steps)),
            default=bool(next_steps),
        )
        try:
            notify_dur: int = max(5000, min(60000, int(args.get("notify_duration_ms", 15000) or 15000)))
        except Exception:
            notify_dur = 15000
        fallback_title: str = (
            str(args.get("name") or "").strip()
            or (str(existing_task.get("name", "")).strip() if isinstance(existing_task, dict) else "")
            or "File Detected"
        )
        eff_title: str = notify_title or fallback_title
        eff_msg: str = notify_message or f"Detected {{file_name}} in {{watch_dir}}"
        if click_required and next_steps:
            steps_list: List[Dict[str, Any]] = [
                {
                    "type": "notify",
                    "title": eff_title,
                    "message": eff_msg,
                    "level": str(args.get("notify_level", "notify") or "notify"),
                    "duration_ms": notify_dur,
                    "on_click": next_steps,
                    "on_dismiss": [],
                }
            ]
        else:
            steps_list = [
                {
                    "type": "notify",
                    "title": eff_title,
                    "message": eff_msg,
                    "level": str(args.get("notify_level", "notify") or "notify"),
                    "duration_ms": notify_dur,
                    "on_click": [],
                    "on_dismiss": [],
                }
            ] + next_steps
        return {"mode": "flow", "steps": steps_list}

    if prompt_question:
        return {"mode": "flow", "steps": next_steps}

    if primary_steps:
        return {
            "mode": "direct",
            "direct_actions": [
                {"tool_name": st["tool_name"], "tool_args": st.get("tool_args", {})}
                for st in primary_steps
            ],
        }

    return None


def _build_folder_watch_task_from_flat_args(args: Dict[str, Any]) -> Dict[str, Any]:
    # Deterministically builds a lightweight OS-event folder watchdog task (direct or flow) from flat LLM args
    watch_path: str = str(
        args.get("watch_path")
        or args.get("folder")
        or args.get("path")
        or args.get("directory")
        or ""
    ).strip()
    if not watch_path:
        return {"status": "error", "message": "Missing required 'watch_path' folder path."}

    raw_exts: Any = (
        args.get("extensions")
        if "extensions" in args
        else (
            args.get("extension")
            if "extension" in args
            else (args.get("ext") if "ext" in args else args.get("file_extension", []))
        )
    )
    norm_exts: List[str] = _normalize_watch_extensions(raw_exts)
    pattern_str: str = str(args.get("pattern", "") or "").strip()
    new_only: bool = _coerce_bool(args.get("new_only", True), default=True)
    recursive: bool = _coerce_bool(args.get("recursive", False), default=False)
    process_existing: bool = _coerce_bool(args.get("process_existing", False), default=False)
    if process_existing:
        new_only = False
    try:
        debounce_ms: int = max(100, min(30000, int(args.get("debounce_ms", 600) or 600)))
    except Exception:
        debounce_ms = 600

    schedule: Dict[str, Any] = {
        "type": "watch",
        "watch": {
            "path": watch_path,
            "extensions": norm_exts,
            "pattern": pattern_str,
            "new_only": new_only,
            "events": ["created"] if new_only else list(args.get("events") or ["created"]),
            "recursive": recursive,
            "process_existing": process_existing,
            "debounce_ms": debounce_ms,
            "ignore_temp": True,
        },
    }

    process: Optional[Dict[str, Any]] = _build_process_from_flat_args(args, existing_task=None)
    if process is None:
        return {
            "status": "error",
            "message": "Specify at least one action: notify_message, prompt_question, launch_app, move_to, or action_tool.",
        }

    default_name: str = f"Watch {Path(watch_path).name or watch_path}"
    if norm_exts:
        default_name = f"Watch {Path(watch_path).name or watch_path} ({', '.join(norm_exts)})"
    task_name: str = str(args.get("name") or default_name).strip() or default_name

    return task_engine.create_task(
        name=task_name,
        schedule=schedule,
        process=process,
        auto_disable_on_fire=_coerce_bool(args.get("auto_disable_on_fire", False), default=False),
    )


def execute_task_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    # Dispatches core LLM task management tools
    args: Dict[str, Any] = arguments or {}
    if tool_name == "create_folder_watch_task":
        return _build_folder_watch_task_from_flat_args(args)
    if tool_name == "create_task":
        sched_obj: Dict[str, Any] = _parse_json_object_arg(args.get("schedule"))
        proc_obj: Dict[str, Any] = _parse_json_object_arg(args.get("process"))
        cond_obj: Dict[str, Any] = _parse_json_object_arg(args.get("condition"))
        fp_obj: Dict[str, Any] = _parse_json_object_arg(args.get("fire_policy"))
        return task_engine.create_task(
            name=str(args.get("name", "Untitled Task")),
            schedule=sched_obj,
            process=proc_obj,
            condition=cond_obj if cond_obj else None,
            fire_policy=fp_obj if fp_obj else None,
            auto_disable_on_fire=_coerce_bool(args.get("auto_disable_on_fire", False), default=False),
        )
    if tool_name == "list_tasks":
        filter_enabled = args.get("filter_enabled", None)
        if isinstance(filter_enabled, str):
            low = filter_enabled.strip().lower()
            filter_enabled = True if low == "true" else (False if low == "false" else None)
        tasks: List[Dict[str, Any]] = task_engine.list_tasks(filter_enabled=filter_enabled)
        return {
            "status": "success",
            "count": len(tasks),
            "tasks": [
                {
                    "id": t["id"],
                    "name": t["name"],
                    "enabled": t["enabled"],
                    "schedule_type": str(t.get("schedule", {}).get("type", "once")),
                    "schedule": describe_schedule(t.get("schedule", {})),
                    "condition": describe_condition(t.get("condition")),
                    "mode": t.get("process", {}).get("mode", "direct"),
                    "next_run": (
                        "Watching (event-driven)"
                        if t.get("enabled") and str(t.get("schedule", {}).get("type", "")).lower() == "watch"
                        else t.get("next_run", "")
                    ),
                    "last_run": t.get("last_run", ""),
                }
                for t in tasks
            ],
        }
    if tool_name == "get_task":
        identifier: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or args.get("name") or "").strip()
        return task_engine.get_task_details(identifier)
    if tool_name in ("update_task", "modify_task"):
        target_ref: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or "").strip()
        updates_dict: Dict[str, Any] = _parse_json_object_arg(args.get("updates"))
        for flat_key in (
            "enabled",
            "auto_disable_on_fire",
            "schedule",
            "watch",
            "condition",
            "clear_condition",
            "fire_policy",
            "process",
        ):
            if flat_key in args and flat_key not in updates_dict:
                updates_dict[flat_key] = args[flat_key]

        for obj_key in ("schedule", "watch", "condition", "fire_policy", "process"):
            if obj_key in updates_dict and isinstance(updates_dict[obj_key], str):
                updates_dict[obj_key] = _parse_json_object_arg(updates_dict[obj_key])

        if "new_name" in args and str(args.get("new_name") or "").strip():
            updates_dict["name"] = str(args["new_name"]).strip()
        elif "name" in args and "name" not in updates_dict:
            if target_ref:
                updates_dict["name"] = args["name"]
            else:
                target_ref = str(args.get("name") or "").strip()

        # Gather flat watch updates (top-level or inside updates)
        flat_watch_patch: Dict[str, Any] = {}
        for wk in _FLAT_WATCH_KEYS:
            val_present: bool = False
            val_item: Any = None
            if wk in args:
                val_present = True
                val_item = args[wk]
            elif wk in updates_dict:
                val_present = True
                val_item = updates_dict.pop(wk)
            if val_present:
                mapped_k: str = "path" if wk == "watch_path" else wk
                flat_watch_patch[mapped_k] = val_item
        if flat_watch_patch:
            base_w_upd: Dict[str, Any] = dict(updates_dict.get("watch") or {}) if isinstance(updates_dict.get("watch"), dict) else {}
            base_w_upd.update(flat_watch_patch)
            updates_dict["watch"] = base_w_upd

        # Gather flat interactive/action flow parameters so modify_task builds nested notify->on_click->prompt->yes deterministically
        flat_flow_args: Dict[str, Any] = {}
        for fk in _FLAT_FLOW_ACTION_KEYS:
            if fk in args:
                flat_flow_args[fk] = args[fk]
            elif fk in updates_dict:
                flat_flow_args[fk] = updates_dict.pop(fk)

        if flat_flow_args:
            existing_task_snap: Optional[Dict[str, Any]] = task_engine.get_task(target_ref)
            built_proc: Optional[Dict[str, Any]] = _build_process_from_flat_args(
                flat_flow_args,
                existing_task=existing_task_snap,
            )
            if built_proc is not None:
                updates_dict["process"] = built_proc

        return task_engine.update_task(task_id=target_ref, updates=updates_dict)
    if tool_name == "delete_task":
        del_ref: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or args.get("name") or "").strip()
        return task_engine.delete_task(task_id=del_ref)
    if tool_name == "toggle_task":
        tog_ref: str = str(args.get("task_id") or args.get("id") or args.get("task_name") or args.get("name") or "").strip()
        en_bool: bool = _coerce_bool(args.get("enabled", True), default=True)
        return task_engine.toggle_task(task_id=tog_ref, enabled=en_bool)
    return {"status": "error", "message": f"Unknown task tool '{tool_name}'."}
