from __future__ import annotations
import fnmatch
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from core.logger import logger
from core.task.flow import (
    extract_flow_move_destinations,
    render_flow_template,
)


# Base Ethorax root directory
BASE_DIR: Path = Path(__file__).resolve().parent.parent.parent


# Schedule type aliases mapped cleanly to lightweight OS-event folder watchdog
_WATCH_SCHEDULE_ALIASES: Set[str] = {
    "watch",
    "watchdog",
    "folder_watch",
    "file_watch",
    "fs_watch",
    "directory_watch",
}

# Incomplete/temp suffixes ignored by default during folder watch events
_TEMP_WATCH_SUFFIXES: Tuple[str, ...] = (
    ".crdownload",
    ".part",
    ".partial",
    ".tmp",
    ".opdownload",
    ".download",
    ".swp",
    "~",
)

# Directories skipped during recursive folder watching to keep OS handle count lightweight
_IGNORED_WATCH_DIRS: Set[str] = {
    "__pycache__",
    ".git",
    ".pytest_cache",
    ".mypy_cache",
    "node_modules",
}

# Safety cap for watched directories in recursive mode
_MAX_RECURSIVE_WATCH_DIRS: int = 200

# Grace window (seconds) to ignore transient delete+rename atomic saves when watching new files only
_ATOMIC_SAVE_GRACE_SEC: float = 3.0

# Aliases normalized into canonical watch event names ('created' or 'modified')
_WATCH_EVENT_ALIASES: Dict[str, str] = {
    "created": "created",
    "create": "created",
    "new": "created",
    "new_file": "created",
    "new_files": "created",
    "new_only": "created",
    "created_only": "created",
    "added": "created",
    "add": "created",
    "modified": "modified",
    "modify": "modified",
    "changed": "modified",
    "change": "modified",
    "updated": "modified",
    "update": "modified",
    "edited": "modified",
    "edit": "modified",
}


def _normalize_watch_extensions(raw_exts: Any) -> List[str]:
    # Normalizes extension specs like 'pdf', '.PDF', '*.png', or ['.pdf', 'docx'] -> ['.pdf', '.docx']
    tokens: List[str] = []
    if isinstance(raw_exts, str):
        tokens = [p.strip() for p in re.split(r"[,;\s]+", raw_exts) if p.strip()]
    elif isinstance(raw_exts, (list, tuple, set)):
        for item in raw_exts:
            for part in re.split(r"[,;\s]+", str(item or "").strip()):
                if part.strip():
                    tokens.append(part.strip())

    normalized: List[str] = []
    seen: Set[str] = set()
    for tok in tokens:
        clean: str = tok.strip().lower()
        if clean in ("*", ".*", "all", "*.*"):
            return []
        if clean.startswith("*."):
            clean = clean[1:]
        elif clean.startswith("*"):
            clean = clean.lstrip("*")
        if not clean:
            continue
        if not clean.startswith("."):
            clean = f".{clean}"
        if clean not in seen:
            seen.add(clean)
            normalized.append(clean)
    return normalized


def _resolve_watch_path(raw_path: str) -> Optional[Path]:
    clean: str = str(raw_path or "").strip()
    if not clean:
        return None
    expanded: Path = Path(clean).expanduser()
    if not expanded.is_absolute():
        expanded = BASE_DIR / expanded
    return Path(os.path.abspath(str(expanded)))


def _scan_watch_dir_snapshot(
    root_dir: Path,
    recursive: bool = False,
) -> Tuple[Dict[str, Tuple[int, int]], List[str]]:
    # Fast os.scandir snapshot returning ({full_file_path: (mtime_ns, size)}, [watched_dirs])
    files_snap: Dict[str, Tuple[int, int]] = {}
    watched_dirs: List[str] = []
    if not root_dir.is_dir():
        return files_snap, watched_dirs

    stack: List[Path] = [root_dir]
    visited_dirs: Set[str] = set()

    while stack:
        current: Path = stack.pop()
        cur_str: str = str(current)
        if cur_str in visited_dirs:
            continue
        visited_dirs.add(cur_str)
        watched_dirs.append(cur_str)
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if (
                                recursive
                                and len(watched_dirs) + len(stack) < _MAX_RECURSIVE_WATCH_DIRS
                                and entry.name not in _IGNORED_WATCH_DIRS
                                and not entry.name.startswith(".")
                            ):
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            files_snap[entry.path] = (int(st.st_mtime_ns), int(st.st_size))
                    except OSError:
                        continue
        except OSError as exc:
            logger.debug(f"[TaskEngine] Watch scandir skipped '{current}': {exc}")

    return files_snap, watched_dirs


