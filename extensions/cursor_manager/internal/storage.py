from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.extension_manager import get_userdata_path
from core.logger import logger

from .constants import SUPPORTED_EXTENSIONS, SYSTEM_CURSOR_IDS

EXT_ID = "cursor_manager"
DEFAULT_CONFIG: Dict[str, Any] = {
    "active_pack": "",
    "auto_apply_on_startup": True,
    "slot_overrides": {},
    "linux_default_theme": "",
}


def get_storage_root() -> Path:
    root = get_userdata_path(EXT_ID)
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_packs_dir() -> Path:
    packs = get_storage_root() / "packs"
    packs.mkdir(parents=True, exist_ok=True)
    return packs


def get_config_path() -> Path:
    return get_storage_root() / "config.json"


def ensure_storage() -> Path:
    root = get_storage_root()
    get_packs_dir()
    cfg_path = get_config_path()
    if not cfg_path.exists():
        save_config(dict(DEFAULT_CONFIG))
    return root


def sanitize_pack_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip())
    return cleaned.strip("._-")


def load_config() -> Dict[str, Any]:
    ensure_storage()
    cfg_path = get_config_path()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return dict(DEFAULT_CONFIG)
        merged = dict(DEFAULT_CONFIG)
        merged.update(raw)
        if not isinstance(merged.get("slot_overrides"), dict):
            merged["slot_overrides"] = {}
        return merged
    except Exception as exc:
        logger.error(f"Cursor Manager failed to load config: {exc}")
        return dict(DEFAULT_CONFIG)


def save_config(config: Dict[str, Any]) -> None:
    cfg_path = get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(config, indent=4), encoding="utf-8")
    tmp_path.replace(cfg_path)


def create_pack(pack_name: str) -> Path:
    safe_name = sanitize_pack_name(pack_name)
    if not safe_name:
        raise ValueError("Pack name must contain letters or numbers.")
    pack_dir = get_packs_dir() / safe_name
    pack_dir.mkdir(parents=True, exist_ok=True)
    return pack_dir


def delete_pack(pack_name: str) -> bool:
    safe_name = sanitize_pack_name(pack_name)
    if not safe_name:
        return False
    pack_dir = get_packs_dir() / safe_name
    if not pack_dir.exists() or not pack_dir.is_dir():
        return False
    try:
        from send2trash import send2trash
        send2trash(str(pack_dir))
    except Exception:
        shutil.rmtree(pack_dir)
    config = load_config()
    if config.get("active_pack") == safe_name:
        config["active_pack"] = ""
    overrides = config.get("slot_overrides", {})
    if safe_name in overrides:
        overrides.pop(safe_name, None)
    save_config(config)
    return True


def import_cursor_files(pack_name: str, source_paths: List[Path]) -> List[str]:
    pack_dir = create_pack(pack_name)
    imported: List[str] = []
    for src in source_paths:
        if not src.exists() or not src.is_file():
            continue
        if src.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        dest = pack_dir / src.name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        imported.append(dest.name)
    return imported


def list_packs() -> List[Dict[str, Any]]:
    packs_dir = get_packs_dir()
    results: List[Dict[str, Any]] = []
    for item in sorted(packs_dir.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_dir():
            continue
        files = sorted(
            f.name
            for f in item.iterdir()
            if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
        )
        mapping = resolve_pack_files(item.name)
        results.append(
            {
                "name": item.name,
                "file_count": len(files),
                "matched_slots": len(mapping),
                "files": files,
            }
        )
    return results


def resolve_pack_files(pack_name: str) -> Dict[str, Path]:
    safe_name = sanitize_pack_name(pack_name)
    if not safe_name:
        return {}
    pack_dir = get_packs_dir() / safe_name
    if not pack_dir.exists() or not pack_dir.is_dir():
        return {}

    files = sorted(
        f
        for f in pack_dir.iterdir()
        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    resolved: Dict[str, Path] = {}

    # Match filenames containing OCR_* slot names (case-insensitive)
    for file_path in files:
        upper_name = file_path.name.upper()
        for slot_name in SYSTEM_CURSOR_IDS:
            if slot_name in upper_name and slot_name not in resolved:
                resolved[slot_name] = file_path

    # Apply explicit per-pack slot overrides from config.json
    config = load_config()
    pack_overrides = config.get("slot_overrides", {}).get(safe_name, {})
    if isinstance(pack_overrides, dict):
        for slot_name, filename in pack_overrides.items():
            if slot_name not in SYSTEM_CURSOR_IDS or not isinstance(filename, str):
                continue
            candidate = pack_dir / filename
            if candidate.exists() and candidate.is_file():
                resolved[slot_name] = candidate

    return resolved


def set_slot_override(pack_name: str, slot_name: str, filename: Optional[str]) -> Dict[str, Any]:
    safe_name = sanitize_pack_name(pack_name)
    if not safe_name:
        raise ValueError("Invalid pack name.")
    if slot_name not in SYSTEM_CURSOR_IDS:
        raise ValueError(f"Unknown cursor slot: {slot_name}")

    config = load_config()
    overrides = config.setdefault("slot_overrides", {})
    pack_map = overrides.setdefault(safe_name, {})
    if filename:
        pack_map[slot_name] = filename
    else:
        pack_map.pop(slot_name, None)
    save_config(config)
    return config
