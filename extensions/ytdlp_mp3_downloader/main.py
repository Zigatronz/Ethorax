from __future__ import annotations
import importlib.util
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication

from core.dependencies import notify_missing_dependency
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager

EXT_ID: str = "ytdlp_mp3_downloader"
EXT_NAME: str = "YouTube MP3 Downloader"

_REQUIRED_DEPS: List[Tuple[str, str]] = [
    ("yt-dlp", "yt_dlp"),
    ("music_tag", "music_tag"),
    ("pillow", "PIL"),
    ("requests", "requests"),
    ("browser-cookie3", "browser_cookie3"),
]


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
_controller_instance: Optional[Any] = None


def _run_on_gui_thread(fn: Callable[[], None]) -> bool:
    # Marshals Qt UI operations safely onto the main QApplication thread from any caller thread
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


def _check_required_dependencies() -> Optional[str]:
    missing_pkgs: List[str] = []
    for pip_name, mod_name in _REQUIRED_DEPS:
        try:
            spec = importlib.util.find_spec(mod_name)
        except Exception:
            spec = None
        if spec is None:
            missing_pkgs.append(pip_name)
    if not missing_pkgs:
        return None
    notify_missing_dependency(
        missing_pkgs[0],
        EXT_NAME,
        extra_packages=missing_pkgs[1:],
    )
    return (
        f"Missing required library(ies) for {EXT_NAME}: {', '.join(missing_pkgs)}. "
        f"Run: pip install {' '.join(missing_pkgs)}"
    )


def _get_download_dir() -> Path:
    download_dir: Path = get_userdata_path(EXT_ID) / "download"
    download_dir.mkdir(parents=True, exist_ok=True)
    return download_dir


def _clean_optional_url(url: Optional[str]) -> str:
    if url is None:
        return ""
    cleaned: str = str(url).strip()
    if cleaned.lower() in ("null", "none", "undefined"):
        return ""
    return cleaned


def _get_controller() -> Any:
    global _controller_instance
    if _controller_instance is None:
        from extensions.ytdlp_mp3_downloader.internal.gui import gui as DownloaderController

        _controller_instance = DownloaderController()
    return _controller_instance


def _run_headless_download(normalized_url: str) -> None:
    from extensions.ytdlp_mp3_downloader.internal.download import (
        download,
        reveal_path_in_file_manager,
    )
    from extensions.ytdlp_mp3_downloader.internal.settings import get_settings

    try:
        fresh_settings: Dict[str, Any] = get_settings()
        downloader = download(settings=fresh_settings)
        metadata = downloader.download(url=normalized_url)
        if metadata.mp3_path:
            mp3_path: Path = Path(metadata.mp3_path).resolve()
            notification_manager.notify(
                title="MP3 Download Complete",
                message=f"{mp3_path.name}\nClick to open download folder.",
                level="notify",
                duration_ms=8000,
                callback=lambda target=mp3_path: reveal_path_in_file_manager(target),
            )
            return
        notification_manager.notify(
            title="MP3 Download Complete",
            message="Download finished. Click to open download folder.",
            level="notify",
            duration_ms=8000,
            callback=lambda folder=_get_download_dir(): reveal_path_in_file_manager(folder),
        )
    except Exception as exc:
        logger.error(f"[{EXT_ID}] Headless download failed for '{normalized_url}': {exc}")
        notification_manager.notify(
            title="MP3 Download Failed",
            message=str(exc)[:220],
            level="error",
            duration_ms=8000,
        )


def _start_download_job(raw_url: str) -> Tuple[bool, str]:
    from extensions.ytdlp_mp3_downloader.internal.download import normalize_youtube_url

    try:
        normalized_url: str = normalize_youtube_url(raw_url)
    except ValueError as exc:
        err_msg: str = f"Invalid YouTube URL '{raw_url}': {exc}"
        logger.warning(f"[{EXT_ID}] {err_msg}")
        notification_manager.notify(
            title=EXT_NAME,
            message=err_msg,
            level="error",
            duration_ms=6000,
        )
        return False, err_msg

    # If the downloader GUI window is already open, queue into it so progress is visible live
    if _controller_instance is not None and _controller_instance.window is not None:
        win_ref = _controller_instance.window
        try:
            if win_ref.isVisible():
                _run_on_gui_thread(lambda u=normalized_url, w=win_ref: w.enqueue_url(u))
                return True, normalized_url
        except RuntimeError:
            _controller_instance.window = None

    threading.Thread(
        target=_run_headless_download,
        args=(normalized_url,),
        name="YtdlpMp3DownloadWorker",
        daemon=True,
    ).start()
    return True, normalized_url


