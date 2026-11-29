from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication

from core.dependencies import notify_missing_dependency
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager

EXT_ID: str = "incremental_image_downloader"
EXT_NAME: str = "Incremental Image Downloader"


class _GuiThreadDispatcher(QObject):
    dispatch_requested: Signal = Signal(object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.dispatch_requested.connect(self._execute, Qt.ConnectionType.QueuedConnection)

    def _execute(self, fn: Any) -> None:
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                logger.error(f"[{EXT_ID}] GUI thread dispatch error: {exc}")


_dispatcher: Optional[_GuiThreadDispatcher] = None
_window_instance: Optional[Any] = None
_cancel_event: threading.Event = threading.Event()


def _run_on_gui_thread(fn: Callable[[], None]) -> bool:
    # Marshals Qt widget operations safely onto the main QApplication thread
    global _dispatcher
    app = QApplication.instance()
    if app is None:
        return False
    if _dispatcher is None:
        _dispatcher = _GuiThreadDispatcher()
    gui_thread = app.thread()
    if _dispatcher.thread() != gui_thread:
        _dispatcher.moveToThread(gui_thread)
    _dispatcher.dispatch_requested.emit(fn)
    return True


def _check_dependencies() -> Optional[str]:
    try:
        spec = importlib.util.find_spec("requests")
    except Exception:
        spec = None
    if spec is None:
        notify_missing_dependency("requests", EXT_NAME)
        return f"Missing required library 'requests' for {EXT_NAME}. Run: pip install requests"
    return None


def _resolve_output_dir(output_dir: Optional[str]) -> Path:
    raw: str = str(output_dir or "").strip()
    target: Path = Path(raw).resolve() if raw else (get_userdata_path(EXT_ID) / "downloads")
    target.mkdir(parents=True, exist_ok=True)
    return target


def on_active() -> None:
    # Lifecycle hook called when the extension is enabled or on Ethorax startup
    try:
        _cancel_event.clear()
        downloads_dir: Path = get_userdata_path(EXT_ID) / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"{EXT_NAME} activated (default downloads: {downloads_dir}).")
    except Exception as exc:
        logger.error(f"Failed activating {EXT_NAME}: {exc}")


def on_deactive() -> None:
    # Lifecycle hook called when the extension is disabled, reloaded, or on Ethorax exit
    global _window_instance
    try:
        _cancel_event.set()
        if _window_instance is not None:
            win_ref = _window_instance
            _window_instance = None

            def _close_win() -> None:
                try:
                    win_ref.cancel_active_work()
                    win_ref.close()
                except RuntimeError:
                    return

            _run_on_gui_thread(_close_win)
        logger.info(f"{EXT_NAME} deactivated.")
    except Exception as exc:
        logger.error(f"Failed deactivating {EXT_NAME}: {exc}")