def _extract_task_move_destinations(task: Dict[str, Any]) -> List[Path]:
    # Collects concrete destination directories used by move_path actions/flow steps to prevent recursive self-triggers
    dests: List[Path] = []
    proc: Dict[str, Any] = task.get("process", {}) or {}
    for act in list(proc.get("direct_actions", []) or []):
        if not isinstance(act, dict):
            continue
        if str(act.get("tool_name", "")).strip() != "move_path":
            continue
        t_args: Dict[str, Any] = act.get("tool_args", {}) if isinstance(act.get("tool_args"), dict) else {}
        raw_dst: str = str(t_args.get("destination") or t_args.get("dest") or t_args.get("dst") or "").strip()
        if not raw_dst or "{" in raw_dst:
            continue
        resolved: Optional[Path] = _resolve_watch_path(raw_dst)
        if resolved is not None:
            dests.append(resolved)
    flow_steps = proc.get("steps")
    if isinstance(flow_steps, list) and flow_steps:
        dests.extend(extract_flow_move_destinations(flow_steps, _resolve_watch_path))
    return dests


def _file_matches_watch_filter(
    file_path: Path,
    watch_cfg: Dict[str, Any],
    excluded_dest_dirs: Optional[List[Path]] = None,
) -> bool:
    name: str = file_path.name
    if not name:
        return False

    extensions: List[str] = list(watch_cfg.get("extensions") or [])
    pattern: str = str(watch_cfg.get("pattern", "") or "").strip()
    ignore_temp: bool = bool(watch_cfg.get("ignore_temp", True))

    # Ignore hidden dotfiles unless explicitly matched by glob pattern
    if name.startswith(".") and not pattern.startswith("."):
        return False

    low_name: str = name.lower()
    suffix: str = file_path.suffix.lower()
    if ignore_temp and suffix not in extensions:
        if any(low_name.endswith(sfx) for sfx in _TEMP_WATCH_SUFFIXES):
            return False

    if extensions and suffix not in extensions:
        return False

    if pattern and not fnmatch.fnmatch(low_name, pattern.lower()):
        return False

    if excluded_dest_dirs:
        try:
            fp_resolved: Path = file_path.resolve()
            for dest_dir in excluded_dest_dirs:
                try:
                    fp_resolved.relative_to(dest_dir.resolve())
                    return False
                except ValueError:
                    continue
        except OSError:
            pass

    return True


def _render_template_value(value: Any, event_ctx: Dict[str, str]) -> Any:
    # Recursively substitutes {file_path}, {file_name}, {file_stem}, {file_ext}, {watch_dir} in action args
    if isinstance(value, str):
        rendered: str = value
        for key, val in event_ctx.items():
            rendered = rendered.replace("{{" + key + "}}", val).replace("{" + key + "}", val)
        return rendered
    if isinstance(value, list):
        return [_render_template_value(item, event_ctx) for item in value]
    if isinstance(value, dict):
        return {k: _render_template_value(v, event_ctx) for k, v in value.items()}
    return value


def _render_watch_action_args(
    tool_name: str,
    tool_args: Dict[str, Any],
    event_ctx: Dict[str, Any],
) -> Dict[str, Any]:
    # Renders placeholders and applies safe defaults for move_path/delete_path in folder watchdog tasks
    rendered: Dict[str, Any] = render_flow_template(dict(tool_args or {}), event_ctx)
    file_path_str: str = str(event_ctx.get("file_path", "") or "")
    watch_dir_str: str = str(event_ctx.get("watch_dir", "") or "")

    if tool_name == "move_path" and file_path_str:
        raw_src: str = str(rendered.get("source") or rendered.get("src") or "").strip()
        src_resolved: Optional[Path] = _resolve_watch_path(raw_src) if raw_src else None
        watch_resolved: Optional[Path] = _resolve_watch_path(watch_dir_str) if watch_dir_str else None
        if not raw_src or (src_resolved is not None and watch_resolved is not None and src_resolved == watch_resolved):
            rendered["source"] = file_path_str
        if "conflict_policy" not in rendered and "overwrite" not in rendered:
            rendered["conflict_policy"] = "rename"
        if "create_dirs" not in rendered:
            rendered["create_dirs"] = True
        if "into_directory" not in rendered:
            raw_orig_dst: str = str((tool_args or {}).get("destination") or (tool_args or {}).get("dest") or "").strip()
            has_file_placeholder: bool = any(
                ph in raw_orig_dst for ph in ("{file_name}", "{file_stem}", "{{file_name}}", "{{file_stem}}")
            )
            dst_str: str = str(rendered.get("destination") or rendered.get("dest") or "").strip()
            if dst_str and not has_file_placeholder and Path(dst_str).suffix == "":
                rendered["into_directory"] = True
    elif tool_name == "delete_path" and file_path_str:
        raw_p: str = str(rendered.get("path") or "").strip()
        p_resolved: Optional[Path] = _resolve_watch_path(raw_p) if raw_p else None
        watch_resolved = _resolve_watch_path(watch_dir_str) if watch_dir_str else None
        if not raw_p or (p_resolved is not None and watch_resolved is not None and p_resolved == watch_resolved):
            rendered["path"] = file_path_str

    return rendered
