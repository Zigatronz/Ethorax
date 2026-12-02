from __future__ import annotations
import os
from pathlib import Path
from typing import Dict, List, Optional, Set
from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal
from core.extensions_core.loader import EXTENSIONS_DIR
from core.logger import logger


class ExtensionWatcher(QObject):
    # Emits a concise summary message when files/folders in Ethorax/extensions/ change
    changes_detected: Signal = Signal(str)

    # Folder names and file suffixes that must always be ignored by the watcher
    IGNORED_DIR_NAMES: Set[str] = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache", "node_modules", ".venv", "venv"}
    IGNORED_FILE_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo", ".pyd", ".tmp", ".swp", ".bak", "~")
    WATCHED_FILE_SUFFIXES: tuple[str, ...] = (
        ".py",
        ".json",
        ".txt",
        ".js",
        ".css",
        ".html",
        ".qss",
        ".md",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".sh",
        ".bat",
        ".ps1",
    )

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._watcher: Optional[QFileSystemWatcher] = None
        self._debounce_timer: Optional[QTimer] = None
        self._pending_paths: Set[str] = set()
        self._known_ext_folders: Set[str] = set()
        self._last_snapshot: Dict[str, tuple[int, int]] = {}
        self._is_running: bool = False

    @classmethod
    def _is_ignored_path(cls, raw_path: str) -> bool:
        # Checks only path components relative to EXTENSIONS_DIR so ancestor dot-folders never suppress events
        try:
            rel_path: Path = Path(raw_path).resolve().relative_to(EXTENSIONS_DIR.resolve())
            parts: tuple[str, ...] = rel_path.parts
        except Exception:
            normalized: str = str(raw_path).replace("\\", "/")
            parts = tuple(p for p in normalized.split("/") if p)

        for part in parts:
            if part in cls.IGNORED_DIR_NAMES or part.startswith("."):
                return True
        lower_path: str = str(raw_path).lower()
        return any(lower_path.endswith(sfx) for sfx in cls.IGNORED_FILE_SUFFIXES)

    def _capture_real_snapshot(self) -> Dict[str, tuple[int, int]]:
        # Builds a fast metadata snapshot of non-cache extension folders and code/manifest files
        snapshot: Dict[str, tuple[int, int]] = {}
        if not EXTENSIONS_DIR.is_dir():
            return snapshot

        for entry in EXTENSIONS_DIR.iterdir():
            if not entry.is_dir() or entry.name in self.IGNORED_DIR_NAMES or entry.name.startswith("."):
                continue
            ext_key: str = f"dir:{entry.name}"
            snapshot[ext_key] = (0, 0)
            try:
                for child in entry.rglob("*"):
                    rel_parts = child.relative_to(entry).parts
                    if any(p in self.IGNORED_DIR_NAMES or p.startswith(".") for p in rel_parts):
                        continue
                    if not child.is_file():
                        continue
                    if child.name.lower().endswith(self.IGNORED_FILE_SUFFIXES):
                        continue
                    stat_res = child.stat()
                    rel_label: str = f"{entry.name}/{'/'.join(rel_parts)}"
                    snapshot[rel_label] = (int(stat_res.st_mtime_ns), int(stat_res.st_size))
            except Exception as exc:
                logger.debug(f"ExtensionWatcher snapshot warning for '{entry.name}': {exc}")

        return snapshot

    def start(self) -> None:
        # Starts native OS event-driven watcher (ReadDirectoryChangesW / inotify) with near-0% CPU overhead
        if self._is_running:
            return
        EXTENSIONS_DIR.mkdir(parents=True, exist_ok=True)
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_path_event)
        self._watcher.fileChanged.connect(self._on_path_event)

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(650)
        self._debounce_timer.timeout.connect(self._flush_changes)

        self.refresh_watched_paths()
        self._last_snapshot = self._capture_real_snapshot()
        self._is_running = True
        logger.info(f"Zero-CPU ExtensionWatcher active on: {EXTENSIONS_DIR} (ignoring __pycache__)")

    def stop(self) -> None:
        # Cleanly stops watching extension directories
        self._is_running = False
        if self._debounce_timer is not None:
            self._debounce_timer.stop()
        if self._watcher is not None:
            existing_dirs: List[str] = self._watcher.directories()
            if existing_dirs:
                self._watcher.removePaths(existing_dirs)
            existing_files: List[str] = self._watcher.files()
            if existing_files:
                self._watcher.removePaths(existing_files)
            self._watcher.deleteLater()
            self._watcher = None
        self._pending_paths.clear()

    def refresh_watched_paths(self) -> None:
        # Recursively registers all non-cache extension subdirectories and script/config files
        # (QFileSystemWatcher is non-recursive, so nested folders like internal/ must be added explicitly)
        if self._watcher is None:
            return

        desired_dirs: Set[str] = {os.path.normpath(str(EXTENSIONS_DIR))}
        desired_files: Set[str] = set()
        current_folders: Set[str] = set()

        if EXTENSIONS_DIR.is_dir():
            for entry in EXTENSIONS_DIR.iterdir():
                if not entry.is_dir() or entry.name.startswith(".") or entry.name in self.IGNORED_DIR_NAMES:
                    continue
                current_folders.add(entry.name)
                for root_str, dirnames, filenames in os.walk(entry):
                    dirnames[:] = [
                        d
                        for d in dirnames
                        if not d.startswith(".") and d not in self.IGNORED_DIR_NAMES
                    ]
                    desired_dirs.add(os.path.normpath(root_str))
                    for fname in filenames:
                        low_name: str = fname.lower()
                        if fname.startswith(".") or low_name.endswith(self.IGNORED_FILE_SUFFIXES):
                            continue
                        if low_name.endswith(self.WATCHED_FILE_SUFFIXES):
                            desired_files.add(os.path.normpath(os.path.join(root_str, fname)))

        self._known_ext_folders = current_folders

        current_dirs: Set[str] = {os.path.normpath(p) for p in self._watcher.directories()}
        current_files: Set[str] = {os.path.normpath(p) for p in self._watcher.files()}

        to_remove_dirs: List[str] = list(current_dirs - desired_dirs)
        if to_remove_dirs:
            self._watcher.removePaths(to_remove_dirs)

        to_add_dirs: List[str] = list(desired_dirs - current_dirs)
        if to_add_dirs:
            self._watcher.addPaths(to_add_dirs)

        to_remove_files: List[str] = list(current_files - desired_files)
        if to_remove_files:
            self._watcher.removePaths(to_remove_files)

        to_add_files: List[str] = list(desired_files - current_files)
        if to_add_files:
            self._watcher.addPaths(to_add_files)

    def _on_path_event(self, changed_path: str) -> None:
        if not self._is_running:
            return
        if self._is_ignored_path(changed_path):
            logger.debug(f"ExtensionWatcher ignored cache/temp path event: {changed_path}")
            return
        self._pending_paths.add(changed_path)
        if self._debounce_timer is not None:
            self._debounce_timer.start()

    def _flush_changes(self) -> None:
        if not self._pending_paths:
            return
        self._pending_paths.clear()

        # Re-register newly created or atomically replaced files
        self.refresh_watched_paths()

        # Compare real non-cache file snapshot so creating/updating __pycache__ inside an extension folder is ignored
        new_snapshot: Dict[str, tuple[int, int]] = self._capture_real_snapshot()
        old_snapshot: Dict[str, tuple[int, int]] = self._last_snapshot

        added_keys: Set[str] = set(new_snapshot.keys()) - set(old_snapshot.keys())
        removed_keys: Set[str] = set(old_snapshot.keys()) - set(new_snapshot.keys())
        modified_keys: Set[str] = {
            k for k in (set(new_snapshot.keys()) & set(old_snapshot.keys()))
            if new_snapshot[k] != old_snapshot[k]
        }
        changed_keys: List[str] = sorted(added_keys | removed_keys | modified_keys)

        self._last_snapshot = new_snapshot
        if not changed_keys:
            logger.debug("ExtensionWatcher suppressed directory event caused solely by __pycache__/ignored files.")
            return

        affected_names: List[str] = []
        for key in changed_keys:
            label: str = key[4:] if key.startswith("dir:") else key
            if label not in affected_names:
                affected_names.append(label)

        summary: str = ", ".join(affected_names[:3])
        if len(affected_names) > 3:
            summary += f" (+{len(affected_names) - 3} more)"

        msg: str = f"Detected changes in {summary}."
        logger.info(f"ExtensionWatcher triggered: {msg}")
        self.changes_detected.emit(msg)


# Global singleton zero-CPU extension watcher (started inside QApplication lifecycle)
extension_watcher: ExtensionWatcher = ExtensionWatcher()
