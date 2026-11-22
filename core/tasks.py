from __future__ import annotations
import calendar
import copy
import json
import re
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import QCoreApplication, QObject, QRunnable, QThread, QThreadPool, QTimer, Signal
from core.logger import logger
from core.settings import get_configured_slm_model, get_ollama_base_url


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
    return "Custom schedule"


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


def _normalize_task_payload(raw: Dict[str, Any], existing_id: Optional[str] = None) -> Dict[str, Any]:
    # Sanitizes and normalizes a task dictionary to the strict Ethorax task schema
    task_id: str = str(existing_id or raw.get("id") or f"task_{uuid.uuid4().hex[:8]}").strip()
    name: str = str(raw.get("name", "Untitled Task")).strip() or "Untitled Task"
    enabled: bool = bool(raw.get("enabled", True))
    auto_disable: bool = bool(raw.get("auto_disable_on_fire", False))

    raw_sched: Dict[str, Any] = raw.get("schedule") if isinstance(raw.get("schedule"), dict) else {}
    sched_type: str = str(raw_sched.get("type", "once")).strip().lower()
    if sched_type not in ("once", "interval", "calendar"):
        sched_type = "once"

    raw_cal: Dict[str, Any] = (
        raw_sched.get("calendar") if isinstance(raw_sched.get("calendar"), dict) else {}
    )
    cal_freq: str = str(raw_cal.get("frequency", "daily")).strip().lower()
    if cal_freq not in ("daily", "weekly", "monthly", "annually"):
        cal_freq = "daily"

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
    if proc_mode not in ("direct", "slm"):
        proc_mode = "direct"

    direct_actions: List[Dict[str, Any]] = []
    if isinstance(raw_proc.get("direct_actions"), list):
        for act in raw_proc.get("direct_actions", []):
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
        # Marshal UI-bound tools onto the Qt main thread cleanly
        done_evt = threading.Event()
        box: Dict[str, Any] = {"result": None, "error": None}

        def _invoke_ui() -> None:
            try:
                box["result"] = tool_extractor.execute_tool(clean_name, tool_args)
            except Exception as exc:
                box["error"] = str(exc)
            finally:
                done_evt.set()

        QTimer.singleShot(0, _invoke_ui)
        if not done_evt.wait(timeout=30.0):
            return {"status": "error", "message": f"UI tool '{clean_name}' timed out."}
        if box["error"] is not None:
            return {"status": "error", "message": str(box["error"])}
        return box["result"]

    return tool_extractor.execute_tool(clean_name, tool_args)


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

    all_tools: List[Dict[str, Any]] = tool_extractor.get_all_tools()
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
        self._running: bool = False

    def start(self) -> None:
        # Loads tasks, guarantees the built-in memory optimizer task, handles missed runs, and arms single timer
        TASKS_DIR.mkdir(parents=True, exist_ok=True)
        self._load_all_tasks_from_disk()
        self._ensure_default_memory_optimization_task()
        self._running = True

        now: datetime = _now_dt()
        catchup_ids: List[str] = []

        with self._lock:
            for task_id, task in self._tasks.items():
                if not task.get("enabled", True):
                    continue
                sched: Dict[str, Any] = task.get("schedule", {})
                sched_type: str = str(sched.get("type", "once")).lower()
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
        logger.info(
            f"[TaskEngine] Started with {len(self._tasks)} task(s) loaded (single-timer 0% idle CPU)."
        )

    def stop(self) -> None:
        # Cleanly halts the single-shot scheduler timer on app shutdown
        self._running = False
        try:
            self._timer.stop()
        except Exception as exc:
            logger.debug(f"[TaskEngine] Timer stop notice: {exc}")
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
        app = QCoreApplication.instance()
        if app is not None and QThread.currentThread() != app.thread():
            QTimer.singleShot(0, self._arm_next_timer)
            return
        self._arm_next_timer()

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

            if proc_mode == "direct":
                action_results: List[Dict[str, Any]] = []
                for act in list(process.get("direct_actions", [])):
                    t_name: str = str(act.get("tool_name", "")).strip()
                    t_args: Dict[str, Any] = dict(act.get("tool_args", {}))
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

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            task = self._tasks.get(str(task_id or "").strip())
            return copy.deepcopy(task) if task is not None else None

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
        next_dt: Optional[datetime] = (
            compute_next_run(task_payload["schedule"], now=_now_dt(), after_fire=False)
            if task_payload["enabled"]
            else None
        )
        task_payload["next_run"] = _format_dt(next_dt)

        with self._lock:
            _atomic_write_json(self._task_path(task_payload["id"]), task_payload)
            self._tasks[task_payload["id"]] = task_payload

        logger.info(
            f"[TaskEngine] Created task '{task_payload['name']}' ({task_payload['id']}), "
            f"next_run={task_payload['next_run'] or 'none'}."
        )
        self.tasks_changed.emit()
        self._arm_next_timer_threadsafe()
        return {
            "status": "success",
            "task": copy.deepcopy(task_payload),
        }

    def update_task(self, task_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
        # Applies partial or full updates to an existing task and re-arms the single timer
        clean_id: str = str(task_id or "").strip()
        if not clean_id:
            return {"status": "error", "message": "task_id is required."}

        with self._lock:
            existing: Optional[Dict[str, Any]] = self._tasks.get(clean_id)
            if existing is None:
                return {"status": "error", "message": f"Task '{clean_id}' not found."}

            merged: Dict[str, Any] = copy.deepcopy(existing)
            for key in (
                "name",
                "enabled",
                "auto_disable_on_fire",
                "schedule",
                "condition",
                "fire_policy",
                "process",
            ):
                if key in (updates or {}):
                    merged[key] = updates[key]

            normalized: Dict[str, Any] = _normalize_task_payload(merged, existing_id=clean_id)
            if normalized["enabled"]:
                next_dt: Optional[datetime] = compute_next_run(
                    normalized["schedule"],
                    now=_now_dt(),
                    after_fire=False,
                )
                normalized["next_run"] = _format_dt(next_dt)
            else:
                normalized["next_run"] = ""

            _atomic_write_json(self._task_path(clean_id), normalized)
            self._tasks[clean_id] = normalized
            # Reset transient rising-edge state when schedule/condition updates
            self._runtime_state.pop(clean_id, None)

        logger.info(f"[TaskEngine] Updated task '{normalized['name']}' ({clean_id}).")
        self.tasks_changed.emit()
        self._arm_next_timer_threadsafe()
        return {
            "status": "success",
            "task": copy.deepcopy(normalized),
        }

    def toggle_task(self, task_id: str, enabled: bool) -> Dict[str, Any]:
        # Enables or disables a task and recalculates its next_run timestamp
        return self.update_task(task_id, {"enabled": bool(enabled)})

    def delete_task(self, task_id: str) -> Dict[str, Any]:
        # Deletes a task file from disk, clears RAM runtime state, and re-arms the single timer
        clean_id: str = str(task_id or "").strip()
        if not clean_id:
            return {"status": "error", "message": "task_id is required."}

        with self._lock:
            if clean_id not in self._tasks and not self._task_path(clean_id).is_file():
                return {"status": "error", "message": f"Task '{clean_id}' not found."}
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
        return {
            "status": "success",
            "deleted_id": clean_id,
        }

    def run_task_now(self, task_id: str) -> Dict[str, Any]:
        # Immediately executes a task's process in a background QThreadPool worker (used by Settings 'Run Now')
        clean_id: str = str(task_id or "").strip()
        with self._lock:
            if clean_id not in self._tasks:
                return {"status": "error", "message": f"Task '{clean_id}' not found."}
        started: bool = self._dispatch_task_worker(clean_id, bypass_condition=True)
        if not started:
            return {"status": "warning", "message": "Task is already running."}
        return {"status": "success", "message": f"Triggered task '{clean_id}' in background worker."}


# Global singleton instance shared across app startup, Settings UI, Memory Engine, and LLM tools
task_engine: TaskEngine = TaskEngine()


def execute_task_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    # Dispatches core LLM task management tools
    args: Dict[str, Any] = arguments or {}
    if tool_name == "create_task":
        return task_engine.create_task(
            name=str(args.get("name", "Untitled Task")),
            schedule=args.get("schedule") if isinstance(args.get("schedule"), dict) else {},
            process=args.get("process") if isinstance(args.get("process"), dict) else {},
            condition=args.get("condition") if isinstance(args.get("condition"), dict) else None,
            fire_policy=args.get("fire_policy") if isinstance(args.get("fire_policy"), dict) else None,
            auto_disable_on_fire=bool(args.get("auto_disable_on_fire", False)),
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
                    "schedule": describe_schedule(t.get("schedule", {})),
                    "condition": describe_condition(t.get("condition")),
                    "mode": t.get("process", {}).get("mode", "direct"),
                    "next_run": t.get("next_run", ""),
                    "last_run": t.get("last_run", ""),
                }
                for t in tasks
            ],
        }
    if tool_name == "update_task":
        return task_engine.update_task(
            task_id=str(args.get("task_id", "")),
            updates=args.get("updates") if isinstance(args.get("updates"), dict) else {},
        )
    if tool_name == "delete_task":
        return task_engine.delete_task(task_id=str(args.get("task_id", "")))
    if tool_name == "toggle_task":
        raw_en = args.get("enabled", True)
        en_bool: bool = (
            raw_en
            if isinstance(raw_en, bool)
            else str(raw_en).strip().lower() in ("true", "1", "yes", "on")
        )
        return task_engine.toggle_task(task_id=str(args.get("task_id", "")), enabled=en_bool)
    return {"status": "error", "message": f"Unknown task tool '{tool_name}'."}