def on_active() -> None:
    # Lifecycle hook called when the extension is enabled or on Ethorax startup
    try:
        download_dir: Path = _get_download_dir()
        logger.info(f"{EXT_NAME} activated (download folder: {download_dir}).")
    except Exception as exc:
        logger.error(f"Failed activating {EXT_NAME}: {exc}")


def on_deactive() -> None:
    # Lifecycle hook called when the extension is disabled, reloaded, or on Ethorax exit
    global _controller_instance
    try:
        if _controller_instance is not None:
            ctrl = _controller_instance
            _controller_instance = None
            if not _run_on_gui_thread(ctrl.close_window):
                ctrl.cleanup_cookie()
        cookie_file: Path = get_userdata_path(EXT_ID) / "cookies.txt"
        if cookie_file.is_file():
            cookie_file.unlink()
        logger.info(f"{EXT_NAME} deactivated.")
    except Exception as exc:
        logger.error(f"Failed deactivating {EXT_NAME}: {exc}")


def youtube_mp3_download(url: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
    # Tool handler matched directly by function.name in extension.json
    _ = kwargs
    try:
        dep_error: Optional[str] = _check_required_dependencies()
        if dep_error is not None:
            return {"status": "error", "message": dep_error}

        download_dir: Path = _get_download_dir()
        clean_url: str = _clean_optional_url(url)

        if not clean_url:
            return {
                "status": "error",
                "message": (
                    "Missing required 'url' argument. Call 'ask_user_clarification' with a 'url' field "
                    "to ask the user for the YouTube or YouTube Music URL, then call 'youtube_mp3_download' with it."
                ),
            }

        ok, detail = _start_download_job(clean_url)
        if not ok:
            return {"status": "error", "message": detail}

        return {
            "status": "success",
            "action": "download_started",
            "url": detail,
            "download_folder": str(download_dir),
            "message": (
                f"Started downloading MP3 from {detail} into {download_dir}. "
                "A clickable notification will appear when finished."
            ),
        }
    except Exception as exc:
        logger.error(f"[{EXT_ID}] youtube_mp3_download error: {exc}")
        return {"status": "error", "message": f"YouTube MP3 download failed: {exc}"}


def open_youtube_mp3_downloader(url: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
    # Opens the themed YouTube MP3 Downloader GUI window on the main Qt thread
    _ = kwargs
    try:
        dep_error: Optional[str] = _check_required_dependencies()
        if dep_error is not None:
            return {"status": "error", "message": dep_error}

        clean_url: str = _clean_optional_url(url)
        download_dir: Path = _get_download_dir()

        def _launch() -> None:
            controller = _get_controller()
            controller.open_window(initial_url=clean_url or None)

        if not _run_on_gui_thread(_launch):
            return {
                "status": "error",
                "message": "Cannot open YouTube MP3 Downloader window because no Qt GUI session is running.",
            }

        return {
            "status": "success",
            "action": "opened_downloader_gui",
            "url": clean_url or None,
            "download_folder": str(download_dir),
            "message": f"Opened {EXT_NAME} window.",
        }
    except Exception as exc:
        logger.error(f"[{EXT_ID}] open_youtube_mp3_downloader error: {exc}")
        return {"status": "error", "message": f"Failed to open {EXT_NAME}: {exc}"}


def execute(**kwargs: Any) -> Dict[str, Any]:
    # Primary fallback entrypoint invoked by Ethorax ToolExtractor
    return youtube_mp3_download(url=kwargs.get("url"))


def run(**kwargs: Any) -> Dict[str, Any]:
    # Secondary fallback alias expected by Ethorax ToolExtractor
    return execute(**kwargs)
