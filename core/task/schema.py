from __future__ import annotations
import calendar
import copy
import json
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from core.logger import logger
from core.task.flow import (
    contains_flow_constructs,
    describe_flow_steps,
    normalize_flow_steps,
)
from core.task.watch import (
    _WATCH_EVENT_ALIASES,
    _WATCH_SCHEDULE_ALIASES,
    _normalize_watch_extensions,
)


# Base Ethorax root directory
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent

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
        cal_raw: Any = sched.get("calendar")
        cal: Dict[str, Any] = (
            cal_raw if isinstance(cal_raw, dict) else {}
        )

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
        cal_raw: Any = sched.get("calendar")
        cal: Dict[str, Any] = cal_raw if isinstance(cal_raw, dict) else {}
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
        watch_cfg_raw: Any = sched.get("watch")
        watch_cfg: Dict[str, Any] = (
            watch_cfg_raw if isinstance(watch_cfg_raw, dict) else {}
        )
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
    if sched_type == "file":
        file_watch_raw: Any = sched.get("file_watch")
        file_watch_cfg: Dict[str, Any] = (
            file_watch_raw if isinstance(file_watch_raw, dict) else {}
        )
        file_path: str = str(
            file_watch_cfg.get("path", "") or "unset"
        ).strip()
        file_events: List[str] = list(
            file_watch_cfg.get("events") or ["created", "modified"]
        )
        event_label: str = ", ".join(file_events)
        existing_label: str = (
            ", process existing once"
            if file_watch_cfg.get("process_existing")
            else ""
        )
        return (
            f"File Watch {file_path} "
            f"({event_label}{existing_label})"
        )

    if sched_type == "process":
        process_raw: Any = sched.get("process")
        process_cfg: Dict[str, Any] = (
            process_raw if isinstance(process_raw, dict) else {}
        )
        match_parts: List[str] = []

        process_name: str = str(
            process_cfg.get("process_name", "") or ""
        ).strip()
        exe_contains: str = str(
            process_cfg.get("exe_contains", "") or ""
        ).strip()
        folder_path: str = str(
            process_cfg.get("folder_path", "") or ""
        ).strip()

        if process_name:
            match_parts.append(f"name: {process_name}")
        if exe_contains:
            match_parts.append(f"executable contains: {exe_contains}")
        if folder_path:
            match_parts.append(f"folder: {folder_path}")

        if not match_parts:
            match_parts.append("no matching criteria")

        startup_tag: str = (
            "including existing processes"
            if process_cfg.get("process_existing")
            else "new processes only"
        )
        return f"Process trigger: {', '.join(match_parts)} ({startup_tag})"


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
    # Formats normalized multi-condition data.
    if not isinstance(condition, dict):
        return "None"

    raw_items: Any = condition.get("items")
    if not isinstance(raw_items, list):
        return "None"

    descriptions: List[str] = []

    for item in raw_items:
        if not isinstance(item, dict) or not item.get("enabled", True):
            continue

        item_type: str = str(item.get("type", "tool")).strip().lower()
        op: str = str(item.get("operator", "==")).strip()
        target: str = str(item.get("target_value", ""))

        if item_type == "tool":
            tool_name: str = str(item.get("tool_name", "")).strip()
            extract_path: str = str(
                item.get("extract_path", "") or ""
            ).strip()
            if not tool_name:
                continue
            lhs: str = (
                f"{tool_name}.{extract_path}"
                if extract_path else tool_name
            )
            descriptions.append(f"{lhs} {op} {target}")

        elif item_type == "user_idle":
            descriptions.append(f"User idle {op} {target}s")

        elif item_type == "process_cpu":
            descriptions.append(f"Process CPU {op} {target}%")

        elif item_type == "process_no_network":
            descriptions.append(f"Process has no network for {op} {target}s")

    if not descriptions:
        return "None"

    if len(descriptions) == 1:
        return descriptions[0]

    joiner: str = str(condition.get("operator", "AND")).strip().upper()
    if joiner not in ("AND", "OR"):
        joiner = "AND"

    return f" {joiner} ".join(descriptions)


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
                elif sk == "process" and isinstance(sv, dict):
                    base_process_trigger: Dict[str, Any] = dict(
                        base_sched.get("process") or {}
                    )
                    base_process_trigger.update(sv)
                    base_sched["process"] = base_process_trigger
                elif sk == "file_watch" and isinstance(sv, dict):
                    base_file_watch: Dict[str, Any] = dict(
                        base_sched.get("file_watch") or {}
                    )
                    base_file_watch.update(sv)
                    base_sched["file_watch"] = base_file_watch

                else:
                    base_sched[sk] = sv
        if raw_watch_shorthand is not None:
            base_sched["watch"] = _merge_watch_dict(base_sched.get("watch") or {}, raw_watch_shorthand)
            if "type" not in (raw_sched_patch or {}):
                base_sched["type"] = "watch"
        merged["schedule"] = base_sched

    # Deep-merge condition metadata; supplied item lists replace the old list.
    if _coerce_bool(patch.get("clear_condition"), default=False):
        merged["condition"] = None
    elif "condition" in patch:
        cond_patch = patch.get("condition")
        if cond_patch is None or (
            isinstance(cond_patch, dict) and not cond_patch
        ):
            merged["condition"] = None
        elif isinstance(cond_patch, dict):
            base_cond: Dict[str, Any] = copy.deepcopy(
                merged.get("condition") or {}
            )

            base_cond.update({
                key: value
                for key, value in cond_patch.items()
                if key != "items"
            })
            if isinstance(cond_patch.get("items"), list):
                base_cond["items"] = copy.deepcopy(cond_patch["items"])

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

    raw_sched_value: Any = raw.get("schedule")
    raw_sched: Dict[str, Any] = (
        raw_sched_value if isinstance(raw_sched_value, dict) else {}
    )

    sched_type: str = str(raw_sched.get("type", "once")).strip().lower()
    if sched_type in _WATCH_SCHEDULE_ALIASES:
        sched_type = "watch"
    elif sched_type not in (
        "once", "interval", "calendar", "watch", "process", "file"
    ):
        sched_type = "once"

    raw_cal_value: Any = raw_sched.get("calendar")
    raw_cal: Dict[str, Any] = (
        raw_cal_value if isinstance(raw_cal_value, dict) else {}
    )

    cal_freq: str = str(raw_cal.get("frequency", "daily")).strip().lower()
    if cal_freq not in ("daily", "weekly", "monthly", "annually"):
        cal_freq = "daily"

    raw_watch_value: Any = raw_sched.get("watch")
    if not isinstance(raw_watch_value, dict):
        raw_watch_value = raw.get("watch")

    raw_watch: Dict[str, Any] = (
        raw_watch_value if isinstance(raw_watch_value, dict) else {}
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

    raw_file_watch_value: Any = raw_sched.get("file_watch")
    if not isinstance(raw_file_watch_value, dict):
        raw_file_watch_value = raw.get("file_watch")

    raw_file_watch: Dict[str, Any] = (
        raw_file_watch_value
        if isinstance(raw_file_watch_value, dict)
        else {}
    )

    file_watch_path: str = str(
        raw_file_watch.get("path")
        or raw_file_watch.get("file_path")
        or ""
    ).strip()

    raw_file_events: Any = raw_file_watch.get(
        "events",
        ["created", "modified"],
    )
    if isinstance(raw_file_events, str):
        raw_file_events = [
            part.strip()
            for part in re.split(r"[,;\s]+", raw_file_events)
            if part.strip()
        ]

    file_event_aliases: Dict[str, str] = {
        "created": "created",
        "create": "created",
        "new": "created",
        "added": "created",
        "modified": "modified",
        "modify": "modified",
        "changed": "modified",
        "change": "modified",
        "updated": "modified",
        "deleted": "deleted",
        "delete": "deleted",
        "removed": "deleted",
        "remove": "deleted",
    }

    file_watch_events: List[str] = []
    if isinstance(raw_file_events, list):
        for raw_event in raw_file_events:
            mapped_event = file_event_aliases.get(
                str(raw_event or "").strip().lower()
            )
            if mapped_event and mapped_event not in file_watch_events:
                file_watch_events.append(mapped_event)

    if not file_watch_events:
        file_watch_events = ["created", "modified"]

    file_watch_process_existing: bool = _coerce_bool(
        raw_file_watch.get("process_existing", False),
        default=False,
    )

    try:
        file_watch_debounce_ms: int = max(
            100,
            min(30000, int(raw_file_watch.get("debounce_ms", 600) or 600)),
        )
    except (TypeError, ValueError, OverflowError):
        file_watch_debounce_ms = 600

    raw_process_trigger_value: Any = raw_sched.get("process")
    raw_process_trigger: Dict[str, Any] = (
        raw_process_trigger_value
        if isinstance(raw_process_trigger_value, dict)
        else {}
    )

    process_trigger: Dict[str, Any] = {
        "process_name": str(
            raw_process_trigger.get("process_name", "") or ""
        ).strip(),
        "exe_contains": str(
            raw_process_trigger.get("exe_contains", "") or ""
        ).strip(),
        "folder_path": str(
            raw_process_trigger.get("folder_path", "") or ""
        ).strip(),
        "process_existing": _coerce_bool(
            raw_process_trigger.get("process_existing", False),
            default=False,
        ),
    }


    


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
        "process": process_trigger,
        "file_watch": {
            "path": file_watch_path,
            "events": file_watch_events,
            "process_existing": file_watch_process_existing,
            "debounce_ms": file_watch_debounce_ms,
        },
    }

    condition: Optional[Dict[str, Any]] = None
    raw_cond_value: Any = raw.get("condition")
    raw_cond: Dict[str, Any] = (
        raw_cond_value if isinstance(raw_cond_value, dict) else {}
    )

    if raw_cond:
        condition_operator: str = str(
            raw_cond.get("operator", "AND")
        ).strip().upper()
        if condition_operator not in ("AND", "OR"):
            condition_operator = "AND"

        raw_condition_items: Any = raw_cond.get("items")
        condition_sources: List[Any] = (
            raw_condition_items
            if isinstance(raw_condition_items, list)
            else []
        )

        normalized_items: List[Dict[str, Any]] = []

        for raw_item in condition_sources:
            if not isinstance(raw_item, dict):
                continue

            item_type: str = str(raw_item.get("type", "")).strip().lower()

            if item_type not in (
                "tool", "user_idle", "process_cpu", "process_no_network"
            ):
                continue

            item_enabled: bool = _coerce_bool(
                raw_item.get("enabled", True), default=True
            )

            item_operator: str = str(
                raw_item.get("operator", ">=")
            ).strip().lower()
            if item_operator not in VALID_OPERATORS:
                item_operator = ">="

            item: Dict[str, Any] = {
                "type": item_type,
                "enabled": item_enabled,
                "operator": item_operator,
                "target_value": str(raw_item.get("target_value", "")),
            }

            if item_type in ("process_cpu", "process_no_network"):
                raw_sample_count = raw_item.get("sample_count", 3)
                try:
                    sample_count = int(raw_sample_count)
                except (TypeError, ValueError, OverflowError):
                    sample_count = 3

                item["sample_count"] = max(1, min(10, sample_count))

            if item_type == "tool":
                tool_name: str = str(
                    raw_item.get("tool_name", "")
                ).strip()
                if not tool_name:
                    continue

                item.update({
                    "tool_name": tool_name,
                    "tool_args": dict(raw_item.get("tool_args", {}))
                    if isinstance(raw_item.get("tool_args"), dict)
                    else {},
                    "extract_path": str(
                        raw_item.get("extract_path", "") or ""
                    ).strip(),
                })

            normalized_items.append(item)

        if normalized_items:
            condition = {
                "operator": condition_operator,
                "items": normalized_items,
            }



    raw_fp_value: Any = raw.get("fire_policy")
    raw_fp: Dict[str, Any] = (
        raw_fp_value if isinstance(raw_fp_value, dict) else {}
    )
    fp_mode: str = str(raw_fp.get("mode", "always")).strip().lower()
    if fp_mode not in ("always", "on_change", "cooldown"):
        fp_mode = "always"
    fire_policy: Dict[str, Any] = {
        "mode": fp_mode,
        "cooldown_sec": max(1, int(raw_fp.get("cooldown_sec", 1800) or 1800)),
    }

    raw_proc_value: Any = raw.get("process")
    raw_proc: Dict[str, Any] = (
        raw_proc_value if isinstance(raw_proc_value, dict) else {}
    )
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
