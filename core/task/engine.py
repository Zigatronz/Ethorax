from __future__ import annotations
import copy
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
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
from core.task.watch import (
    _ATOMIC_SAVE_GRACE_SEC,
    _extract_task_move_destinations,
    _file_matches_watch_filter,
    _render_template_value,
    _render_watch_action_args,
    _resolve_watch_path,
    _scan_watch_dir_snapshot,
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
