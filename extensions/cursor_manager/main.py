from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from core.logger import logger
from core.notification import notification_manager

from .internal.backend import apply_pack, reset_cursors
from .internal.storage import (
    ensure_storage,
    import_cursor_files,
    list_packs,
    load_config,
    sanitize_pack_name,
    set_slot_override,
)

_window_instance: Optional[Any] = None


def on_active() -> None:
    try:
        ensure_storage()
        config = load_config()
        active_pack = str(config.get("active_pack") or "").strip()
        auto_apply = bool(config.get("auto_apply_on_startup", True))
        if auto_apply and active_pack:
            result = apply_pack(active_pack)
            if result.get("status") == "success":
                logger.info(f"Cursor Manager auto-applied pack '{active_pack}'.")
            else:
                logger.warning(f"Cursor Manager startup auto-apply skipped: {result.get('message')}")
        logger.info("Cursor Manager activated.")
    except Exception as exc:
        logger.error(f"Cursor Manager on_active error: {exc}")


def on_deactive() -> None:
    global _window_instance
    try:
        if _window_instance is not None:
            _window_instance.close()
            _window_instance = None
        logger.info("Cursor Manager deactivated.")
    except Exception as exc:
        logger.error(f"Cursor Manager on_deactive error: {exc}")


def cursor_list() -> Dict[str, Any]:
    try:
        ensure_storage()
        config = load_config()
        packs = list_packs()
        return {
            "status": "success",
            "active_pack": config.get("active_pack", ""),
            "auto_apply_on_startup": bool(config.get("auto_apply_on_startup", True)),
            "packs": packs,
        }
    except Exception as exc:
        logger.error(f"cursor_list error: {exc}")
        return {"status": "error", "message": str(exc)}


def cursor_apply(pack_name: str = "") -> Dict[str, Any]:
    try:
        ensure_storage()
        target = sanitize_pack_name(pack_name) if pack_name else str(load_config().get("active_pack") or "")
        if not target:
            return {
                "status": "error",
                "message": "No pack_name provided and no active cursor pack is configured.",
            }
        result = apply_pack(target)
        if result.get("status") == "success":
            notification_manager.notify(
                "Cursor Manager",
                f"Applied {result.get('applied_count', 0)} cursor(s) from '{target}'.",
                level="notify",
            )
        return result
    except Exception as exc:
        logger.error(f"cursor_apply error: {exc}")
        return {"status": "error", "message": str(exc)}


def cursor_change(
    pack_name: str = "",
    slot: str = "",
    file_path: str = "",
) -> Dict[str, Any]:
    try:
        ensure_storage()
        config = load_config()
        target_pack = sanitize_pack_name(pack_name) if pack_name else str(config.get("active_pack") or "")
        if not target_pack:
            return {
                "status": "error",
                "message": "Specify a pack_name to switch to or modify.",
            }

        if slot and file_path:
            src = Path(file_path).expanduser()
            if not src.exists() or not src.is_file():
                return {"status": "error", "message": f"Cursor file not found: {file_path}"}
            imported = import_cursor_files(target_pack, [src])
            if not imported:
                return {"status": "error", "message": "File must be a .cur or .ani cursor file."}
            set_slot_override(target_pack, slot.upper().strip(), imported[0])

        return cursor_apply(pack_name=target_pack)
    except Exception as exc:
        logger.error(f"cursor_change error: {exc}")
        return {"status": "error", "message": str(exc)}


def cursor_reset() -> Dict[str, Any]:
    try:
        ensure_storage()
        result = reset_cursors()
        if result.get("status") == "success":
            notification_manager.notify(
                "Cursor Manager",
                str(result.get("message", "Restored default system cursors.")),
                level="notify",
            )
        return result
    except Exception as exc:
        logger.error(f"cursor_reset error: {exc}")
        return {"status": "error", "message": str(exc)}


def cursor_open_gui() -> Dict[str, Any]:
    global _window_instance
    try:
        from .gui import CursorManagerDialog

        ensure_storage()
        if _window_instance is None or not _window_instance.isVisible():
            _window_instance = CursorManagerDialog()
        _window_instance.show()
        _window_instance.raise_()
        _window_instance.activateWindow()
        return {"status": "success", "message": "Cursor Manager GUI opened."}
    except Exception as exc:
        logger.error(f"cursor_open_gui error: {exc}")
        return {"status": "error", "message": str(exc)}


def execute(**kwargs: Any) -> Dict[str, Any]:
    return cursor_open_gui()


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
