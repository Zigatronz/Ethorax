from __future__ import annotations
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.logger import logger
from core.notification import notification_manager
from core.prompt_overlay import prompt_overlay
from extensions.musicbee_playlists.internal.engine import (
    load_extension_config,
    run_batch_playlists,
    scan_playlist_files,
)


_window_instance: Optional[Any] = None


def on_active() -> None:
    logger.info("MusicBee & xAutoPF Playlists extension activated.")


def on_deactive() -> None:
    global _window_instance
    if _window_instance is not None:
        try:
            _window_instance.stop_worker()
            _window_instance.close()
        except Exception as exc:
            logger.debug(f"[musicbee_playlists] Window cleanup error: {exc}")
        _window_instance = None
    logger.info("MusicBee & xAutoPF Playlists extension deactivated.")


def open_musicbee_playlists() -> Dict[str, Any]:
    global _window_instance
    try:
        from extensions.musicbee_playlists.gui import MusicBeePlaylistsDialog

        if _window_instance is None:
            _window_instance = MusicBeePlaylistsDialog()
        _window_instance.show()
        _window_instance.raise_()
        _window_instance.activateWindow()
        return {
            "status": "success",
            "message": "Opened MusicBee & xAutoPF Playlists window.",
        }
    except Exception as exc:
        logger.error(f"[musicbee_playlists] Failed to open GUI: {exc}")
        return {
            "status": "error",
            "message": f"Failed to open MusicBee & xAutoPF Playlists window: {exc}",
        }


def _prompt_overlay_conflict_resolver(out_path: Path) -> str:
    done_evt: threading.Event = threading.Event()
    holder: Dict[str, str] = {"choice": "skip"}

    def _on_choice(ans: str) -> None:
        clean: str = str(ans or "").strip().lower().replace(" ", "_")
        if clean in ("overwrite", "skip", "overwrite_all", "skip_all"):
            holder["choice"] = clean
        done_evt.set()

    def _on_dismiss() -> None:
        holder["choice"] = "skip"
        done_evt.set()

    prompt_overlay.enqueue_dialog(
        question=f"File already exists: {out_path.name}. Choose action:",
        options=["overwrite", "skip", "overwrite_all", "skip_all"],
        callback=_on_choice,
        on_dismiss_callback=_on_dismiss,
        show_all_on_empty=True,
        placeholder="Select overwrite, skip, overwrite_all, or skip_all...",
    )
    done_evt.wait()
    return holder["choice"]


def run_musicbee_batch() -> Dict[str, Any]:
    try:
        cfg: Dict[str, Any] = load_extension_config()
        playlists_folder: str = str(cfg.get("playlists_folder", "")).strip()
        export_dir: str = str(cfg.get("export_m3u_folder", "")).strip()
        xml_path: str = str(cfg.get("itunes_xml_path", "")).strip()
        music_dir: str = str(cfg.get("music_root_folder", "")).strip()
        policy: str = str(cfg.get("conflict_policy", "ask")).strip().lower()

        if not playlists_folder or not os.path.isdir(playlists_folder):
            msg = "Playlists Folder is not configured or does not exist. Open MusicBee & xAutoPF Playlists Settings first."
            notification_manager.notify("MusicBee Batch Error", msg, level="error")
            return {"status": "error", "message": msg}
        if not export_dir:
            msg = "Export M3U Folder is not configured. Open MusicBee & xAutoPF Playlists Settings first."
            notification_manager.notify("MusicBee Batch Error", msg, level="error")
            return {"status": "error", "message": msg}

        items: List[Dict[str, str]] = scan_playlist_files(playlists_folder)
        if not items:
            msg = f"No .xautopf or .m3u files found in '{playlists_folder}'."
            notification_manager.notify("MusicBee Batch", msg, level="warning")
            return {"status": "error", "message": msg}

        result: Dict[str, Any] = run_batch_playlists(
            items=items,
            xml_path=xml_path,
            music_dir=music_dir,
            export_dir=export_dir,
            conflict_policy=policy,
            conflict_resolver=_prompt_overlay_conflict_resolver,
        )
        notification_manager.notify(
            title="MusicBee Batch Export",
            message=str(result.get("message", "Batch completed.")),
            level="notify" if result.get("status") == "success" else "error",
        )
        return result
    except Exception as exc:
        logger.error(f"[musicbee_playlists] run_musicbee_batch failed: {exc}")
        notification_manager.notify("MusicBee Batch Error", str(exc), level="error")
        return {"status": "error", "message": str(exc)}


def execute(**kwargs: Any) -> Dict[str, Any]:
    return open_musicbee_playlists()


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
