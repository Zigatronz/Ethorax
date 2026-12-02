from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from core.extension_manager import get_userdata_path
from core.logger import logger
from extensions.process_guard.internal.constants import EXT_ID, MAX_HISTORY_ENTRIES


STORAGE_LOCK: threading.RLock = threading.RLock()


def ensure_userdata_dir() -> Path:
    return get_userdata_path(EXT_ID)


def get_rules_path() -> Path:
    return ensure_userdata_dir() / "rules.json"


def get_state_path() -> Path:
    return ensure_userdata_dir() / "state.json"


def get_history_path() -> Path:
    return ensure_userdata_dir() / "history.json"


def atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path = path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(payload, indent=4, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)


def load_rules() -> List[Dict[str, Any]]:
    with STORAGE_LOCK:
        path: Path = get_rules_path()
        if not path.is_file():
            return []
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("rules"), list):
                return [dict(r) for r in data["rules"] if isinstance(r, dict)]
        except Exception as exc:
            logger.error(f"[{EXT_ID}] Failed to read rules.json: {exc}")
        return []


def save_rules(rules: List[Dict[str, Any]]) -> None:
    with STORAGE_LOCK:
        atomic_write_json(get_rules_path(), {"version": 1, "rules": rules})


def load_state() -> Dict[str, Any]:
    with STORAGE_LOCK:
        path: Path = get_state_path()
        if not path.is_file():
            return {"suspended": {}}
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if not isinstance(data.get("suspended"), dict):
                    data["suspended"] = {}
                return data
        except Exception as exc:
            logger.error(f"[{EXT_ID}] Failed to read state.json: {exc}")
        return {"suspended": {}}


def save_state(state: Dict[str, Any]) -> None:
    with STORAGE_LOCK:
        atomic_write_json(get_state_path(), state)


def load_history(limit: int = 100) -> List[Dict[str, Any]]:
    with STORAGE_LOCK:
        path: Path = get_history_path()
        if not path.is_file():
            return []
        try:
            data: Any = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                entries: List[Dict[str, Any]] = [
                    dict(item) for item in data["entries"] if isinstance(item, dict)
                ]
                if limit > 0:
                    return entries[-limit:][::-1]
                return entries[::-1]
        except Exception as exc:
            logger.error(f"[{EXT_ID}] Failed to read history.json: {exc}")
        return []


def record_history(
    action: str,
    target: str,
    details: str,
    level: str = "notify",
    rule_id: str = "",
) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "timestamp": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        "epoch": time.time(),
        "action": str(action or "").strip(),
        "target": str(target or "").strip(),
        "details": str(details or "").strip(),
        "level": str(level or "notify").strip().lower(),
        "rule_id": str(rule_id or "").strip(),
    }
    with STORAGE_LOCK:
        path: Path = get_history_path()
        entries: List[Dict[str, Any]] = []
        if path.is_file():
            try:
                raw: Any = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
                    entries = [dict(x) for x in raw["entries"] if isinstance(x, dict)]
            except Exception as exc:
                logger.warning(f"[{EXT_ID}] Resetting unreadable history.json: {exc}")
        entries.append(entry)
        if len(entries) > MAX_HISTORY_ENTRIES:
            entries = entries[-MAX_HISTORY_ENTRIES:]
        atomic_write_json(path, {"version": 1, "entries": entries})
    return entry


def clear_history() -> None:
    with STORAGE_LOCK:
        atomic_write_json(get_history_path(), {"version": 1, "entries": []})
