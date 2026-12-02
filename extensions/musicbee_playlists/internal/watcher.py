from __future__ import annotations
from pathlib import Path
from typing import Dict, Optional
from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal
from core.logger import logger


TARGET_EXTENSIONS = {".xautopf", ".m3u", ".m3u8"}


class PlaylistFolderWatcher(QObject):
    rescan_requested: Signal = Signal()

    def __init__(self, debounce_sec: float = 2.0, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._folder: str = ""
        self._debounce_ms: int = max(500, int(round(debounce_sec * 1000)))
        self._size_snapshot: Dict[str, int] = {}

        self._fs_watcher: QFileSystemWatcher = QFileSystemWatcher(self)
        self._fs_watcher.directoryChanged.connect(self._on_fs_event)
        self._fs_watcher.fileChanged.connect(self._on_fs_event)

        self._debounce_timer: QTimer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.timeout.connect(self._emit_if_changed)

    def set_debounce_sec(self, debounce_sec: float) -> None:
        self._debounce_ms = max(500, int(round(float(debounce_sec) * 1000)))

    def watch_folder(self, folder_path: str) -> None:
        clean_folder: str = str(folder_path or "").strip()
        self.stop()
        self._folder = clean_folder
        if not clean_folder or not Path(clean_folder).is_dir():
            return
        self._size_snapshot = self._capture_snapshot(clean_folder)
        self._register_paths(clean_folder)

    def stop(self) -> None:
        self._debounce_timer.stop()
        existing_dirs = self._fs_watcher.directories()
        if existing_dirs:
            self._fs_watcher.removePaths(existing_dirs)
        existing_files = self._fs_watcher.files()
        if existing_files:
            self._fs_watcher.removePaths(existing_files)

    def _capture_snapshot(self, folder_path: str) -> Dict[str, int]:
        snap: Dict[str, int] = {}
        root = Path(folder_path)
        if not root.is_dir():
            return snap
        for p in root.iterdir():
            if p.is_file() and p.suffix.lower() in TARGET_EXTENSIONS:
                try:
                    snap[str(p.resolve())] = p.stat().st_size
                except OSError:
                    continue
        return snap

    def _register_paths(self, folder_path: str) -> None:
        root = Path(folder_path)
        if not root.is_dir():
            return
        self._fs_watcher.addPath(str(root.resolve()))
        watched_files = [
            str(p.resolve())
            for p in root.iterdir()
            if p.is_file() and p.suffix.lower() in TARGET_EXTENSIONS
        ]
        if watched_files:
            self._fs_watcher.addPaths(watched_files)

    def _on_fs_event(self, _changed_path: str) -> None:
        self._debounce_timer.start(self._debounce_ms)

    def _emit_if_changed(self) -> None:
        if not self._folder or not Path(self._folder).is_dir():
            return
        new_snapshot: Dict[str, int] = self._capture_snapshot(self._folder)
        if new_snapshot != self._size_snapshot:
            self._size_snapshot = new_snapshot
            self.stop()
            self._register_paths(self._folder)
            logger.debug(f"[musicbee_playlists] Watchdog detected playlist change in '{self._folder}'.")
            self.rescan_requested.emit()
