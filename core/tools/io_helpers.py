from __future__ import annotations
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple
from core.logger import logger
from core.ui.settings.config_store import BASE_DIR


def _resolve_io_path(raw_path: str) -> Path:
    # Expands user home (~) and resolves relative paths against the Ethorax workspace root
    clean: str = str(raw_path or "").strip()
    if not clean or clean == ".":
        return BASE_DIR.resolve()
    expanded: Path = Path(clean).expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    return (BASE_DIR / expanded).resolve()


def _resolve_io_path_exact(raw_path: str) -> Path:
    # Expands ~ and resolves relative paths against BASE_DIR without dereferencing a final symlink
    clean: str = str(raw_path or "").strip()
    if not clean or clean == ".":
        return BASE_DIR.resolve()
    expanded: Path = Path(clean).expanduser()
    if not expanded.is_absolute():
        expanded = BASE_DIR / expanded
    return Path(os.path.abspath(str(expanded)))


def _unique_non_conflicting_path(candidate: Path) -> Path:
    # Returns a non-conflicting sibling path by appending ' (1)', ' (2)', etc.
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    parent: Path = candidate.parent
    stem: str = candidate.stem
    suffix: str = candidate.suffix
    counter: int = 1
    while True:
        alt: Path = parent / f"{stem} ({counter}){suffix}"
        if not alt.exists() and not alt.is_symlink():
            return alt
        counter += 1


def _move_path_to_trash(target: Path) -> Tuple[bool, str, str]:
    # Non-destructively moves a file or folder to the OS Trash / Recycle Bin
    try:
        from send2trash import send2trash

        send2trash(str(target))
        return True, "send2trash", f"Moved to Trash: '{target}'"
    except ImportError:
        pass
    except Exception as exc:
        return False, "send2trash", f"Failed to move '{target}' to Trash: {exc}"

    # Native Windows Recycle Bin fallback via SHFileOperationW (zero extra dependencies)
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class _SHFILEOPSTRUCTW(ctypes.Structure):
                if ctypes.sizeof(ctypes.c_void_p) == 4:
                    _pack_ = 1
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", wintypes.WORD),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            FO_DELETE: int = 3
            FOF_SILENT: int = 0x0004
            FOF_NOCONFIRMATION: int = 0x0010
            FOF_ALLOWUNDO: int = 0x0040
            FOF_NOERRORUI: int = 0x0400

            op = _SHFILEOPSTRUCTW()
            op.hwnd = None
            op.wFunc = FO_DELETE
            op.pFrom = str(target) + "\0\0"
            op.pTo = None
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
            op.fAnyOperationsAborted = False
            op.hNameMappings = None
            op.lpszProgressTitle = None

            res_code: int = int(ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)))
            if res_code == 0 and not op.fAnyOperationsAborted:
                return True, "win32_recycle_bin", f"Moved to Recycle Bin: '{target}'"
            return (
                False,
                "win32_recycle_bin",
                f"Windows Recycle Bin operation failed for '{target}' (code={res_code}, aborted={bool(op.fAnyOperationsAborted)}).",
            )
        except Exception as exc:
            return False, "win32_recycle_bin", f"Failed to move '{target}' to Recycle Bin: {exc}"

    # macOS Trash fallback (~/.Trash)
    if sys.platform == "darwin":
        try:
            trash_dir: Path = Path.home() / ".Trash"
            trash_dir.mkdir(parents=True, exist_ok=True)
            dest: Path = _unique_non_conflicting_path(trash_dir / target.name)
            shutil.move(str(target), str(dest))
            return True, "macos_trash", f"Moved to Trash: '{target}' -> '{dest}'"
        except Exception as exc:
            return False, "macos_trash", f"Failed to move '{target}' to Trash: {exc}"

    # Linux Trash fallback: gio trash -> trash-put -> FreeDesktop.org Trash spec
    gio_bin: Optional[str] = shutil.which("gio")
    if gio_bin:
        try:
            proc = subprocess.run(
                [gio_bin, "trash", str(target)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0:
                return True, "gio_trash", f"Moved to Trash: '{target}'"
        except Exception as exc:
            logger.debug(f"gio trash fallback failed for '{target}': {exc}")

    trash_put: Optional[str] = shutil.which("trash-put")
    if trash_put:
        try:
            proc = subprocess.run(
                [trash_put, str(target)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0:
                return True, "trash_cli", f"Moved to Trash: '{target}'"
        except Exception as exc:
            logger.debug(f"trash-put fallback failed for '{target}': {exc}")

    try:
        from urllib.parse import quote

        xdg_data: str = os.environ.get("XDG_DATA_HOME", "").strip()
        trash_root: Path = Path(xdg_data) / "Trash" if xdg_data else (Path.home() / ".local" / "share" / "Trash")
        files_dir: Path = trash_root / "files"
        info_dir: Path = trash_root / "info"
        files_dir.mkdir(parents=True, exist_ok=True)
        info_dir.mkdir(parents=True, exist_ok=True)

        dest = _unique_non_conflicting_path(files_dir / target.name)
        info_file: Path = info_dir / f"{dest.name}.trashinfo"
        deletion_date: str = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        info_content: str = (
            "[Trash Info]\n"
            f"Path={quote(str(target), safe='/')}\n"
            f"DeletionDate={deletion_date}\n"
        )
        info_file.write_text(info_content, encoding="utf-8")
        shutil.move(str(target), str(dest))
        return True, "freedesktop_trash", f"Moved to Trash: '{target}' -> '{dest}'"
    except Exception as exc:
        return False, "freedesktop_trash", f"Failed to move '{target}' to Trash: {exc}" 


def _open_folder_in_file_manager(target_dir: Path) -> Tuple[bool, str]:
    # Opens a local directory in the OS native file manager (Windows Explorer / Ubuntu xdg-open / macOS open)
    resolved: Path = target_dir.resolve()
    if not resolved.exists():
        return False, f"Folder does not exist: '{resolved}'"
    if not resolved.is_dir():
        return False, f"Path is not a directory: '{resolved}'"

    try:
        if sys.platform == "win32":
            os.startfile(str(resolved))  # type: ignore[attr-defined]
            return True, f"Opened folder: '{resolved}'"
        if sys.platform == "darwin":
            subprocess.Popen(
                ["open", str(resolved)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Opened folder: '{resolved}'"

        xdg_open: Optional[str] = shutil.which("xdg-open")
        if xdg_open:
            subprocess.Popen(
                [xdg_open, str(resolved)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Opened folder: '{resolved}'"

        gio_bin: Optional[str] = shutil.which("gio")
        if gio_bin:
            subprocess.Popen(
                [gio_bin, "open", str(resolved)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Opened folder: '{resolved}'"

        return False, "No supported Linux file manager opener found (tried xdg-open and gio)."
    except Exception as exc:
        return False, f"Failed to open folder '{resolved}': {exc}"
