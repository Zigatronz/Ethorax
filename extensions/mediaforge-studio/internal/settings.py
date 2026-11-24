from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Set, Union

EXT_ID: str = "mediaforge_studio"

DEFAULT_SETTINGS: Dict[str, Any] = {
    "min_similarity_percent": 85,
    "merge_error_tolerance_percent": 3,
    "border_color_tolerance": 10,
    "jpg_quality": 80,
    "log_level": "DEBUG",
    "rows_per_page": 30,
    "trash_directory": "trash",
    "recent_directories": [],
}

ALLOWED_LOG_LEVELS: Set[str] = {"DEBUG", "INFO", "WARNING", "ERROR"}


def get_extension_userdata_dir() -> Path:
    try:
        from core.extension_manager import get_userdata_path
        base_dir: Path = get_userdata_path(EXT_ID)
        base_dir.mkdir(parents=True, exist_ok=True)
        return base_dir
    except Exception:
        ext_root: Path = Path(__file__).resolve().parent.parent
        ethorax_root: Path = ext_root.parent.parent
        if (ethorax_root / "core").is_dir():
            fallback_dir: Path = ethorax_root / "userdata" / "extensions" / EXT_ID
        else:
            fallback_dir = Path.home() / ".ethorax" / "userdata" / "extensions" / EXT_ID
        fallback_dir.mkdir(parents=True, exist_ok=True)
        return fallback_dir


def resolve_trash_dir(trash_dir_name: Optional[str] = None) -> Path:
    raw: str = str(trash_dir_name or "trash").strip()
    candidate: Path = Path(raw)
    if candidate.is_absolute():
        return candidate
    return get_extension_userdata_dir() / candidate


def cleanup_uploads_dir(max_age_sec: int = 86400) -> int:
    # Purges stale uploaded temporary files inside userdata/extensions/mediaforge_studio/uploads
    uploads_dir: Path = get_extension_userdata_dir() / "uploads"
    if not uploads_dir.is_dir():
        return 0
    removed: int = 0
    cutoff: float = time.time() - max(60, int(max_age_sec))
    for entry in uploads_dir.iterdir():
        if not entry.is_file():
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed


class SettingsManager:
    def __init__(self, settings_path: Optional[Union[str, Path]] = None) -> None:
        if settings_path is None:
            self.path: Path = get_extension_userdata_dir() / "settings.json"
        else:
            raw_path: Path = Path(settings_path)
            self.path = raw_path if raw_path.is_absolute() else (get_extension_userdata_dir() / raw_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock: threading.RLock = threading.RLock()
        self.settings: Dict[str, Any] = self._load_or_create()

    def _sanitize(self, raw: Any) -> Dict[str, Any]:
        clean: Dict[str, Any] = dict(DEFAULT_SETTINGS)
        if not isinstance(raw, dict):
            return clean

        try:
            sim: int = int(raw.get("min_similarity_percent", clean["min_similarity_percent"]))
            clean["min_similarity_percent"] = max(50, min(100, sim))
        except Exception:
            clean["min_similarity_percent"] = DEFAULT_SETTINGS["min_similarity_percent"]

        try:
            tol: float = float(raw.get("merge_error_tolerance_percent", clean["merge_error_tolerance_percent"]))
            clean["merge_error_tolerance_percent"] = max(1, min(100, round(tol, 1)))
        except Exception:
            clean["merge_error_tolerance_percent"] = DEFAULT_SETTINGS["merge_error_tolerance_percent"]

        try:
            bt: int = int(raw.get("border_color_tolerance", clean["border_color_tolerance"]))
            clean["border_color_tolerance"] = max(0, min(80, bt))
        except Exception:
            clean["border_color_tolerance"] = DEFAULT_SETTINGS["border_color_tolerance"]

        try:
            jq: int = int(raw.get("jpg_quality", clean["jpg_quality"]))
            clean["jpg_quality"] = max(10, min(100, jq))
        except Exception:
            clean["jpg_quality"] = DEFAULT_SETTINGS["jpg_quality"]

        lvl: str = str(raw.get("log_level", clean["log_level"])).upper().strip()
        if lvl in ALLOWED_LOG_LEVELS:
            clean["log_level"] = lvl

        try:
            rpp: int = int(raw.get("rows_per_page", clean["rows_per_page"]))
            clean["rows_per_page"] = max(5, min(200, rpp))
        except Exception:
            clean["rows_per_page"] = DEFAULT_SETTINGS["rows_per_page"]

        trash_dir: str = str(raw.get("trash_directory", clean["trash_directory"])).strip()
        if trash_dir:
            clean["trash_directory"] = trash_dir

        raw_recent: Any = raw.get("recent_directories", [])
        clean_recent: List[str] = []
        if isinstance(raw_recent, list):
            for item in raw_recent:
                dir_str: str = str(item or "").strip()
                if dir_str and dir_str not in clean_recent:
                    clean_recent.append(dir_str)
                if len(clean_recent) >= 25:
                    break
        clean["recent_directories"] = clean_recent

        return clean

    def _load_or_create(self) -> Dict[str, Any]:
        with self._lock:
            if self.path.exists():
                try:
                    data: Any = json.loads(self.path.read_text(encoding="utf-8"))
                    sanitized: Dict[str, Any] = self._sanitize(data)
                    if sanitized != data:
                        self._write_unlocked(sanitized)
                    return sanitized
                except Exception:
                    sanitized_fallback: Dict[str, Any] = dict(DEFAULT_SETTINGS)
                    self._write_unlocked(sanitized_fallback)
                    return sanitized_fallback
            sanitized = dict(DEFAULT_SETTINGS)
            self._write_unlocked(sanitized)
            return sanitized

    def _write_unlocked(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path = self.path.with_suffix(f"{self.path.suffix}.tmp")
        tmp_path.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")
        tmp_path.replace(self.path)

    def get(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self.settings)

    def update(self, new_data: Any) -> Dict[str, Any]:
        with self._lock:
            merged: Dict[str, Any] = dict(self.settings)
            if isinstance(new_data, dict):
                merged.update(new_data)
            self.settings = self._sanitize(merged)
            self._write_unlocked(self.settings)
            return dict(self.settings)

    def reset(self) -> Dict[str, Any]:
        with self._lock:
            self.settings = dict(DEFAULT_SETTINGS)
            self._write_unlocked(self.settings)
            return dict(self.settings)
