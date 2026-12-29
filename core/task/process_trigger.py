from __future__ import annotations

import os
import threading
import time
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from core.logger import logger


ProcessIdentity = Tuple[int, float]


class ProcessTriggerProvider:
    """Detect process starts and sample active matching process instances."""

    POLL_INTERVAL_SECONDS: float = 5.0
    SAMPLE_INTERVAL_SECONDS: float = 1.0

    def __init__(
        self,
        on_trigger: Callable[[Dict[str, Any]], None],
    ) -> None:
        self._on_trigger = on_trigger
        self._lock = threading.RLock()
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

    @staticmethod
    def _task_signature(
        config: Dict[str, Any],
    ) -> Tuple[str, str, str, bool]:
        folder = str(config.get("folder_path", "") or "").strip()
        normalized_folder = (
            os.path.normcase(os.path.abspath(folder))
            if folder else ""
        )
        return (
            str(config.get("process_name", "") or "").strip().lower(),
            str(config.get("exe_contains", "") or "").strip().lower(),
            normalized_folder,
            bool(config.get("process_existing", False)),
        )

    @staticmethod
    def _matches(
        process: Dict[str, Any],
        config: Dict[str, Any],
    ) -> bool:
        target_name = str(config.get("process_name", "") or "").strip().lower()
        exe_contains = str(config.get("exe_contains", "") or "").strip().lower()
        folder = str(config.get("folder_path", "") or "").strip()

        process_name = str(process.get("name", "") or "").strip().lower()
        executable = str(process.get("exe", "") or "").strip()

        if target_name and process_name != target_name:
            return False

        if exe_contains and exe_contains not in executable.lower():
            return False

        if folder:
            if not executable:
                return False
            try:
                target_folder = os.path.normcase(os.path.abspath(folder))
                executable_path = os.path.normcase(os.path.abspath(executable))
                if os.path.commonpath(
                    [target_folder, executable_path]
                ) != target_folder:
                    return False
            except (OSError, ValueError):
                return False

        return bool(target_name or exe_contains or folder)

    @staticmethod
    def _enumerate_processes(
    ) -> Optional[
        Tuple[Dict[ProcessIdentity, Dict[str, Any]], Set[int]]
    ]:
        """Return process metadata and PIDs whose metadata was inaccessible."""
        from core.tools.process_tools import _import_psutil

        psutil = _import_psutil()
        if psutil is None:
            return None

        processes: Dict[ProcessIdentity, Dict[str, Any]] = {}
        inaccessible_pids: Set[int] = set()

        try:
            for proc in psutil.process_iter(
                attrs=["pid", "name", "exe", "username", "create_time"]
            ):
                try:
                    info = proc.info

                    if not isinstance(info, dict):
                        continue

                    raw_pid = info.get("pid")
                    raw_create_time = info.get("create_time")

                    if (
                        not isinstance(raw_pid, int)
                        or isinstance(raw_pid, bool)
                    ):
                        continue

                    if not isinstance(raw_create_time, (int, float)):
                        continue

                    pid = int(raw_pid)
                    try:
                        create_time = float(raw_create_time)
                    except (TypeError, ValueError, OverflowError):
                        continue

                    if (
                        pid <= 0
                        or not math.isfinite(create_time)
                        or create_time <= 0
                    ):
                        continue

                    name = str(info.get("name") or "").strip()
                    executable = str(info.get("exe") or "").strip()
                    username = str(info.get("username") or "").strip()

                    folder = (
                        str(Path(executable).parent)
                        if executable else ""
                    )

                    identity: ProcessIdentity = (pid, create_time)
                    processes[identity] = {
                        "pid": pid,
                        "create_time": create_time,
                        "name": name,
                        "exe": executable,
                        "folder": folder,
                        "username": username,
                    }

                except psutil.AccessDenied:
                    try:
                        pid = int(proc.pid)
                        if pid > 0:
                            inaccessible_pids.add(pid)
                    except (
                        AttributeError, TypeError, ValueError, OSError
                    ):
                        pass
                    continue

                except OSError:
                    try:
                        pid = int(proc.pid)
                        if pid > 0:
                            inaccessible_pids.add(pid)
                    except (
                        AttributeError, TypeError, ValueError, OSError
                    ):
                        pass
                    continue

                except (
                    psutil.NoSuchProcess,
                    psutil.ZombieProcess,
                    TypeError,
                    ValueError,
                ):
                    continue

        except Exception as exc:
            logger.debug(
                f"[ProcessTrigger] Process enumeration failed: {exc}"
            )
            return None

        return processes, inaccessible_pids

    def refresh(self, tasks: List[Dict[str, Any]]) -> None:
        updated: Dict[str, Dict[str, Any]] = {}

        for task in tasks:
            if not isinstance(task, dict):
                continue
            if not bool(task.get("enabled", True)):
                continue

            schedule = task.get("schedule", {})
            if not isinstance(schedule, dict):
                continue
            if str(schedule.get("type", "")).lower() != "process":
                continue

            config = schedule.get("process", {})
            if not isinstance(config, dict):
                continue

            task_id = str(task.get("id", "") or "").strip()
            if not task_id:
                continue

            updated[task_id] = {
                "task_id": task_id,
                "task_name": str(task.get("name", task_id)),
                "config": dict(config),
                "signature": self._task_signature(config),
            }

        with self._lock:
            previous = self._tasks

            for task_id, entry in updated.items():
                old_entry = previous.get(task_id)
                if (
                    old_entry is not None
                    and old_entry.get("signature") == entry["signature"]
                ):
                    entry["seen"] = old_entry.get("seen")
                    entry["active"] = dict(
                        old_entry.get("active", {})
                    )
                    entry["inaccessible_pids"] = set(
                        old_entry.get("inaccessible_pids", set())
                    )
                else:
                    entry["seen"] = None
                    entry["active"] = {}
                    entry["inaccessible_pids"] = set()

            self._tasks = updated

        self._wake_event.set()

    def start(self, tasks: List[Dict[str, Any]]) -> None:
        self.refresh(tasks)

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return

            self._stop_event.clear()
            self._wake_event.set()
            self._thread = threading.Thread(
                target=self._run,
                name="EthoraxProcessTrigger",
                daemon=True,
            )
            self._thread.start()

        logger.info(
            "[ProcessTrigger] Provider started "
            f"(poll={self.POLL_INTERVAL_SECONDS}s)."
        )

    def stop(self, timeout: Optional[float] = None) -> None:
        self._stop_event.set()
        self._wake_event.set()

        timeout_seconds = (
            self.POLL_INTERVAL_SECONDS + 2.0
            if timeout is None
            else max(0.0, float(timeout))
        )

        with self._lock:
            thread = self._thread

        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_seconds)

        with self._lock:
            if self._thread is thread:
                if thread is None or not thread.is_alive():
                    self._thread = None
                    for entry in self._tasks.values():
                        entry["seen"] = None
                        entry["active"] = {}
                else:
                    logger.warning(
                        "[ProcessTrigger] Provider thread remains active "
                        f"after its {timeout_seconds:.3f}s join allowance."
                    )

        logger.info(
            "[ProcessTrigger] Provider stop requested "
            f"(join allowance={timeout_seconds:.3f}s)."
        )

    def _run(self) -> None:
        next_discovery = 0.0
        next_sample = time.monotonic() + self.SAMPLE_INTERVAL_SECONDS
        last_discovery_succeeded = False

        while not self._stop_event.is_set():
            now = time.monotonic()

            if self._wake_event.is_set():
                self._wake_event.clear()
                next_discovery = 0.0
                next_sample = (
                    time.monotonic() + self.SAMPLE_INTERVAL_SECONDS
                )
                last_discovery_succeeded = False

            if now >= next_discovery:
                last_discovery_succeeded = self._poll_once()
                next_discovery = (
                    time.monotonic() + self.POLL_INTERVAL_SECONDS
                )

                if last_discovery_succeeded:
                    next_sample = (
                        time.monotonic() + self.SAMPLE_INTERVAL_SECONDS
                    )

            now = time.monotonic()

            # Never sample stale active-process metadata after a failed
            # discovery. Sampling resumes only after a successful refresh.
            if (
                last_discovery_succeeded
                and now >= next_sample
            ):
                self._emit_samples()
                next_sample = now + self.SAMPLE_INTERVAL_SECONDS

            wait_until = (
                min(next_discovery, next_sample)
                if last_discovery_succeeded
                else next_discovery
            )
            wait_seconds = max(0.05, wait_until - time.monotonic())
            self._wake_event.wait(wait_seconds)
    def _poll_once(self) -> bool:
        enumeration = self._enumerate_processes()
        if enumeration is None:
            return False

        processes, inaccessible_pids = enumeration
        current_identities: Set[ProcessIdentity] = set(processes)
        events: List[Dict[str, Any]] = []

        with self._lock:
            for entry in self._tasks.values():
                config = entry["config"]

                matching = {
                    identity: process
                    for identity, process in processes.items()
                    if self._matches(process, config)
                }

                seen = entry.get("seen")
                active = entry.setdefault("active", {})

                if seen is None:
                    # Establish a baseline from accessible processes.
                    # Unknown PIDs are tracked separately so they do not
                    # block monitoring of all other processes.
                    entry["seen"] = set(matching)
                    entry["inaccessible_pids"] = set(inaccessible_pids)

                    if bool(config.get("process_existing", False)):
                        active.update(matching)
                        for process in matching.values():
                            events.append(
                                self._make_event(entry, process)
                            )
                    continue

                previous_inaccessible = entry.get(
                    "inaccessible_pids", set()
                )

                # If a previously inaccessible PID becomes inspectable,
                # do not mistake it for a new process unless
                # process_existing explicitly requests existing processes.
                newly_accessible = {
                    identity
                    for identity in matching
                    if identity[0] in previous_inaccessible
                }

                if not bool(config.get("process_existing", False)):
                    seen.update(newly_accessible)

                entry["inaccessible_pids"] = set(inaccessible_pids)

                # Preserve identities whose PIDs could not be inspected.
                # Inaccessibility is not proof that a process has exited.
                confirmed_identities = current_identities | {
                    identity
                    for identity in seen
                    if identity[0] in inaccessible_pids
                }
                seen.intersection_update(confirmed_identities)

                # Remove only processes confirmed absent or no longer matching.
                for identity in list(active):
                    if (
                        identity not in matching
                        and identity[0] not in inaccessible_pids
                    ):
                        old_process = active.pop(identity, None)
                        if old_process is not None:
                            events.append(
                                self._make_exit_event(entry, old_process)
                            )

                for identity, process in matching.items():
                    if identity in active:
                        # Refresh metadata during each successful discovery.
                        active[identity] = process
                        continue

                    if identity in seen:
                        # Existing processes are not activated when
                        # process_existing is disabled.
                        continue

                    seen.add(identity)
                    active[identity] = process
                    events.append(self._make_event(entry, process))

        self._dispatch_events(events)
        return True

    def _emit_samples(self) -> None:
        events: List[Dict[str, Any]] = []

        with self._lock:
            for entry in self._tasks.values():
                active = entry.get("active", {})
                for process in active.values():
                    events.append(self._make_sample_event(entry, process))

        self._dispatch_events(events)

    def _dispatch_events(
        self,
        events: List[Dict[str, Any]],
    ) -> None:
        for event in events:
            if self._stop_event.is_set():
                break
            try:
                self._on_trigger(event)
            except Exception as exc:
                logger.exception(
                    f"[ProcessTrigger] Event callback failed: {exc}"
                )

    @staticmethod
    def _make_event(
        entry: Dict[str, Any],
        process: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "event_type": "process_started",
            "task_id": entry["task_id"],
            "task_name": entry["task_name"],
            "process": dict(process),
        }

    @staticmethod
    def _make_sample_event(
        entry: Dict[str, Any],
        process: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "event_type": "process_sample",
            "task_id": entry["task_id"],
            "task_name": entry["task_name"],
            "process": dict(process),
        }

    @staticmethod
    def _make_exit_event(
        entry: Dict[str, Any],
        process: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "event_type": "process_exited",
            "task_id": entry["task_id"],
            "task_name": entry["task_name"],
            "process": dict(process),
        }
