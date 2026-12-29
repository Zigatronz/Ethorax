from __future__ import annotations
import copy
import json
import os
import re
import threading
import time
import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import (
    QFileSystemWatcher,
    QObject,
    QThreadPool,
    QTimer,
    Signal,
)
from core.logger import logger
from core.task.executor import (
    _TaskExecutionRunnable,
    _FileWatchTaskRunnable,
    _WatchTaskRunnable,
    _execute_tool_safely,
    _run_on_main_thread,
    _run_slm_agentic_process,
)
from core.task.flow import (
    execute_flow_steps,
    render_flow_template,
)
from core.task.schema import (
    DEFAULT_MEMORY_OPT_TASK_ID,
    MAX_QTIMER_MS,
    MISSED_GRACE_WINDOW_SEC,
    TASKS_DIR,
    _WATCH_SCHEDULE_ALIASES,
    _atomic_write_json,
    _coerce_bool,
    _format_dt,
    _merge_task_updates,
    _normalize_task_payload,
    _now_dt,
    _parse_dt,
    compute_next_run,
    describe_condition,
    describe_process,
    describe_schedule,
    evaluate_operator,
    extract_value_by_path,
)
from core.task.process_trigger import ProcessTriggerProvider
from core.tools.process_tools import (
    TERMINATING_LOCK,
    TERMINATING_PIDS,
    _import_psutil,
    _is_protected_process,
)
from core.services.suspended_process_service import load_process_guard_state
from core.task.watch import (
    _ATOMIC_SAVE_GRACE_SEC,
    _extract_task_move_destinations,
    _file_matches_watch_filter,
    _render_template_value,
    _render_watch_action_args,
    _resolve_watch_path,
    _scan_watch_dir_snapshot,
)



def _validate_task_schedule(schedule: Any) -> Optional[str]:
    """Reject malformed or unsupported task schedule definitions."""
    if not isinstance(schedule, dict):
        return "Task schedule must be a dictionary."

    raw_type = schedule.get("type", "once")

    if not isinstance(raw_type, str):
        return "Task schedule type must be a string."

    schedule_type = raw_type.strip().lower()

    if not schedule_type:
        return "Task schedule type cannot be empty."

    if schedule_type in _WATCH_SCHEDULE_ALIASES:
        return None

    supported_types = {
        "once",
        "interval",
        "calendar",
        "watch",
        "process",
        "file",
    }

    if schedule_type not in supported_types:
        return (
            f"Unsupported task schedule type: '{schedule_type}'. "
            f"Supported types: {', '.join(sorted(supported_types))}."
        )

    return None


