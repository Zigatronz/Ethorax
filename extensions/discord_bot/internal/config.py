from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Dict, List, Set

from core.extension_manager import get_userdata_path
from core.logger import logger


# Supported Discord image attachment extensions for VLM queries
DISCORD_IMAGE_EXTENSIONS: Set[str] = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

# Default persistent configuration schema for discord_bot
DEFAULT_CONFIG: Dict[str, Any] = {
    "bot_token": "",
    "command_prefix": "!",
    "allow_dm": True,
    "mention_only_in_guilds": True,
    "allowed_channel_ids": [],
    "admin_user_ids": [],
    "member_user_ids": [],
    "max_history_turns": 10,
    "auto_start_on_active": True,
}

# Access-denied reply for unauthorized users
ACCESS_DENIED_MESSAGE: str = "Access denied: You do not have permission to use Ethorax resources."

# Maximum tool-chaining iterations per Discord turn
MAX_TOOL_CHAIN_STEPS: int = 4

# Safe Discord message chunk size below the 2000-character limit
DISCORD_MAX_CHUNK_LEN: int = 1950


def get_config_path() -> Path:
    # Resolves isolated extension userdata path: userdata/extensions/discord_bot/config.json
    return get_userdata_path("discord_bot") / "config.json"


def _normalize_id_list(raw_list: Any) -> List[str]:
    # Normalizes Discord snowflake ID lists into clean deduplicated string entries
    cleaned: List[str] = []
    seen: Set[str] = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            val: str = str(item).strip()
            if val and val not in seen:
                seen.add(val)
                cleaned.append(val)
    return cleaned


def _mask_token(token: str) -> str:
    # Returns a safe redacted preview of the bot token for debug logging
    clean: str = str(token or "").strip()
    if not clean:
        return "<empty>"
    if len(clean) <= 10:
        return f"<set:{len(clean)}chars>"
    return f"{clean[:4]}...{clean[-4:]} ({len(clean)} chars)"


def load_bot_config() -> Dict[str, Any]:
    # Loads config.json from userdata/extensions/discord_bot/ with default fallback
    cfg_path: Path = get_config_path()
    merged: Dict[str, Any] = dict(DEFAULT_CONFIG)
    if cfg_path.is_file():
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                disk_data: Any = json.load(fh)
            if isinstance(disk_data, dict):
                merged.update(disk_data)
        except Exception as exc:
            logger.error(f"[discord_bot] Failed to read config.json: {exc}", exc_info=True)
    else:
        logger.debug(f"[discord_bot] config.json not found at {cfg_path}; creating defaults.")
        save_bot_config(merged)

    merged["bot_token"] = str(merged.get("bot_token", "")).strip()
    merged["command_prefix"] = str(merged.get("command_prefix", "!")).strip() or "!"
    merged["allow_dm"] = bool(merged.get("allow_dm", True))
    merged["mention_only_in_guilds"] = bool(merged.get("mention_only_in_guilds", True))
    merged["allowed_channel_ids"] = _normalize_id_list(merged.get("allowed_channel_ids", []))
    merged["admin_user_ids"] = _normalize_id_list(merged.get("admin_user_ids", []))
    merged["member_user_ids"] = _normalize_id_list(merged.get("member_user_ids", []))
    try:
        merged["max_history_turns"] = max(1, min(40, int(merged.get("max_history_turns", 10))))
    except Exception:
        merged["max_history_turns"] = 10
    merged["auto_start_on_active"] = bool(merged.get("auto_start_on_active", True))
    logger.debug(
        f"[discord_bot] Loaded config: token={_mask_token(merged['bot_token'])}, "
        f"prefix='{merged['command_prefix']}', allow_dm={merged['allow_dm']}, "
        f"mention_only={merged['mention_only_in_guilds']}, "
        f"allowed_channels={len(merged['allowed_channel_ids'])}, "
        f"admins={len(merged['admin_user_ids'])}, members={len(merged['member_user_ids'])}, "
        f"max_history_turns={merged['max_history_turns']}"
    )
    return merged


def save_bot_config(config: Dict[str, Any]) -> bool:
    # Persists config.json with 4-space JSON indentation
    cfg_path: Path = get_config_path()
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        payload: Dict[str, Any] = dict(DEFAULT_CONFIG)
        payload.update(config)
        payload["bot_token"] = str(payload.get("bot_token", "")).strip()
        payload["command_prefix"] = str(payload.get("command_prefix", "!")).strip() or "!"
        payload["allow_dm"] = bool(payload.get("allow_dm", True))
        payload["mention_only_in_guilds"] = bool(payload.get("mention_only_in_guilds", True))
        payload["allowed_channel_ids"] = _normalize_id_list(payload.get("allowed_channel_ids", []))
        payload["admin_user_ids"] = _normalize_id_list(payload.get("admin_user_ids", []))
        payload["member_user_ids"] = _normalize_id_list(payload.get("member_user_ids", []))
        payload["max_history_turns"] = max(1, min(40, int(payload.get("max_history_turns", 10))))
        payload["auto_start_on_active"] = bool(payload.get("auto_start_on_active", True))
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=4)
        logger.info(
            f"[discord_bot] Saved config.json (token={_mask_token(payload['bot_token'])}, "
            f"admins={len(payload['admin_user_ids'])}, members={len(payload['member_user_ids'])}, "
            f"channels={len(payload['allowed_channel_ids'])})"
        )
        return True
    except Exception as exc:
        logger.error(f"[discord_bot] Failed to save config.json: {exc}", exc_info=True)
        return False
