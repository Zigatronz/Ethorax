from __future__ import annotations

from extensions.process_guard.internal.actions import (
    clear_all_history,
    delete_rule,
    get_history_entries,
    notify_and_record,
    resume_processes,
    save_or_update_rule,
    toggle_rule,
)
from extensions.process_guard.internal.constants import EXT_ID, EXT_NAME
from extensions.process_guard.internal.storage import (
    ensure_userdata_dir,
    load_history,
    load_rules,
    load_state,
)
from extensions.process_guard.internal.watchdog import (
    get_watchdog_status,
    is_watchdog_running,
    start_watchdog,
    stop_watchdog,
)

__all__ = [
    "EXT_ID",
    "EXT_NAME",
    "clear_all_history",
    "delete_rule",
    "ensure_userdata_dir",
    "get_history_entries",
    "get_watchdog_status",
    "is_watchdog_running",
    "load_history",
    "load_rules",
    "load_state",
    "notify_and_record",
    "resume_processes",
    "save_or_update_rule",
    "start_watchdog",
    "stop_watchdog",
    "toggle_rule",
]