def open_incremental_image_downloader(
    url_template: Optional[str] = None,
    start_index: Optional[int] = None,
    end_index: Optional[int] = None,
    zero_pad: Optional[int] = None,
    output_dir: Optional[str] = None,
    auto_start: bool = False,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool function matched directly by function.name in extension.json
    _ = kwargs
    try:
        dep_err: Optional[str] = _check_dependencies()
        if dep_err is not None:
            return {"status": "error", "message": dep_err}

        resolved_dir: Path = _resolve_output_dir(output_dir)

        def _launch() -> None:
            global _window_instance
            from extensions.incremental_image_downloader.gui import (
                IncrementalImageDownloaderWindow,
            )

            if _window_instance is not None:
                try:
                    if _window_instance.isMinimized():
                        _window_instance.showNormal()
                    _window_instance.show()
                    _window_instance.raise_()
                    _window_instance.activateWindow()
                    _window_instance.configure_fields(
                        url_template=url_template,
                        start_index=start_index,
                        end_index=end_index,
                        zero_pad=zero_pad,
                        output_dir=str(resolved_dir),
                        auto_start=bool(auto_start),
                    )
                    return
                except RuntimeError:
                    _window_instance = None

            win = IncrementalImageDownloaderWindow()
            _window_instance = win
            win.configure_fields(
                url_template=url_template,
                start_index=start_index,
                end_index=end_index,
                zero_pad=zero_pad,
                output_dir=str(resolved_dir),
                auto_start=bool(auto_start),
            )
            win.show()
            win.raise_()
            win.activateWindow()

        if not _run_on_gui_thread(_launch):
            return {
                "status": "error",
                "message": f"Cannot open {EXT_NAME} window because no active Qt GUI session is running.",
            }

        return {
            "status": "success",
            "action": "opened_incremental_image_downloader",
            "output_dir": str(resolved_dir),
            "message": f"Opened {EXT_NAME} window.",
        }
    except Exception as exc:
        logger.error(f"[{EXT_ID}] open_incremental_image_downloader error: {exc}")
        return {"status": "error", "message": f"Failed to open {EXT_NAME}: {exc}"}


def download_incremental_images(
    url_template: str = "",
    start_index: int = 1,
    end_index: int = 10,
    zero_pad: int = 0,
    output_dir: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Headless batch download tool matched directly by function.name in extension.json
    _ = kwargs
    try:
        dep_err: Optional[str] = _check_dependencies()
        if dep_err is not None:
            return {"status": "error", "message": dep_err}

        clean_template: str = str(url_template or "").strip()
        if "<index>" not in clean_template:
            return {
                "status": "error",
                "message": "Invalid url_template: must include the '<index>' placeholder.",
            }

        start_val: int = max(0, int(start_index))
        end_val: int = max(0, int(end_index))
        pad_val: int = max(0, min(10, int(zero_pad)))
        if start_val > end_val:
            return {
                "status": "error",
                "message": f"start_index ({start_val}) cannot be greater than end_index ({end_val}).",
            }

        from extensions.incremental_image_downloader.gui import (
            download_single_image,
            open_folder_in_file_manager,
        )

        target_dir: Path = _resolve_output_dir(output_dir)
        _cancel_event.clear()

        saved_files: List[str] = []
        errors: List[Dict[str, Any]] = []
        total_items: int = end_val - start_val + 1

        logger.info(
            f"[{EXT_ID}] Running headless batch [{start_val}..{end_val}] "
            f"(pad={pad_val}) into {target_dir}"
        )

        for idx in range(start_val, end_val + 1):
            if _cancel_event.is_set():
                break
            ok, filename, msg, saved_path = download_single_image(
                url_template=clean_template,
                index=idx,
                zero_pad=pad_val,
                output_dir=target_dir,
            )
            if ok and saved_path is not None:
                saved_files.append(str(saved_path))
            else:
                errors.append({"index": idx, "filename": filename, "error": msg})

        succeeded: int = len(saved_files)
        failed: int = len(errors)
        level: str = "warning" if (succeeded == 0 and failed > 0) else "notify"

        notification_manager.notify(
            title=EXT_NAME,
            message=f"Saved {succeeded}/{total_items} image(s) ({failed} failed).\nClick to open folder.",
            level=level,
            duration_ms=7000,
            callback=lambda folder=target_dir: open_folder_in_file_manager(folder),
        )

        return {
            "status": "success" if succeeded > 0 or failed == 0 else "error",
            "output_dir": str(target_dir),
            "total": total_items,
            "succeeded": succeeded,
            "failed": failed,
            "saved_files": saved_files[:25],
            "errors": errors[:15],
            "message": f"Downloaded {succeeded}/{total_items} image(s) into {target_dir} ({failed} failed).",
        }
    except Exception as exc:
        logger.error(f"[{EXT_ID}] download_incremental_images error: {exc}")
        return {"status": "error", "message": f"Incremental image download failed: {exc}"}


def execute(**kwargs: Any) -> Dict[str, Any]:
    # Primary fallback entrypoint invoked by Ethorax ToolExtractor
    if kwargs.get("headless"):
        return download_incremental_images(**kwargs)
    return open_incremental_image_downloader(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    # Secondary fallback alias expected by Ethorax ToolExtractor
    return execute(**kwargs)