class TaskEngine(QObject):
    # Emitted when a task successfully fires its process payload (task_id, outcome_dict)
    task_fired: Signal = Signal(str, dict)

    # Emitted whenever tasks are created, modified, toggled, deleted, or fired
    tasks_changed: Signal = Signal()

    # Emitted when a task evaluation or execution encounters an error (task_id, error_msg)
    task_error: Signal = Signal(str, str)

    # Process-trigger events; Stage 4 connects the dispatcher.
    process_triggered: Signal = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        self._lock: threading.RLock = threading.RLock()
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._runtime_state: Dict[str, Dict[str, Any]] = {}
        self._process_condition_state: Dict[
            Tuple[str, int, float, int], Dict[str, Any]
        ] = {}
        self._process_event_fire_state: Dict[
            Tuple[str, int, float], Dict[str, Any]
        ] = {}
        self._process_event_inflight: Set[Tuple[str, int, float]] = set()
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

        # File Watch state is intentionally separate from Folder Watch state.
        self._file_watch_dir_to_tasks: Dict[str, Set[str]] = {}
        self._task_file_watch_dirs: Dict[str, Set[str]] = {}
        self._task_file_watch_paths: Dict[str, str] = {}
        self._file_watch_snapshots: Dict[str, Optional[Tuple[int, int, int]]] = {}
        self._file_watch_debounce_timers: Dict[str, QTimer] = {}
        self._file_watch_pending_events: Dict[str, List[Tuple[str, bool]]] = {}
        self._file_watch_retry_counts: Dict[Tuple[str, str], int] = {}
        self._file_watch_retry_waiting: Set[str] = set()
        self._task_file_watch_process_existing: Dict[str, bool] = {}
        self._running: bool = False
        self._process_trigger_provider = ProcessTriggerProvider(
            self.process_triggered.emit
        )
        self.process_triggered.connect(self._on_process_triggered)

    def start(self) -> None:
        # Load persisted tasks before scheduler catch-up and service startup.
        self._load_all_tasks_from_disk()
        self._running = True

        if self._fs_watcher is None:
            self._fs_watcher = QFileSystemWatcher(self)
            self._fs_watcher.directoryChanged.connect(self._on_watch_directory_changed)
            self._fs_watcher.fileChanged.connect(self._on_watch_file_changed)

        now: datetime = _now_dt()
        catchup_ids: List[str] = []

        with self._lock:
            for task_id, task in self._tasks.items():
                if not task.get("enabled", True):
                    continue
                sched: Dict[str, Any] = task.get("schedule", {})
                sched_type: str = str(sched.get("type", "once")).lower()
                if sched_type in ("watch", "process", "file"):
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

        try:
            from core.services.suspended_process_service import (
                start_suspended_process_recovery,
            )

            start_suspended_process_recovery()
        except Exception as exc:
            logger.exception(
                f"[TaskEngine] Suspended-process recovery startup failed: {exc}"
            )

        self._process_trigger_provider.start(self.list_tasks())
        logger.info(
            f"[TaskEngine] Started with {len(self._tasks)} task(s) loaded (single-timer + OS event watcher, 0% idle CPU)."
        )

    def stop(self, timeout_ms: Optional[int] = None) -> None:
        # Stop scheduling and share one deadline across owned workers.
        deadline: Optional[float] = None

        if timeout_ms is not None:
            deadline = (
                time.monotonic()
                + max(0, int(timeout_ms)) / 1000.0
            )

        def remaining_timeout() -> Optional[float]:
            if deadline is None:
                return None
            return max(0.0, deadline - time.monotonic())

        self._running = False

        process_timeout = remaining_timeout()
        self._process_trigger_provider.stop(timeout=process_timeout)

        try:
            from core.services.suspended_process_service import (
                stop_suspended_process_recovery,
            )

            recovery_timeout = remaining_timeout()
            if recovery_timeout is None:
                recovery_timeout = 2.0

            stop_suspended_process_recovery(
                timeout=recovery_timeout
            )
        except Exception as exc:
            logger.exception(
                f"[TaskEngine] Suspended-process recovery shutdown failed: {exc}"
            )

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

        for tmr in list(self._file_watch_debounce_timers.values()):
            try:
                tmr.stop()
                tmr.deleteLater()
            except Exception:
                pass
        self._file_watch_debounce_timers.clear()
        self._file_watch_pending_events.clear()

        if self._fs_watcher is not None:
            try:
                existing_dirs: List[str] = self._fs_watcher.directories()
                existing_files: List[str] = self._fs_watcher.files()
                if existing_dirs:
                    self._fs_watcher.removePaths(existing_dirs)
                if existing_files:
                    self._fs_watcher.removePaths(existing_files)
                self._fs_watcher.deleteLater()
            except Exception as exc:
                logger.debug(f"[TaskEngine] Watcher stop notice: {exc}")
            self._fs_watcher = None

        with self._lock:
            self._watch_dir_to_tasks.clear()
            self._task_watch_dirs.clear()
            self._task_watch_snapshots.clear()
            self._file_watch_dir_to_tasks.clear()
            self._task_file_watch_dirs.clear()
            self._task_file_watch_paths.clear()
            self._file_watch_snapshots.clear()
            self._file_watch_pending_events.clear()
            self._file_watch_retry_counts.clear()
            self._file_watch_retry_waiting.clear()
            self._task_file_watch_process_existing.clear()
            self._watch_pending_recheck.clear()
            self._watch_retry_counts.clear()
            self._task_watch_removed_grace.clear()
            self._process_condition_state.clear()
            self._process_event_fire_state.clear()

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

    def _evaluate_process_condition(
        self,
        item: Dict[str, Any],
        event_ctx: Dict[str, Any],
        task_name: str,
        condition_index: int,
    ) -> bool:
        """Evaluate process-specific and user-idle conditions."""
        item_type = str(item.get("type", "")).strip().lower()
        operator = str(item.get("operator", ">="))
        target = str(item.get("target_value", ""))

        if item_type == "user_idle":
            try:
                from core.tools.process_tools import get_user_idle_seconds

                actual = float(get_user_idle_seconds())
                passed = evaluate_operator(actual, operator, target)
                logger.debug(
                    f"[TaskEngine] User-idle condition for '{task_name}': "
                    f"{actual} {operator} {target} => {passed}"
                )
                return passed
            except Exception as exc:
                logger.warning(
                    f"[TaskEngine] User-idle condition failed for "
                    f"'{task_name}': {exc}"
                )
                return False

        if item_type not in ("process_cpu", "process_no_network"):
            return False

        process_ctx = event_ctx.get("process")
        if not isinstance(process_ctx, dict):
            return False

        raw_pid = process_ctx.get("pid")
        raw_create_time = process_ctx.get("create_time")

        if (
            isinstance(raw_pid, bool)
            or not isinstance(raw_pid, (int, str))
            or isinstance(raw_create_time, bool)
            or not isinstance(raw_create_time, (int, float, str))
        ):
            return False

        try:
            pid = int(raw_pid)
            expected_create_time = float(raw_create_time)
            sample_count = int(item.get("sample_count", 3))
        except (TypeError, ValueError, OverflowError):
            return False

        if pid <= 0 or expected_create_time <= 0:
            return False

        sample_count = max(1, min(10, sample_count))

        task_id = str(event_ctx.get("task_id", ""))
        state_key = (
            task_id,
            pid,
            expected_create_time,
            condition_index,
        )

        try:
            from core.tools.process_tools import _import_psutil

            psutil = _import_psutil()
            if psutil is None:
                return False

            proc = psutil.Process(pid)
            actual_create_time = float(proc.create_time())

            if abs(actual_create_time - expected_create_time) > 1.0:
                with self._lock:
                    self._process_condition_state.pop(state_key, None)
                return False

            if item_type == "process_cpu":
                # Store CPU-time baselines in engine state because each
                # worker creates a fresh psutil.Process instance.
                cpu_times = proc.cpu_times()
                current_cpu_total = (
                    float(cpu_times.user) + float(cpu_times.system)
                )
                current_sample_time = time.monotonic()

                with self._lock:
                    state = self._process_condition_state.setdefault(
                        state_key, {}
                    )

                    previous_total = state.get("cpu_previous_total")
                    previous_time = state.get("cpu_previous_monotonic")

                    state["cpu_previous_total"] = current_cpu_total
                    state["cpu_previous_monotonic"] = current_sample_time

                    if previous_total is None or previous_time is None:
                        state["cpu_samples"] = []
                        return False

                    elapsed = current_sample_time - float(previous_time)
                    cpu_delta = current_cpu_total - float(previous_total)

                    if elapsed <= 0 or cpu_delta < 0:
                        state["cpu_samples"] = []
                        return False

                    actual_cpu = (cpu_delta / elapsed) * 100.0

                    samples = state.setdefault("cpu_samples", [])
                    samples.append(actual_cpu)

                    if len(samples) > sample_count:
                        del samples[:-sample_count]

                    if len(samples) < sample_count:
                        return False

                    average_cpu = sum(samples) / len(samples)

                passed = evaluate_operator(
                    average_cpu, operator, target
                )

                logger.debug(
                    f"[TaskEngine] Process CPU condition for "
                    f"'{task_name}' (PID {pid}): "
                    f"average={average_cpu:.2f}% "
                    f"over {sample_count} measured intervals; "
                    f"{operator} {target} => {passed}"
                )
                return passed

            # A failed connection query must never count as a no-network
            # sample. It also breaks the consecutive-sample sequence.
            try:
                connections = proc.net_connections(kind="inet")
            except Exception:
                try:
                    connections = proc.connections(kind="inet")
                except Exception as exc:
                    with self._lock:
                        state = self._process_condition_state.get(state_key)
                        if state is not None:
                            state.pop("no_network_since", None)
                            state["no_network_samples"] = 0

                    logger.debug(
                        f"[TaskEngine] Cannot inspect network connections "
                        f"for PID {pid}: {exc}"
                    )
                    return False

            has_network = False
            for connection in connections:
                remote = getattr(connection, "raddr", None)
                if not remote:
                    continue

                remote_ip = str(
                    getattr(remote, "ip", "") or
                    (
                        remote[0]
                        if isinstance(remote, tuple) and remote
                        else ""
                    )
                ).strip()

                if remote_ip and remote_ip not in (
                    "127.0.0.1", "::1", "0.0.0.0", "::"
                ):
                    has_network = True
                    break

            now = time.monotonic()

            with self._lock:
                state = self._process_condition_state.setdefault(
                    state_key, {}
                )

                if has_network:
                    state.pop("no_network_since", None)
                    state["no_network_samples"] = 0
                    return False

                since = state.get("no_network_since")
                if since is None:
                    state["no_network_since"] = now
                    elapsed = 0.0
                else:
                    elapsed = max(0.0, now - float(since))

                consecutive_samples = int(
                    state.get("no_network_samples", 0)
                ) + 1
                state["no_network_samples"] = consecutive_samples

            passed = (
                consecutive_samples >= sample_count
                and evaluate_operator(elapsed, operator, target)
            )

            logger.debug(
                f"[TaskEngine] Process no-network condition for "
                f"'{task_name}' (PID {pid}): "
                f"{elapsed:.1f}s, "
                f"{consecutive_samples}/{sample_count} samples; "
                f"{operator} {target}s => {passed}"
            )
            return passed

        except Exception as exc:
            # A failed observation breaks the consecutive sample sequence.
            with self._lock:
                state = self._process_condition_state.get(state_key)
                if state is not None:
                    if item_type == "process_cpu":
                        state.pop("cpu_previous_total", None)
                        state.pop("cpu_previous_monotonic", None)
                        state["cpu_samples"] = []
                    elif item_type == "process_no_network":
                        state.pop("no_network_since", None)
                        state["no_network_samples"] = 0

            logger.debug(
                f"[TaskEngine] Process condition '{item_type}' failed "
                f"for '{task_name}' (PID {pid}): {exc}"
            )
            return False
    def _evaluate_task_conditions(
        self,
        condition: Optional[Dict[str, Any]],
        event_ctx: Dict[str, Any],
        arg_renderer: Callable[[Any, Dict[str, Any]], Any],
        task_name: str,
    ) -> Optional[bool]:
        """Evaluate normalized multi-item task conditions.

        None means that no enabled conditions exist. Unsupported enabled
        condition types fail closed until their evaluators are implemented.
        """
        if not isinstance(condition, dict):
            return None

        items_raw = condition.get("items")
        items = items_raw if isinstance(items_raw, list) else []

        enabled_items = [
            item for item in items
            if isinstance(item, dict) and bool(item.get("enabled", True))
        ]
        if not enabled_items:
            return None

        results: List[bool] = []
        for item_index, item in enumerate(enabled_items):
            item_type = str(item.get("type", "tool")).strip().lower()

            if item_type in (
                "user_idle",
                "process_cpu",
                "process_no_network",
            ):
                results.append(
                    self._evaluate_process_condition(
                        item,
                        event_ctx,
                        task_name,
                        item_index,
                    )
                )
                continue

            if item_type != "tool":
                logger.warning(
                    f"[TaskEngine] Unsupported condition type '{item_type}' "
                    f"for task '{task_name}'. Condition fails closed."
                )
                results.append(False)
                continue

            tool_name = str(item.get("tool_name", "")).strip()
            if not tool_name:
                results.append(False)
                continue

            tool_args = arg_renderer(
                dict(item.get("tool_args") or {}),
                event_ctx,
            )
            if not isinstance(tool_args, dict):
                results.append(False)
                continue

            result = _execute_tool_safely(tool_name, tool_args)
            actual = extract_value_by_path(
                result,
                str(item.get("extract_path", "") or ""),
            )
            operator = str(item.get("operator", "=="))
            target = str(item.get("target_value", ""))
            passed = evaluate_operator(actual, operator, target)
            results.append(passed)

            logger.debug(
                f"[TaskEngine] Condition for '{task_name}': {tool_name} -> "
                f"actual={actual!r} {operator} {target!r} => {passed}"
            )

        # Legacy Process Guard semantics reset the continuous no-network
        # interval whenever its idle prerequisite is not satisfied.
        idle_failed = any(
            str(item.get("type", "")).strip().lower() == "user_idle"
            and not results[index]
            for index, item in enumerate(enabled_items)
        )
        has_network_condition = any(
            str(item.get("type", "")).strip().lower()
            == "process_no_network"
            for item in enabled_items
        )

        if idle_failed and has_network_condition:
            identity = self._get_process_event_identity(event_ctx)
            task_id = str(event_ctx.get("task_id", "")).strip()

            if identity is not None and task_id:
                pid, create_time = identity

                for item_index, item in enumerate(enabled_items):
                    if (
                        str(item.get("type", "")).strip().lower()
                        == "process_no_network"
                    ):
                        state_key = (
                            task_id,
                            pid,
                            create_time,
                            item_index,
                        )
                        state = self._process_condition_state.get(
                            state_key
                        )
                        if state is not None:
                            state.pop("no_network_since", None)
                            state["no_network_samples"] = 0

        global_operator = str(condition.get("operator", "AND")).upper()
        if global_operator == "OR":
            return any(results)
        return all(results)

    def _get_process_event_identity(
        self,
        event_ctx: Dict[str, Any],
    ) -> Optional[Tuple[int, float]]:
        process_ctx = event_ctx.get("process")
        if not isinstance(process_ctx, dict):
            return None

        raw_pid = process_ctx.get("pid")
        raw_create_time = process_ctx.get("create_time")

        if (
            isinstance(raw_pid, bool)
            or not isinstance(raw_pid, (int, str))
            or isinstance(raw_create_time, bool)
            or not isinstance(raw_create_time, (int, float, str))
        ):
            return None

        try:
            pid = int(raw_pid)
            create_time = float(raw_create_time)
        except (TypeError, ValueError, OverflowError):
            return None

        if (
            pid <= 0
            or not math.isfinite(create_time)
            or create_time <= 0
        ):
            return None

        return pid, create_time

    def _should_fire_task(
        self,
        task_id: str,
        task_name: str,
        cond_passed: bool,
        fp_mode: str,
        cooldown_sec: int,
        event_identity: Optional[Tuple[int, float]] = None,
    ) -> bool:
        """Apply task fire policy, including one-shot process identity state."""
        if event_identity is None:
            return cond_passed

        pid, create_time = event_identity
        state_key = (task_id, pid, create_time)
        now = time.monotonic()

        with self._lock:
            state = self._process_event_fire_state.setdefault(
                state_key,
                {
                    "last_condition": False,
                    "last_fired_ts": 0.0,
                    "has_fired": False,
                },
            )

            if fp_mode == "always":
                if not cond_passed:
                    state["last_condition"] = False
                    return False

                if bool(state.get("has_fired", False)):
                    return False

                state["has_fired"] = True
                state["last_condition"] = True
                state["last_fired_ts"] = now
                return True

            if fp_mode == "on_change":
                previous = bool(state.get("last_condition", False))
                state["last_condition"] = cond_passed
                return cond_passed and not previous

            if fp_mode == "cooldown":
                if not cond_passed:
                    state["last_condition"] = False
                    return False

                last_fired = float(state.get("last_fired_ts", 0.0))
                if now - last_fired < cooldown_sec:
                    return False

                state["last_condition"] = True
                state["last_fired_ts"] = now
                return True

            return cond_passed
    def _execute_task_process(
        self,
        process: Dict[str, Any],
        execution_ctx: Dict[str, Any],
        task_name: str,
        arg_preparer: Optional[
            Callable[[str, Dict[str, Any], Dict[str, Any]], Dict[str, Any]]
        ] = None,
        include_tool_args: bool = False,
        slm_prompt_override: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        """Execute Section 3 and return its outcome plus its locked status."""
        proc_mode = str(process.get("mode", "direct")).lower()

        if proc_mode == "flow" or process.get("steps"):
            flow_result = execute_flow_steps(
                steps=list(process.get("steps") or []),
                initial_ctx=execution_ctx,
                tool_executor=_execute_tool_safely,
                slm_executor=lambda prompt, tools, ctx: _run_slm_agentic_process(
                    prompt,
                    tools,
                    event_ctx=ctx,
                ),
                arg_preparer=arg_preparer,
                task_name=task_name,
            )
            return flow_result, bool(flow_result.get("locked"))

        if proc_mode == "direct":
            action_results: List[Dict[str, Any]] = []
            was_locked = False

            for action in list(process.get("direct_actions", [])):
                tool_name = str(action.get("tool_name", "")).strip()
                if not tool_name:
                    continue

                raw_args = dict(action.get("tool_args") or {})
                if arg_preparer is not None:
                    tool_args = arg_preparer(tool_name, raw_args, execution_ctx)
                else:
                    tool_args = render_flow_template(raw_args, execution_ctx)

                if not isinstance(tool_args, dict):
                    tool_args = {}

                result = _execute_tool_safely(tool_name, tool_args)
                if isinstance(result, dict) and result.get("locked"):
                    was_locked = True

                action_result: Dict[str, Any] = {
                    "tool_name": tool_name,
                    "result": result,
                }
                if include_tool_args:
                    action_result["tool_args"] = tool_args
                action_results.append(action_result)

            return (
                {
                    "status": "success",
                    "mode": "direct",
                    "actions": action_results,
                },
                was_locked,
            )

        if slm_prompt_override is None:
            slm_prompt = str(process.get("slm_prompt", "")).strip()
        else:
            slm_prompt = slm_prompt_override

        allowed_tools = list(process.get("allowed_tools", []))
        result = _run_slm_agentic_process(
            slm_prompt,
            allowed_tools,
            event_ctx=execution_ctx,
        )
        return result, False

    def _load_all_tasks_from_disk(self) -> None:
        """Load and validate persisted tasks with detailed diagnostics."""
        logger.info(
            f"[TaskEngine] Starting task discovery in '{TASKS_DIR}'."
        )

        try:
            TASKS_DIR.mkdir(parents=True, exist_ok=True)
            task_files = sorted(TASKS_DIR.glob("*.json"))
        except OSError:
            logger.exception(
                f"[TaskEngine] Cannot access task directory '{TASKS_DIR}'. "
                "Existing in-memory tasks will be preserved."
            )
            return

        logger.info(
            f"[TaskEngine] Task discovery found {len(task_files)} JSON file(s)."
        )

        loaded: Dict[str, Dict[str, Any]] = {}
        loaded_sources: Dict[str, Path] = {}
        rejected_count = 0

        for file_path in task_files:
            task_id_for_log = "<unknown>"

            logger.debug(
                f"[TaskEngine] Inspecting task file '{file_path.name}'."
            )

            try:
                with file_path.open("r", encoding="utf-8") as fh:
                    raw: Any = json.load(fh)

                if not isinstance(raw, dict):
                    raise ValueError(
                        "Task JSON root must be an object."
                    )

                task_id_for_log = str(
                    raw.get("id") or file_path.stem
                ).strip()

                schedule_error = _validate_task_schedule(
                    raw.get("schedule")
                )
                if schedule_error:
                    raise ValueError(schedule_error)

                task: Dict[str, Any] = _normalize_task_payload(
                    raw,
                    existing_id=raw.get("id") or file_path.stem,
                )

                task_id = str(task.get("id", "")).strip()
                task_id_for_log = task_id

                if not task_id:
                    raise ValueError(
                        "Normalized task has an empty ID."
                    )

                if task_id in loaded:
                    previous_file = loaded_sources[task_id]
                    raise ValueError(
                        f"Duplicate task ID '{task_id}'; "
                        f"already loaded from '{previous_file.name}'."
                    )

                loaded[task_id] = task
                loaded_sources[task_id] = file_path

                schedule = task.get("schedule", {})
                schedule_type = (
                    str(schedule.get("type", "unknown"))
                    if isinstance(schedule, dict)
                    else "unknown"
                )

                logger.info(
                    f"[TaskEngine] Loaded task '{task_id}' "
                    f"from '{file_path.name}' "
                    f"(name='{task.get('name', '')}', "
                    f"schedule='{schedule_type}')."
                )

            except Exception as exc:
                rejected_count += 1

                message = (
                    f"Rejected task file '{file_path.name}' "
                    f"(task_id='{task_id_for_log}'): "
                    f"{type(exc).__name__}: {exc}"
                )

                logger.exception(
                    f"[TaskEngine] {message}"
                )

                try:
                    from core.notification import notification_manager

                    notification_manager.notify(
                        "Task Load Error",
                        message,
                        level="error",
                    )
                except Exception:
                    logger.exception(
                        "[TaskEngine] Failed to display task-load "
                        f"notification for '{file_path.name}'."
                    )

        with self._lock:
            previous_count = len(self._tasks)
            changed = self._tasks != loaded
            self._tasks = loaded

        accepted_count = len(loaded)

        logger.info(
            f"[TaskEngine] Task loading completed: "
            f"discovered={len(task_files)}, "
            f"loaded={accepted_count}, "
            f"rejected={rejected_count}, "
            f"previous_in_memory={previous_count}."
        )

        if not task_files:
            logger.warning(
                f"[TaskEngine] No task JSON files found in '{TASKS_DIR}'."
            )

        if rejected_count:
            logger.warning(
                f"[TaskEngine] {rejected_count} task file(s) "
                "were rejected. See preceding diagnostics."
            )

        if changed:
            logger.debug(
                "[TaskEngine] Loaded task collection differs from "
                "the previous in-memory collection; emitting tasks_changed."
            )
            self.tasks_changed.emit()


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
                if str(task.get("schedule", {}).get("type", "")).lower() in ("watch", "process", "file"):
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

    def _sync_process_trigger_provider(self) -> None:
        if not self._running:
            return
        self._process_trigger_provider.refresh(self.list_tasks())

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
            self._fs_watcher.fileChanged.connect(self._on_watch_file_changed)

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

        # Build File Watch parent-directory registrations separately.
        # Their directories are included in the same reconciliation as Folder Watch.
        desired_file_dir_to_tasks: Dict[str, Set[str]] = {}
        desired_file_task_dirs: Dict[str, Set[str]] = {}
        desired_file_paths: Dict[str, str] = {}
        active_file_ids: Set[str] = set()
        process_existing_file_ids: List[str] = []

        with self._lock:
            enabled_file_tasks: List[Tuple[str, Dict[str, Any]]] = [
                (tid, copy.deepcopy(task))
                for tid, task in self._tasks.items()
                if task.get("enabled", True)
                and str(task.get("schedule", {}).get("type", "")).lower() == "file"
            ]

        for tid, task in enabled_file_tasks:
            file_cfg: Dict[str, Any] = (
                task.get("schedule", {}).get("file_watch", {}) or {}
            )
            file_path = _resolve_watch_path(
                str(file_cfg.get("path", "") or "")
            )
            if file_path is None:
                logger.warning(
                    f"[TaskEngine] File Watch task '{task.get('name', tid)}' "
                    "skipped: empty or invalid file path."
                )
                continue

            parent_dir = file_path.parent
            if not parent_dir.is_dir():
                logger.warning(
                    f"[TaskEngine] File Watch task '{task.get('name', tid)}' "
                    f"skipped: parent directory does not exist ({parent_dir})."
                )
                continue

            if file_path.exists() and not file_path.is_file():
                logger.warning(
                    f"[TaskEngine] File Watch task '{task.get('name', tid)}' "
                    f"skipped: selected path is not a file ({file_path})."
                )
                continue

            normalized_file = str(file_path)
            normalized_parent = str(parent_dir)

            active_file_ids.add(tid)
            desired_file_paths[tid] = normalized_file
            desired_file_task_dirs[tid] = {normalized_parent}
            desired_file_dir_to_tasks.setdefault(
                normalized_parent, set()
            ).add(tid)

            # Establish a baseline only on first attachment or when the
            # selected path changes. Never erase a pending deletion by
            # refreshing the baseline during ordinary watcher synchronization.
            with self._lock:
                previous_path = self._task_file_watch_paths.get(tid)
                has_snapshot = tid in self._file_watch_snapshots
                process_existing = bool(file_cfg.get("process_existing", False))
                previous_process_existing = (
                    self._task_file_watch_process_existing.get(tid)
                )
                path_changed = previous_path != normalized_file

                if path_changed or not has_snapshot:
                    signature = None
                    try:
                        stat_result = file_path.stat()
                        signature = (
                            int(stat_result.st_mtime_ns),
                            int(stat_result.st_size),
                            int(stat_result.st_ino),
                        )
                    except FileNotFoundError:
                        signature = None
                    except OSError as exc:
                        logger.debug(
                            f"[TaskEngine] File Watch baseline unavailable "
                            f"for '{normalized_file}': {exc}"
                        )

                    self._file_watch_snapshots[tid] = signature

                current_signature = self._file_watch_snapshots.get(tid)
                if (
                    current_signature is not None
                    and process_existing
                    and (path_changed or previous_process_existing is not True)
                ):
                    process_existing_file_ids.append(tid)

                self._task_file_watch_process_existing[tid] = process_existing

        with self._lock:
            stale_file_ids = [
                tid
                for tid in list(self._file_watch_snapshots)
                if tid not in active_file_ids
            ]
            for tid in stale_file_ids:
                self._file_watch_snapshots.pop(tid, None)
                self._task_file_watch_paths.pop(tid, None)
                self._task_file_watch_process_existing.pop(tid, None)
                self._file_watch_retry_waiting.discard(tid)
                for retry_key in list(self._file_watch_retry_counts):
                    if retry_key[0] == tid:
                        self._file_watch_retry_counts.pop(retry_key, None)
                self._task_file_watch_dirs.pop(tid, None)

            self._file_watch_dir_to_tasks = desired_file_dir_to_tasks
            self._task_file_watch_dirs = desired_file_task_dirs
            self._task_file_watch_paths = desired_file_paths

        for tid in list(self._file_watch_debounce_timers):
            if tid not in active_file_ids:
                tmr = self._file_watch_debounce_timers.pop(tid, None)
                if tmr is not None:
                    tmr.stop()
                    tmr.deleteLater()
                self._file_watch_pending_events.pop(tid, None)

        for tid in list(self._file_watch_pending_events):
            if tid not in active_file_ids:
                self._file_watch_pending_events.pop(tid, None)

        current_watched: Set[str] = set(self._fs_watcher.directories())
        desired_watched: Set[str] = (
            set(desired_dir_to_tasks.keys())
            | set(desired_file_dir_to_tasks.keys())
        )

        to_remove: List[str] = list(current_watched - desired_watched)
        if to_remove:
            self._fs_watcher.removePaths(to_remove)

        to_add: List[str] = list(desired_watched - current_watched)
        if to_add:
            self._fs_watcher.addPaths(to_add)

        current_files: Set[str] = set(self._fs_watcher.files())
        desired_files: Set[str] = set()

        for tid, file_path_str in desired_file_paths.items():
            file_path = Path(file_path_str)
            try:
                if file_path.is_file():
                    desired_files.add(file_path_str)
            except OSError:
                continue

        files_to_remove = list(current_files - desired_files)
        if files_to_remove:
            self._fs_watcher.removePaths(files_to_remove)

        files_to_add = list(desired_files - current_files)
        if files_to_add:
            add_results = self._fs_watcher.addPaths(files_to_add)
            failed_additions = set(files_to_add) - set(add_results)
            if failed_additions:
                logger.debug(
                    "[TaskEngine] File Watch handles not added: "
                    f"{sorted(failed_additions)}"
                )

        if active_file_ids:
            logger.debug(
                f"[TaskEngine] Synced File Watch registrations: "
                f"{len(active_file_ids)} task(s), "
                f"{len(desired_file_dir_to_tasks)} parent directory handle(s), "
                f"{len(desired_files)} file handle(s)."
            )

        if active_watch_ids:
            logger.debug(
                f"[TaskEngine] Synced OS folder watcher: {len(active_watch_ids)} watch task(s), "
                f"{len(desired_watched)} directory handle(s)."
            )

        for tid in process_existing_ids:
            self._dispatch_watch_worker(tid, force_existing=True, bypass_condition=False)

        for tid in process_existing_file_ids:
            with self._lock:
                self._file_watch_pending_events.setdefault(
                    tid, []
                ).append(("existing", False))
            logger.debug(
                f"[TaskEngine] File Watch Process Existing queued for task {tid}."
            )
            self._dispatch_file_watch_worker(tid)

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
        # Route the same native directory event to Folder Watch and File Watch.
        if not self._running:
            return

        norm_changed = os.path.normcase(os.path.abspath(changed_dir))

        with self._lock:
            folder_task_ids: Set[str] = set(
                self._watch_dir_to_tasks.get(changed_dir, set())
            )
            file_task_ids: Set[str] = set(
                self._file_watch_dir_to_tasks.get(changed_dir, set())
            )

            if not folder_task_ids or not file_task_ids:
                for directory, task_ids in self._watch_dir_to_tasks.items():
                    if os.path.normcase(os.path.abspath(directory)) == norm_changed:
                        folder_task_ids.update(task_ids)

                for directory, task_ids in self._file_watch_dir_to_tasks.items():
                    if os.path.normcase(os.path.abspath(directory)) == norm_changed:
                        file_task_ids.update(task_ids)

        # Keep the existing Folder Watch debounce path unchanged.
        for tid in folder_task_ids:
            self._schedule_watch_debounce(tid)

        # File Watch has its own debounce timers and event classification.
        for tid in file_task_ids:
            self._schedule_file_watch_debounce(tid)

    def _on_watch_file_changed(self, changed_file: str) -> None:
        # QFileSystemWatcher may drop a file handle after replacement/deletion.
        # The parent directory handle remains responsible for detecting recreation.
        if not self._running:
            return

        norm_changed = os.path.normcase(os.path.abspath(changed_file))
        task_ids: Set[str] = set()

        with self._lock:
            for tid, file_path in self._task_file_watch_paths.items():
                if os.path.normcase(os.path.abspath(file_path)) == norm_changed:
                    task_ids.add(tid)

        for tid in task_ids:
            self._schedule_file_watch_debounce(tid)

    def _schedule_file_watch_debounce(self, task_id: str) -> None:
        if not self._running:
            return

        with self._lock:
            task = self._tasks.get(task_id)
            if (
                not task
                or not task.get("enabled", True)
                or str(task.get("schedule", {}).get("type", "")).lower() != "file"
            ):
                return

            file_cfg = task.get("schedule", {}).get("file_watch", {}) or {}
            wait_ms = max(100, int(file_cfg.get("debounce_ms", 600) or 600))

        timer = self._file_watch_debounce_timers.get(task_id)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(
                lambda tid=task_id: self._on_file_watch_debounce_timeout(tid)
            )
            self._file_watch_debounce_timers[task_id] = timer

        timer.start(wait_ms)

    def _on_file_watch_debounce_timeout(self, task_id: str) -> None:
        if not self._running:
            return

        with self._lock:
            task = self._tasks.get(task_id)
            if (
                not task
                or not task.get("enabled", True)
                or str(task.get("schedule", {}).get("type", "")).lower() != "file"
            ):
                self._file_watch_pending_events.pop(task_id, None)
                return

            file_path = self._task_file_watch_paths.get(task_id)
            if not file_path:
                self._file_watch_pending_events.pop(task_id, None)
                return

            previous_signature = self._file_watch_snapshots.get(task_id)
            file_cfg = task.get("schedule", {}).get("file_watch", {}) or {}
            enabled_events = file_cfg.get("events", ["created", "modified"])

        current_signature = None
        try:
            path_obj = Path(file_path)
            if path_obj.is_file():
                stat_result = path_obj.stat()
                current_signature = (
                    int(stat_result.st_mtime_ns),
                    int(stat_result.st_size),
                    int(stat_result.st_ino),
                )
        except FileNotFoundError:
            current_signature = None
        except OSError as exc:
            logger.debug(
                f"[TaskEngine] File Watch signature check failed for "
                f"'{file_path}': {exc}"
            )
            return

        dispatch_event = False
        event_type = None
        if previous_signature is None and current_signature is not None:
            event_type = "created"
        elif previous_signature is not None and current_signature is None:
            event_type = "deleted"
        elif (
            previous_signature is not None
            and current_signature is not None
            and previous_signature != current_signature
        ):
            event_type = "modified"

        with self._lock:
            # Do not overwrite state if the task was changed or removed while
            # the filesystem signature was being inspected.
            if (
                task_id not in self._tasks
                or self._task_file_watch_paths.get(task_id) != file_path
            ):
                return

            self._file_watch_snapshots[task_id] = current_signature

            if event_type is not None:
                if isinstance(enabled_events, (list, tuple, set)):
                    event_enabled = event_type in enabled_events
                else:
                    event_enabled = False

                if event_enabled:
                    self._file_watch_pending_events.setdefault(
                        task_id, []
                    ).append((event_type, False))
                    dispatch_event = True

        if event_type is not None:
            logger.debug(
                f"[TaskEngine] File Watch detected '{event_type}' for "
                f"task {task_id}: {file_path}"
            )

        # Reconcile file handles after deletion, rename, or atomic replacement.
        # This does not reset the signature because the task already has a baseline.
        self._sync_watchers_threadsafe()
        if dispatch_event:
            self._dispatch_file_watch_worker(task_id)


    def _on_watch_debounce_timeout(self, task_id: str) -> None:
        if not self._running:
            return
        self._dispatch_watch_worker(task_id, force_existing=False, bypass_condition=False)

    def _release_file_watch_retry(self, task_id: str) -> None:
        """Release a delayed retry and dispatch its queued event."""
        with self._lock:
            self._file_watch_retry_waiting.discard(task_id)

            task = self._tasks.get(task_id)
            task_is_active = bool(
                task
                and task.get("enabled", True)
                and str(
                    task.get("schedule", {}).get("type", "")
                ).lower() == "file"
            )

        if task_is_active and self._running:
            self._dispatch_file_watch_worker(task_id)

    def _dispatch_file_watch_worker(
        self,
        task_id: str,
        event_type: Optional[str] = None,
        bypass_condition: bool = False,
    ) -> bool:
        """Queue and dispatch an exact-file event."""
        with self._lock:
            task = self._tasks.get(task_id)
            if (
                task is None
                or not bool(task.get("enabled", True))
                or str(task.get("schedule", {}).get("type", "")).lower() != "file"
            ):
                return False

            if event_type is not None:
                self._file_watch_pending_events.setdefault(
                    task_id, []
                ).append((str(event_type), bool(bypass_condition)))

            runtime = self._get_runtime_state_unlocked(task_id)
            if runtime["is_running"]:
                return event_type is not None

            if task_id in self._file_watch_retry_waiting:
                return event_type is not None

            pending = self._file_watch_pending_events.get(task_id, [])
            if not pending:
                return False

            selected_event, selected_bypass = pending.pop(0)
            if not pending:
                self._file_watch_pending_events.pop(task_id, None)

            runtime["is_running"] = True

        try:
            runnable = _FileWatchTaskRunnable(
                self,
                task_id,
                selected_event,
                bypass_condition=selected_bypass,
            )
            QThreadPool.globalInstance().start(runnable)
            return True
        except Exception:
            with self._lock:
                self._get_runtime_state_unlocked(task_id)["is_running"] = False
                self._file_watch_pending_events.setdefault(
                    task_id, []
                ).insert(0, (selected_event, selected_bypass))
            logger.exception(
                f"[TaskEngine] File Watch dispatch failed for task {task_id}."
            )
            return False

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

    def _run_file_watch_task_worker(
        self,
        task_id: str,
        event_type: str,
        bypass_condition: bool = False,
    ) -> None:
        """Evaluate conditions and execute one File Watch event."""
        retry_needed = False
        should_dispatch_next = False
        task_still_active = False
        compared_keys = (
            "enabled",
            "name",
            "schedule",
            "condition",
            "fire_policy",
            "process",
            "auto_disable_on_fire",
        )
        retry_key = (task_id, event_type)

        try:
            with self._lock:
                task = self._tasks.get(task_id)
                if task is None:
                    return

                task_snapshot = copy.deepcopy(task)
                schedule = task_snapshot.get("schedule", {})
                if (
                    not task_snapshot.get("enabled", True)
                    or not isinstance(schedule, dict)
                    or str(schedule.get("type", "")).lower() != "file"
                ):
                    return

                file_cfg = schedule.get("file_watch", {}) or {}
                configured_events = file_cfg.get(
                    "events", ["created", "modified"]
                )
                if not isinstance(configured_events, (list, tuple, set)):
                    configured_events = []

                if (
                    event_type not in ("manual", "existing")
                    and event_type not in configured_events
                ):
                    logger.info(
                        f"[TaskEngine] Ignoring queued File Watch event "
                        f"'{event_type}' for task {task_id}; event is no "
                        "longer enabled."
                    )
                    return

                file_path_value = str(file_cfg.get("path", "") or "")
                if not file_path_value:
                    logger.warning(
                        f"[TaskEngine] File Watch task {task_id} has no path."
                    )
                    return

                task_name = str(task_snapshot.get("name", task_id))

            file_path = Path(file_path_value)
            try:
                file_exists = file_path.is_file()
            except OSError:
                file_exists = False

            event_ctx: Dict[str, Any] = {
                "event_type": event_type,
                "task_id": task_id,
                "task_name": task_name,
                "file_path": str(file_path),
                "filepath": str(file_path),
                "path": str(file_path),
                "file_name": file_path.name,
                "filename": file_path.name,
                "file_stem": file_path.stem,
                "file_ext": file_path.suffix,
                "ext": file_path.suffix,
                "watch_dir": str(file_path.parent),
                "folder": str(file_path.parent),
                "file_exists": file_exists,
            }

            if not bypass_condition:
                condition_result = self._evaluate_task_conditions(
                    task_snapshot.get("condition", {}) or {},
                    event_ctx,
                    _render_template_value,
                    task_name,
                )
                conditions_passed = (
                    True if condition_result is None else bool(condition_result)
                )

                if not self._should_fire_task(
                    task_id,
                    task_name,
                    conditions_passed,
                    "always",
                    1800,
                ):
                    logger.debug(
                        f"[TaskEngine] File Watch conditions prevented "
                        f"task {task_id} for event {event_type}."
                    )
                    return

            with self._lock:
                live_task = self._tasks.get(task_id)

                if live_task is not None and event_type not in (
                    "manual", "existing"
                ):
                    live_schedule = live_task.get("schedule", {})
                    live_file_cfg = (
                        live_schedule.get("file_watch", {})
                        if isinstance(live_schedule, dict)
                        else {}
                    ) or {}
                    live_events = live_file_cfg.get(
                        "events", ["created", "modified"]
                    )
                    if not isinstance(live_events, (list, tuple, set)):
                        live_events = []

                    if event_type not in live_events:
                        logger.info(
                            f"[TaskEngine] Rejecting File Watch event "
                            f"'{event_type}' for task {task_id}; its event "
                            "filter changed before action execution."
                        )
                        return

                if live_task is None or any(
                    live_task.get(key) != task_snapshot.get(key)
                    for key in compared_keys
                ):
                    logger.info(
                        f"[TaskEngine] File Watch task {task_id} changed "
                        "during evaluation; execution cancelled."
                    )
                    return

                process = copy.deepcopy(task_snapshot.get("process", {}) or {})

            def prepare_file_args(
                _tool_name: str,
                raw_args: Dict[str, Any],
                context: Dict[str, Any],
            ) -> Dict[str, Any]:
                rendered = render_flow_template(dict(raw_args or {}), context)
                return rendered if isinstance(rendered, dict) else {}

            outcome, was_locked = self._execute_task_process(
                process,
                event_ctx,
                task_name,
                arg_preparer=prepare_file_args,
                include_tool_args=True,
            )

            if was_locked:
                with self._lock:
                    retries = self._file_watch_retry_counts.get(retry_key, 0) + 1
                    if retries <= 5:
                        self._file_watch_retry_counts[retry_key] = retries
                        self._file_watch_pending_events.setdefault(
                            task_id, []
                        ).insert(0, (event_type, bypass_condition))
                        self._file_watch_retry_waiting.add(task_id)
                        retry_needed = True
                    else:
                        self._file_watch_retry_counts.pop(retry_key, None)

                if retry_needed:
                    logger.warning(
                        f"[TaskEngine] File Watch task {task_id} locked; "
                        f"retry {retries}/5 scheduled."
                    )
                else:
                    logger.error(
                        f"[TaskEngine] File Watch task {task_id} exhausted "
                        "five retries."
                    )
                return

            with self._lock:
                self._file_watch_retry_counts.pop(retry_key, None)
                live_task = self._tasks.get(task_id)

                if live_task is None or any(
                    live_task.get(key) != task_snapshot.get(key)
                    for key in compared_keys
                ):
                    logger.info(
                        f"[TaskEngine] File Watch task {task_id} changed "
                        "during action execution; task state not updated."
                    )
                    return

                live_task["last_run"] = datetime.now().isoformat(timespec="seconds")

                if (
                    not bypass_condition
                    and event_type != "manual"
                    and bool(live_task.get("auto_disable_on_fire", False))
                ):
                    live_task["enabled"] = False

                _atomic_write_json(self._task_path(task_id), live_task)
                should_sync = not bool(live_task.get("enabled", True))

            logger.info(
                f"[TaskEngine] File Watch task '{task_name}' executed "
                f"for event '{event_type}'."
            )
            self.task_fired.emit(task_id, outcome)
            self.tasks_changed.emit()

            if should_sync:
                self._sync_watchers_threadsafe()
                self._arm_next_timer_threadsafe()

        except Exception:
            logger.exception(
                f"[TaskEngine] File Watch worker failed for task {task_id}."
            )

        finally:
            with self._lock:
                runtime = self._runtime_state.get(task_id)
                if runtime is not None:
                    runtime["is_running"] = False

                current_task = self._tasks.get(task_id)
                task_still_active = bool(
                    current_task
                    and current_task.get("enabled", True)
                    and str(
                        current_task.get("schedule", {}).get("type", "")
                    ).lower() == "file"
                )
                should_dispatch_next = bool(
                    task_still_active
                    and self._file_watch_pending_events.get(task_id)
                )

            if self._running and task_still_active:
                if retry_needed:
                    _run_on_main_thread(
                        lambda tid=task_id: QTimer.singleShot(
                            1500,
                            lambda queued_id=tid: self._release_file_watch_retry(
                                queued_id
                            ),
                        )
                    )
                elif should_dispatch_next:
                    _run_on_main_thread(
                        lambda tid=task_id: self._dispatch_file_watch_worker(tid)
                    )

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

            if not task_snapshot.get("enabled", True):
                return

            task_schedule: Dict[str, Any] = task_snapshot.get("schedule", {}) or {}
            if str(task_schedule.get("type", "")).strip().lower() != "watch":
                return

            task_name: str = str(task_snapshot.get("name", task_id))
            watch_cfg: Dict[str, Any] = task_schedule.get("watch", {}) or {}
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
                    "event_type": "folder_watch",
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
                if not bypass_condition:
                    cond_passed = self._evaluate_task_conditions(
                        condition,
                        event_ctx,
                        _render_template_value,
                        task_name,
                    )
                    if cond_passed is not None:
                        should_fire = self._should_fire_task(
                            task_id,
                            task_name,
                            cond_passed,
                            fp_mode,
                            cooldown_sec,
                        )
                if not should_fire:
                    continue

                enriched_prompt = (
                    f"{_render_template_value(str(process.get('slm_prompt', '')).strip(), event_ctx)}\n\n"
                    f"[Folder Watchdog Event] Matched file: {fp_obj} "
                    f"(name={fp_obj.name}, ext={fp_obj.suffix}, watch_dir={root_dir})"
                ).strip()
                execution_process = dict(process)
                execution_process["slm_prompt"] = enriched_prompt

                # Reject deleted, disabled, or modified tasks before executing
                # actions from a potentially stale worker snapshot.
                with self._lock:
                    live_task: Optional[Dict[str, Any]] = self._tasks.get(task_id)
                    if live_task is None or not bool(live_task.get("enabled", True)):
                        return

                    live_schedule: Dict[str, Any] = live_task.get("schedule", {}) or {}
                    if str(live_schedule.get("type", "")).strip().lower() != "watch":
                        return

                    snapshot_keys = (
                        "enabled",
                        "name",
                        "schedule",
                        "condition",
                        "fire_policy",
                        "process",
                        "auto_disable_on_fire",
                    )
                    if any(
                        live_task.get(key) != task_snapshot.get(key)
                        for key in snapshot_keys
                    ):
                        return

                watch_outcome, was_locked = self._execute_task_process(
                    execution_process,
                    event_ctx,
                    task_name,
                    arg_preparer=_render_watch_action_args,
                    include_tool_args=True,
                    slm_prompt_override=enriched_prompt,
                )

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

                    if proc_mode == "flow" or process.get("steps"):
                        file_outcomes.append({
                            "file_path": str(fp_obj),
                            "flow": watch_outcome,
                        })
                    elif proc_mode == "direct":
                        file_outcomes.append({
                            "file_path": str(fp_obj),
                            "actions": watch_outcome.get("actions", []),
                        })
                    else:
                        file_outcomes.append({
                            "file_path": str(fp_obj),
                            "slm_result": watch_outcome,
                        })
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

    def _on_process_triggered(
        self,
        event_ctx: Dict[str, Any],
    ) -> None:
        if not isinstance(event_ctx, dict):
            return

        task_id = str(event_ctx.get("task_id", "")).strip()
        if not task_id:
            return

        event_type = str(event_ctx.get("event_type", "")).strip().lower()
        identity = self._get_process_event_identity(event_ctx)

        if identity is None:
            logger.warning(
                "[TaskEngine] Rejected process event without a valid "
                "PID/create_time identity."
            )
            return

        if event_type == "process_exited":
            pid, create_time = identity
            with self._lock:
                self._process_event_fire_state.pop(
                    (task_id, pid, create_time), None
                )

                for key in list(self._process_condition_state):
                    if key[:3] == (task_id, pid, create_time):
                        self._process_condition_state.pop(key, None)
            return

        if event_type not in ("process_started", "process_sample"):
            return

        self._dispatch_process_event(task_id, event_ctx)
    def _dispatch_process_event(
        self,
        task_id: str,
        event_ctx: Dict[str, Any],
    ) -> bool:
        """Queue at most one worker per task/process identity."""
        if not self._running:
            return False

        identity = self._get_process_event_identity(event_ctx)
        if identity is None:
            return False
        if not self._is_process_event_target_safe(event_ctx):
            return False

        event_type = str(event_ctx.get("event_type", "")).lower()
        pid, create_time = identity
        inflight_key = (task_id, pid, create_time)

        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or not bool(task.get("enabled", False)):
                return False

            schedule = task.get("schedule", {})
            if not isinstance(schedule, dict):
                return False

            if str(schedule.get("type", "")).lower() != "process":
                return False

            if event_type == "process_sample":
                condition = task.get("condition")
                if not isinstance(condition, dict):
                    return False

                items = condition.get("items", [])
                if not isinstance(items, list):
                    items = []

                has_recurring_condition = any(
                    isinstance(item, dict)
                    and bool(item.get("enabled", True))
                    and str(item.get("type", "")).lower()
                    in ("user_idle", "process_cpu", "process_no_network")
                    for item in items
                )

                if not has_recurring_condition:
                    return False

            if inflight_key in self._process_event_inflight:
                return False

            dispatch_config: Dict[str, Any] = {
                key: copy.deepcopy(task.get(key))
                for key in (
                    "enabled",
                    "name",
                    "schedule",
                    "condition",
                    "fire_policy",
                    "process",
                    "auto_disable_on_fire",
                )
            }
            self._process_event_inflight.add(inflight_key)

        try:
            queued_event_ctx = copy.deepcopy(event_ctx)
            queued_event_ctx["_process_dispatch_config"] = dispatch_config

            runnable = _TaskExecutionRunnable(
                self,
                task_id,
                bypass_condition=False,
                event_ctx=queued_event_ctx,
                process_event=True,
            )
            QThreadPool.globalInstance().start(runnable)
            return True
        except Exception:
            with self._lock:
                self._process_event_inflight.discard(inflight_key)
            raise
    def _dispatch_task_worker(
        self,
        task_id: str,
        bypass_condition: bool = False,
        event_ctx: Optional[Dict[str, Any]] = None,
    ) -> bool:
        # Queues task evaluation/execution into QThreadPool with per-task is_running lock
        with self._lock:
            if task_id not in self._tasks:
                return False
            rt = self._get_runtime_state_unlocked(task_id)
            if rt["is_running"]:
                logger.debug(f"[TaskEngine] Skipping overlapping run for '{task_id}' (already running).")
                return False
            rt["is_running"] = True

        runnable = _TaskExecutionRunnable(
            self,
            task_id,
            bypass_condition=bypass_condition,
            event_ctx=event_ctx,
        )
        QThreadPool.globalInstance().start(runnable)
        return True

    def _run_task_worker(
        self,
        task_id: str,
        bypass_condition: bool = False,
        event_ctx: Optional[Dict[str, Any]] = None,
        process_event: bool = False,
    ) -> None:
        # Worker thread pipeline: Guard Condition -> Fire Policy State Machine -> Process Execution
        try:
            with self._lock:
                raw_task: Optional[Dict[str, Any]] = self._tasks.get(task_id)
                if raw_task is None:
                    return
                task_snapshot: Dict[str, Any] = copy.deepcopy(raw_task)

            task_name: str = str(task_snapshot.get("name", task_id))
            execution_ctx: Dict[str, Any] = dict(event_ctx or {})

            process_dispatch_config: Optional[Dict[str, Any]] = None
            if process_event and not bypass_condition:
                raw_dispatch_config = execution_ctx.pop(
                    "_process_dispatch_config", None
                )
                if not isinstance(raw_dispatch_config, dict):
                    logger.warning(
                        f"[TaskEngine] Rejected process event without "
                        f"dispatch configuration for task '{task_id}'."
                    )
                    return

                process_dispatch_config = raw_dispatch_config

                if (
                    not bool(task_snapshot.get("enabled", False))
                    or str(
                        task_snapshot.get("schedule", {}).get("type", "")
                    ).lower() != "process"
                    or any(
                        task_snapshot.get(key)
                        != process_dispatch_config.get(key)
                        for key in (
                            "enabled",
                            "name",
                            "schedule",
                            "condition",
                            "fire_policy",
                            "process",
                            "auto_disable_on_fire",
                        )
                    )
                ):
                    logger.info(
                        f"[TaskEngine] Discarded stale queued process event "
                        f"for task '{task_id}'."
                    )
                    return

            execution_ctx["task_id"] = task_id
            execution_ctx["task_name"] = task_name

            process_event_identity: Optional[Tuple[int, float]] = None
            if process_event:
                process_event_identity = self._get_process_event_identity(
                    execution_ctx
                )
                if process_event_identity is None:
                    logger.warning(
                        f"[TaskEngine] Rejected malformed process event "
                        f"for task '{task_id}'."
                    )
                    return
                if not self._is_process_event_target_safe(execution_ctx):
                    logger.warning(
                        f"[TaskEngine] Rejected unsafe or stale process event "
                        f"for task '{task_id}'."
                    )
                    return

            condition: Optional[Dict[str, Any]] = task_snapshot.get("condition")
            fire_policy: Dict[str, Any] = task_snapshot.get("fire_policy", {}) or {}
            fp_mode: str = str(fire_policy.get("mode", "always")).lower()
            cooldown_sec: int = max(1, int(fire_policy.get("cooldown_sec", 1800) or 1800))

            should_fire: bool = True
            event_type = str(
                execution_ctx.get("event_type", "")
            ).strip().lower()

            if not bypass_condition:
                cond_passed = self._evaluate_task_conditions(
                    condition,
                    execution_ctx,
                    render_flow_template,
                    task_name,
                )

                if process_event and event_type == "process_sample":
                    # A sample is for recurring condition evaluation only.
                    # It must never execute a task whose conditions are absent.
                    if cond_passed is None:
                        should_fire = False
                    else:
                        should_fire = self._should_fire_task(
                            task_id,
                            task_name,
                            cond_passed,
                            fp_mode,
                            cooldown_sec,
                            event_identity=process_event_identity,
                        )
                elif cond_passed is not None:
                    should_fire = self._should_fire_task(
                        task_id,
                        task_name,
                        cond_passed,
                        fp_mode,
                        cooldown_sec,
                        event_identity=process_event_identity,
                    )

            if not should_fire:
                return

            # Revalidate automatic process events immediately before
            # Section 3 so edits or deletion during condition evaluation
            # cannot execute an outdated task configuration.
            if process_event and not bypass_condition:
                with self._lock:
                    live_task = self._tasks.get(task_id)
                    if (
                        live_task is None
                        or process_dispatch_config is None
                        or not bool(live_task.get("enabled", False))
                        or str(
                            live_task.get("schedule", {}).get("type", "")
                        ).lower() != "process"
                        or any(
                            live_task.get(key)
                            != process_dispatch_config.get(key)
                            for key in (
                                "enabled",
                                "name",
                                "schedule",
                                "condition",
                                "fire_policy",
                                "process",
                                "auto_disable_on_fire",
                            )
                        )
                    ):
                        logger.info(
                            f"[TaskEngine] Discarded stale process event "
                            f"before execution for task '{task_id}'."
                        )
                        return

                if not self._is_process_event_target_safe(execution_ctx):
                    logger.info(
                        f"[TaskEngine] Discarded process event for task "
                        f"'{task_id}': process identity or safety state changed "
                        f"before execution."
                    )
                    return

            # Execute Section 3 through the shared execution path.
            process: Dict[str, Any] = task_snapshot.get("process", {}) or {}
            proc_mode: str = str(process.get("mode", "direct")).lower()
            outcome, _execution_locked = self._execute_task_process(
                process,
                execution_ctx,
                task_name,
            )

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
                        elif not process_event:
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
            if process_event:
                identity = self._get_process_event_identity(
                    event_ctx if isinstance(event_ctx, dict) else {}
                )
                if identity is not None:
                    with self._lock:
                        self._process_event_inflight.discard(
                            (task_id, identity[0], identity[1])
                        )
            else:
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

    def _is_process_event_target_safe(
        self,
        event_ctx: Dict[str, Any],
    ) -> bool:
        """Fail closed unless the live process identity and safety state match."""
        identity = self._get_process_event_identity(event_ctx)
        if identity is None:
            return False

        pid, expected_create_time = identity

        try:
            psutil = _import_psutil()
            if psutil is None:
                return False

            live_process = psutil.Process(pid)
            actual_create_time = float(live_process.create_time())

            if not math.isfinite(actual_create_time):
                return False

            if abs(actual_create_time - expected_create_time) > 0.01:
                return False

            live_name = str(live_process.name() or "").strip()
            if not live_name or _is_protected_process(live_name, pid):
                return False

            state = load_process_guard_state()
            if not isinstance(state, dict):
                return False

            suspended = state.get("suspended", {})
            if not isinstance(suspended, dict):
                return False

            if str(pid) in suspended:
                return False

            with TERMINATING_LOCK:
                if pid in TERMINATING_PIDS:
                    return False

            return True

        except Exception:
            return False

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
        schedule_error = _validate_task_schedule(schedule)
        if schedule_error:
            return {
                "status": "error",
                "message": schedule_error,
            }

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
        initial_watch_snap = None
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
        elif sched_type == "file":
            file_cfg = task_payload["schedule"].get("file_watch", {}) or {}
            file_path = _resolve_watch_path(str(file_cfg.get("path", "") or ""))

            if file_path is None:
                return {
                    "status": "error",
                    "message": "File Watch requires a non-empty file path.",
                }
            if not file_path.parent.is_dir():
                return {
                    "status": "error",
                    "message": f"File Watch parent directory does not exist: '{file_path.parent}'.",
                }
            if file_path.exists() and not file_path.is_file():
                return {
                    "status": "error",
                    "message": f"File Watch path is not a file: '{file_path}'.",
                }

            file_cfg["path"] = str(file_path)
            task_payload["schedule"]["file_watch"] = file_cfg
            task_payload["next_run"] = ""
        elif sched_type == "process":
            process_cfg: Dict[str, Any] = task_payload["schedule"].get("process", {}) or {}
            process_name: str = str(process_cfg.get("process_name", "") or "").strip()
            exe_contains: str = str(process_cfg.get("exe_contains", "") or "").strip()
            folder_path: str = str(process_cfg.get("folder_path", "") or "").strip()
            if not process_name and not exe_contains and not folder_path:
                return {
                    "status": "error",
                    "message": "Process task requires at least one matching field.",
                }
            initial_watch_snap = None
            task_payload["next_run"] = ""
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
            f"next_run={task_payload['next_run'] or ('event-driven' if sched_type in ('watch', 'process') else 'none')}."
        )
        self.tasks_changed.emit()
        self._arm_next_timer_threadsafe()
        self._sync_watchers_threadsafe()
        self._sync_process_trigger_provider()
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

            if (
                "schedule" in raw_updates
                and not isinstance(raw_updates["schedule"], dict)
            ):
                return {
                    "status": "error",
                    "message": "Task schedule update must be a dictionary.",
                }

            merged: Dict[str, Any] = _merge_task_updates(existing, raw_updates)

            schedule_error = _validate_task_schedule(
                merged.get("schedule")
            )
            if schedule_error:
                return {
                    "status": "error",
                    "message": schedule_error,
                }

            normalized: Dict[str, Any] = _normalize_task_payload(
                merged,
                existing_id=clean_id,
            )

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
            elif sched_type == "file":
                file_cfg = normalized["schedule"].get("file_watch", {}) or {}
                file_path = _resolve_watch_path(str(file_cfg.get("path", "") or ""))

                if file_path is None:
                    return {
                        "status": "error",
                        "message": "File Watch requires a non-empty file path.",
                    }
                if not file_path.parent.is_dir():
                    return {
                        "status": "error",
                        "message": f"File Watch parent directory does not exist: '{file_path.parent}'.",
                    }
                if file_path.exists() and not file_path.is_file():
                    return {
                        "status": "error",
                        "message": f"File Watch path is not a file: '{file_path}'.",
                    }

                file_cfg["path"] = str(file_path)
                normalized["schedule"]["file_watch"] = file_cfg
                normalized["next_run"] = ""
            elif sched_type == "process":
                process_cfg = normalized["schedule"].get("process", {}) or {}
                process_name = str(process_cfg.get("process_name", "") or "").strip()
                exe_contains = str(process_cfg.get("exe_contains", "") or "").strip()
                folder_path = str(process_cfg.get("folder_path", "") or "").strip()
                if not process_name and not exe_contains and not folder_path:
                    return {
                        "status": "error",
                        "message": "Process task requires at least one matching field.",
                    }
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
            # Reset transient condition state without clearing the active worker guard.
            runtime_state = self._runtime_state.get(clean_id)
            if runtime_state is not None:
                runtime_state["last_condition"] = False
                runtime_state["last_fired_ts"] = 0.0

            for key in list(self._process_condition_state):
                if key[0] == clean_id:
                    self._process_condition_state.pop(key, None)

            for key in list(self._process_event_fire_state):
                if key[0] == clean_id:
                    self._process_event_fire_state.pop(key, None)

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
        self._sync_process_trigger_provider()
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
            path: Path = self._task_path(clean_id)
            if path.is_file():
                try:
                    path.unlink()
                except Exception as exc:
                    return {"status": "error", "message": f"Failed deleting task file: {exc}"}

            self._tasks.pop(clean_id, None)
            self._runtime_state.pop(clean_id, None)

            for key in list(self._process_condition_state):
                if key[0] == clean_id:
                    self._process_condition_state.pop(key, None)

            for key in list(self._process_event_fire_state):
                if key[0] == clean_id:
                    self._process_event_fire_state.pop(key, None)

        logger.info(f"[TaskEngine] Deleted task '{clean_id}'.")
        self.tasks_changed.emit()
        self._arm_next_timer_threadsafe()
        self._sync_watchers_threadsafe()
        self._sync_process_trigger_provider()
        return {
            "status": "success",
            "deleted_id": clean_id,
        }

    def _dispatch_manual_process_task(
        self,
        task_id: str,
    ) -> Dict[str, Any]:
        """Manually execute a process task for every currently matching process."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return {
                    "status": "error",
                    "message": f"Task '{task_id}' not found.",
                }

            task_snapshot: Dict[str, Any] = copy.deepcopy(task)
            schedule = task_snapshot.get("schedule", {})
            if not isinstance(schedule, dict):
                return {
                    "status": "error",
                    "message": "Process task has an invalid schedule.",
                }

            if str(schedule.get("type", "")).lower() != "process":
                return {
                    "status": "error",
                    "message": "Task is not a standard process-trigger task.",
                }

            process_cfg = schedule.get("process", {})
            if not isinstance(process_cfg, dict):
                return {
                    "status": "error",
                    "message": "Process task has an invalid process configuration.",
                }

            task_name = str(task_snapshot.get("name", task_id))

        enumeration = self._process_trigger_provider._enumerate_processes()
        if enumeration is None:
            return {
                "status": "error",
                "message": "Unable to enumerate processes. Check that psutil is available.",
            }

        processes, _inaccessible_pids = enumeration
        matching_processes = [
            process
            for process in processes.values()
            if self._process_trigger_provider._matches(process, process_cfg)
        ]

        if not matching_processes:
            return {
                "status": "warning",
                "message": f"No matching process found for task '{task_id}'.",
            }

        dispatched = 0
        already_running = 0
        skipped_protected = 0
        skipped_suspended = 0
        skipped_terminating = 0
        skipped_invalid = 0

        for process in matching_processes:
            try:
                pid_value = int(process.get("pid", 0))
            except (TypeError, ValueError, OverflowError):
                skipped_invalid += 1
                continue

            process_name = str(process.get("name", "") or "")

            # Preserve the legacy watchdog's own-process and protected-name
            # exclusions before allowing any Section 3 action to execute.
            if _is_protected_process(process_name, pid_value):
                skipped_protected += 1
                continue

            # The service reads its persisted state under PROCESS_STATE_LOCK.
            process_state = load_process_guard_state()
            suspended_map = (
                process_state.get("suspended", {})
                if isinstance(process_state, dict)
                else {}
            )
            if not isinstance(suspended_map, dict):
                suspended_map = {}

            if str(pid_value) in suspended_map:
                skipped_suspended += 1
                continue

            # Read the termination set under its owning lock.
            with TERMINATING_LOCK:
                is_terminating = pid_value in TERMINATING_PIDS

            if is_terminating:
                skipped_terminating += 1
                continue

            event_ctx: Dict[str, Any] = {
                "event_type": "manual_process",
                "task_id": task_id,
                "task_name": task_name,
                "process": copy.deepcopy(process),
            }

            identity = self._get_process_event_identity(event_ctx)
            if identity is None:
                continue

            pid, create_time = identity
            inflight_key = (task_id, pid, create_time)

            with self._lock:
                if inflight_key in self._process_event_inflight:
                    already_running += 1
                    continue

                self._process_event_inflight.add(inflight_key)

            try:
                runnable = _TaskExecutionRunnable(
                    self,
                    task_id,
                    bypass_condition=True,
                    event_ctx=event_ctx,
                    process_event=True,
                )
                QThreadPool.globalInstance().start(runnable)
                dispatched += 1
            except Exception as exc:
                with self._lock:
                    self._process_event_inflight.discard(inflight_key)

                logger.exception(
                    f"[TaskEngine] Manual process dispatch failed "
                    f"for task '{task_id}', PID {pid}: {exc}"
                )
                return {
                    "status": "error",
                    "message": (
                        f"Dispatched {dispatched} process worker(s), "
                        f"but another dispatch failed: {exc}"
                    ),
                }

        skipped_total = (
            skipped_protected
            + skipped_suspended
            + skipped_terminating
            + skipped_invalid
        )

        skip_details = []
        if skipped_protected:
            skip_details.append(f"{skipped_protected} protected")
        if skipped_suspended:
            skip_details.append(f"{skipped_suspended} suspended")
        if skipped_terminating:
            skip_details.append(f"{skipped_terminating} terminating")
        if skipped_invalid:
            skip_details.append(f"{skipped_invalid} invalid identity")
        if already_running:
            skip_details.append(f"{already_running} already being handled")

        if dispatched:
            message = (
                f"Triggered task '{task_id}' for {dispatched} matching "
                f"process(es) in background worker(s)."
            )
            if skip_details:
                message += " Skipped: " + ", ".join(skip_details) + "."
            return {"status": "success", "message": message}

        if skipped_total or already_running:
            message = (
                f"No eligible process was dispatched for task '{task_id}'."
            )
            if skip_details:
                message += " Skipped: " + ", ".join(skip_details) + "."
            return {"status": "warning", "message": message}

        return {
            "status": "warning",
            "message": (
                f"No valid matching process identity found for task '{task_id}'."
            ),
        }

    def run_task_now(self, task_id: str) -> Dict[str, Any]:
        # Immediately executes a task in a background QThreadPool worker.
        clean_id: str = str(task_id or "").strip()
        with self._lock:
            task = self._tasks.get(clean_id)
            if task is None:
                return {"status": "error", "message": f"Task '{clean_id}' not found."}
            sched_type: str = str(task.get("schedule", {}).get("type", "")).lower()

        if sched_type == "file":
            started = self._dispatch_file_watch_worker(
                clean_id,
                event_type="manual",
                bypass_condition=True,
            )
            if not started:
                return {
                    "status": "warning",
                    "message": "File Watch task could not be queued.",
                }
            return {
                "status": "success",
                "message": (
                    f"Triggered File Watch task '{clean_id}' "
                    "in background worker."
                ),
            }

        if sched_type == "watch":
            started = self._dispatch_watch_worker(
                clean_id,
                force_existing=True,
                bypass_condition=True,
            )
            if not started:
                return {"status": "warning", "message": "Watch task is already scanning."}
            return {
                "status": "success",
                "message": f"Scanning watched folder for task '{clean_id}' in background worker.",
            }

        if sched_type == "process":
            return self._dispatch_manual_process_task(clean_id)

        started = self._dispatch_task_worker(clean_id, bypass_condition=True)
        if not started:
            return {"status": "warning", "message": "Task is already running."}
        return {
            "status": "success",
            "message": f"Triggered task '{clean_id}' in background worker.",
        }


# Global singleton instance shared across app startup, Settings UI, Memory Engine, and LLM tools
task_engine: TaskEngine = TaskEngine()
