from __future__ import annotations

from typing import Any, Dict, Optional

from core.logger import logger
from extensions.process_guard.internal.actions import (
    delete_rule,
    get_history_entries,
    resume_processes,
    save_or_update_rule,
    toggle_rule,
)
from extensions.process_guard.internal.constants import EXT_NAME
from extensions.process_guard.internal.storage import ensure_userdata_dir, load_rules
from extensions.process_guard.internal.watchdog import (
    get_watchdog_status,
    start_watchdog,
    stop_watchdog,
)


_window_instance: Optional[Any] = None


def on_active() -> None:
    ensure_userdata_dir()
    start_watchdog(notify=False)
    logger.info(f"{EXT_NAME} activated.")


def on_deactive() -> None:
    global _window_instance
    stop_watchdog(notify=False)
    if _window_instance is not None:
        try:
            _window_instance.close()
        except Exception as exc:
            logger.debug(f"[{EXT_NAME}] Closing GUI on deactivate warning: {exc}")
        _window_instance = None
    logger.info(f"{EXT_NAME} deactivated.")


def open_process_guard_gui(**kwargs: Any) -> Dict[str, Any]:
    global _window_instance
    _ = kwargs
    try:
        from extensions.process_guard.gui import ProcessGuardDialog

        if _window_instance is None:
            _window_instance = ProcessGuardDialog()
        _window_instance.show()
        _window_instance.raise_()
        _window_instance.activateWindow()
        _window_instance.refresh_all()
        return {
            "status": "success",
            "message": "Opened Process Guard management window.",
        }
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] Failed to open GUI: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed to open Process Guard GUI: {exc}"}


def process_guard_status(**kwargs: Any) -> Dict[str, Any]:
    _ = kwargs
    try:
        return get_watchdog_status()
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] Status error: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def process_guard_list_rules(**kwargs: Any) -> Dict[str, Any]:
    _ = kwargs
    try:
        rules = load_rules()
        return {
            "status": "success",
            "count": len(rules),
            "rules": rules,
        }
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] List rules error: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def process_guard_get_history(limit: int = 30, **kwargs: Any) -> Dict[str, Any]:
    _ = kwargs
    try:
        return get_history_entries(limit=limit)
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] History error: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def process_guard_save_rule(
    name: str,
    process_name: str,
    action: str,
    rule_id: str = "",
    exe_contains: str = "",
    folder_path: str = "",
    no_net_seconds: int = 300,
    idle_seconds: int = 0,
    min_cpu_pct: float = 0.0,
    auto_resume: bool = False,
    grace_seconds: int = 30,
    enabled: bool = True,
    **kwargs: Any,
) -> Dict[str, Any]:
    _ = kwargs
    try:
        return save_or_update_rule(
            name=name,
            process_name=process_name,
            action=action,
            rule_id=rule_id,
            exe_contains=exe_contains,
            folder_path=folder_path,
            no_net_seconds=no_net_seconds,
            idle_seconds=idle_seconds,
            min_cpu_pct=min_cpu_pct,
            auto_resume=auto_resume,
            grace_seconds=grace_seconds,
            enabled=enabled,
        )
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] Save rule error: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def process_guard_delete_rule(rule_id: str, **kwargs: Any) -> Dict[str, Any]:
    _ = kwargs
    try:
        return delete_rule(rule_id=rule_id)
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] Delete rule error: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def process_guard_toggle_rule(rule_id: str, enabled: bool, **kwargs: Any) -> Dict[str, Any]:
    _ = kwargs
    try:
        return toggle_rule(rule_id=rule_id, enabled=enabled)
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] Toggle rule error: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def resume_suspended_processes(
    process_name: str = "",
    pid: Optional[int] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    _ = kwargs
    try:
        return resume_processes(process_name=process_name, pid=pid, reason="manual")
    except Exception as exc:
        logger.error(f"[{EXT_NAME}] Resume error: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def execute(**kwargs: Any) -> Dict[str, Any]:
    return process_guard_status(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
