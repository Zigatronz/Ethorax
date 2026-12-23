from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List

from core.tools.process_tools import (
    LEGACY_PROCESS_GUARD_DIR,
    ensure_process_guard_data_dir,
    load_process_guard_history,
    load_process_guard_state,
    migrate_legacy_process_guard_files,
    resume_process_tool,
)














def is_process_guard_running() -> bool:
    """Compatibility API: the legacy background monitor has been retired."""
    return False




def convert_legacy_process_guard_rules() -> List[Dict[str, Any]]:
    """Convert legacy process-guard rules into standard process-trigger tasks."""
    migrate_legacy_process_guard_files()

    legacy_rules_path: Path = LEGACY_PROCESS_GUARD_DIR / "rules.json"
    if not legacy_rules_path.is_file():
        return []

    migrated_marker: Path = (
        ensure_process_guard_data_dir() / ".rules_migrated"
    )
    if migrated_marker.is_file():
        return []

    raw: Any = json.loads(
        legacy_rules_path.read_text(encoding="utf-8")
    )
    raw_rules: Any = raw.get("rules", []) if isinstance(raw, dict) else []

    converted: List[Dict[str, Any]] = []

    for rule in list(raw_rules or []):
        if not isinstance(rule, dict):
            continue

        r_id: str = (
            str(rule.get("id", "")).strip()
            or f"pg_{int(time.time())}"
        )
        r_name: str = str(
            rule.get("name") or rule.get("process_name") or r_id
        ).strip()

        process_name: str = str(
            rule.get("process_name", "") or ""
        ).strip()
        exe_contains: str = str(
            rule.get("exe_contains", "") or ""
        ).strip()
        folder_path: str = str(
            rule.get("folder_path", "") or ""
        ).strip()

        no_net_seconds: int = max(
            0, int(rule.get("no_net_seconds", 300) or 0)
        )
        idle_seconds: int = max(
            0, int(rule.get("idle_seconds", 0) or 0)
        )
        min_cpu_pct: float = max(
            0.0, float(rule.get("min_cpu_pct", 0.0) or 0.0)
        )

        action: str = str(
            rule.get("action", "suspend") or "suspend"
        ).strip().lower()

        condition_items: List[Dict[str, Any]] = []

        if idle_seconds > 0:
            condition_items.append({
                "type": "user_idle",
                "enabled": True,
                "operator": ">=",
                "target_value": str(idle_seconds),
            })

        if min_cpu_pct > 0:
            condition_items.append({
                "type": "process_cpu",
                "enabled": True,
                "operator": ">=",
                "target_value": str(min_cpu_pct),
                "sample_count": 3,
            })

        if no_net_seconds > 0:
            condition_items.append({
                "type": "process_no_network",
                "enabled": True,
                "operator": ">=",
                "target_value": str(no_net_seconds),
                "sample_count": 3,
            })

        if action == "suspend":
            tool_name: str = "suspend_process"
            tool_args: Dict[str, Any] = {
                "pid": "{{process.pid}}",
                "create_time": "{{process.create_time}}",
                "auto_resume": bool(rule.get("auto_resume", False)),
            }
        else:
            tool_name = "close_process"
            tool_args = {
                "pid": "{{process.pid}}",
                "create_time": "{{process.create_time}}",
                "grace_seconds": max(
                    1, int(rule.get("grace_seconds", 30) or 30)
                ),
            }

        task_dict: Dict[str, Any] = {
            "id": f"task_pg_{r_id}" if not r_id.startswith("task_") else r_id,
            "name": f"[Process Guard] {r_name}",
            "enabled": bool(rule.get("enabled", True)),
            "auto_disable_on_fire": False,
            "schedule": {
                "type": "process",
                "process": {
                    "process_name": process_name,
                    "exe_contains": exe_contains,
                    "folder_path": folder_path,
                    "process_existing": True,
                },
            },
            "condition": (
                {
                    "operator": "AND",
                    "items": condition_items,
                }
                if condition_items else None
            ),
            "fire_policy": {
                "mode": "cooldown",
                "cooldown_sec": 60,
            },
            "process": {
                "mode": "direct",
                "direct_actions": [{
                    "tool_name": tool_name,
                    "tool_args": tool_args,
                }],
                "steps": [],
                "slm_prompt": "",
                "allowed_tools": [tool_name],
            },
        }
        converted.append(task_dict)

    return converted


def mark_legacy_process_guard_rules_migrated() -> None:
    """Commit migration only after all converted tasks are persisted."""
    legacy_rules_path: Path = LEGACY_PROCESS_GUARD_DIR / "rules.json"
    if not legacy_rules_path.is_file():
        return

    marker: Path = ensure_process_guard_data_dir() / ".rules_migrated"
    if marker.is_file():
        return

    temporary_marker: Path = marker.with_suffix(".tmp")
    temporary_marker.write_text("1\n", encoding="utf-8")
    temporary_marker.replace(marker)
def get_process_guard_summary() -> Dict[str, Any]:
    """Return suspended-process recovery state and recent history."""
    state: Dict[str, Any] = load_process_guard_state()
    suspended_raw = state.get("suspended", {})
    suspended_list: List[Dict[str, Any]] = (
        list(suspended_raw.values())
        if isinstance(suspended_raw, dict)
        else []
    )
    return {
        "running": False,
        "active_rules": 0,
        "suspended_count": len(suspended_list),
        "suspended": suspended_list,
        "history": load_process_guard_history(limit=25),
    }


__all__ = [
    "convert_legacy_process_guard_rules",
    "get_process_guard_summary",
    "is_process_guard_running",
    "resume_process_tool",
]
