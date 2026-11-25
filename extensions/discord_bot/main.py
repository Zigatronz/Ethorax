from __future__ import annotations
from typing import Any, Callable, Dict, Optional

from core.logger import logger
from extensions.discord_bot.internal import (
    ACCESS_DENIED_MESSAGE,
    DEFAULT_CONFIG,
    DISCORD_IMAGE_EXTENSIONS,
    DISCORD_MAX_CHUNK_LEN,
    MAX_TOOL_CHAIN_STEPS,
    DiscordBotService,
    _detect_discord_image_ext,
    _download_url_bytes_sync,
    _execute_ethorax_tool_threadsafe,
    _filter_candidate_tools_for_prompt,
    _is_image_attachment,
    _is_pdf_attachment,
    _mask_token,
    _normalize_id_list,
    _ollama_post_json,
    discord_bot_service,
    get_config_path,
    load_bot_config,
    save_bot_config,
    split_discord_message,
)


def on_active() -> None:
    # Ethorax extension activation hook: auto-starts bot in background thread if configured
    logger.debug("[discord_bot] Lifecycle hook on_active() invoked.")
    cfg: Dict[str, Any] = load_bot_config()
    if cfg.get("bot_token") and bool(cfg.get("auto_start_on_active", True)):
        ok, msg = discord_bot_service.start()
        if ok:
            logger.info(f"[discord_bot] on_active: {msg}")
        else:
            logger.warning(f"[discord_bot] on_active: {msg}")
    else:
        logger.info("[discord_bot] Extension activated (waiting for Bot Token in Setup Wizard).")


def on_deactive() -> None:
    # Ethorax extension deactivation hook: cleanly shuts down Discord client and thread
    logger.debug("[discord_bot] Lifecycle hook on_deactive() invoked.")
    discord_bot_service.stop()
    if discord_bot_service._wizard_window is not None:
        try:
            discord_bot_service._wizard_window.close()
        except Exception:
            discord_bot_service._wizard_window = None


def discord_bot_status(**kwargs: Any) -> Dict[str, Any]:
    # Tool: returns current Discord Bot connection telemetry
    status_info: Dict[str, Any] = discord_bot_service.get_status()
    logger.debug(f"[discord_bot] Tool 'discord_bot_status' returned: {status_info}")
    return {
        "status": "success",
        "result": status_info,
    }


def discord_bot_control(action: str = "status", **kwargs: Any) -> Dict[str, Any]:
    # Tool: starts, stops, or restarts the Discord Bot worker
    clean_action: str = str(action).strip().lower()
    logger.info(f"[discord_bot] Tool 'discord_bot_control' requested action='{clean_action}'")
    if clean_action == "start":
        ok, msg = discord_bot_service.start()
    elif clean_action == "stop":
        ok, msg = discord_bot_service.stop()
    elif clean_action == "restart":
        ok, msg = discord_bot_service.restart()
    else:
        logger.warning(f"[discord_bot] Unsupported discord_bot_control action='{action}'")
        return {
            "status": "error",
            "message": f"Unsupported action '{action}'. Use 'start', 'stop', or 'restart'.",
        }
    bot_status: Dict[str, Any] = discord_bot_service.get_status()
    logger.debug(f"[discord_bot] Tool 'discord_bot_control' action='{clean_action}' ok={ok} msg='{msg}'")
    return {
        "status": "success" if ok else "error",
        "message": msg,
        "bot_status": bot_status,
    }


def discord_send_message(
    target_id: str = "",
    message: str = "",
    target_type: str = "channel",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: sends a message via Discord Bot to a channel or user ID
    clean_target: str = str(target_id).strip()
    clean_type: str = str(target_type or "channel").strip().lower()
    logger.info(
        f"[discord_bot] Tool 'discord_send_message' target_type='{clean_type}' target_id='{clean_target}' "
        f"chars={len(str(message))}"
    )
    if not clean_target or not str(message).strip():
        logger.warning("[discord_bot] Tool 'discord_send_message' rejected: missing target_id or message.")
        return {
            "status": "error",
            "message": "Both 'target_id' and 'message' are required.",
        }
    return discord_bot_service.send_message_sync(
        target_id=clean_target,
        message_text=str(message),
        target_type=clean_type,
    )


def discord_list_guilds_and_channels(guild_filter: str = "", **kwargs: Any) -> Dict[str, Any]:
    # Tool: lists connected Discord servers and their text channels
    return discord_bot_service.list_guilds_and_channels_sync(guild_filter=guild_filter)


def discord_read_messages(
    target_id: str = "",
    limit: int = 15,
    target_type: str = "channel",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: reads recent messages from a Discord channel or user DM
    return discord_bot_service.read_messages_sync(
        target_id=target_id,
        limit=limit,
        target_type=target_type,
    )


def discord_list_members(
    guild_id: str = "",
    search: str = "",
    limit: int = 50,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: lists Discord guild members with Ethorax RBAC roles
    return discord_bot_service.list_members_sync(
        guild_id=guild_id,
        search=search,
        limit=limit,
    )


def discord_manage_access_group(
    action: str = "list_groups",
    user_id: str = "",
    role: str = "",
    channel_id: str = "",
    allow_dm: Optional[bool] = None,
    mention_only_in_guilds: Optional[bool] = None,
    command_prefix: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tool: inspects or modifies Discord Bot Admin/Member groups and channel/DM settings
    return discord_bot_service.manage_access_group(
        action=action,
        user_id=user_id,
        role=role,
        channel_id=channel_id,
        allow_dm=allow_dm,
        mention_only_in_guilds=mention_only_in_guilds,
        command_prefix=command_prefix,
    )


def open_discord_bot_wizard(**kwargs: Any) -> Dict[str, Any]:
    # Tool: launches the basic Setup Wizard GUI for configuring the Discord Bot
    logger.debug("[discord_bot] Tool 'open_discord_bot_wizard' invoked.")
    return discord_bot_service.open_wizard_ui()


def execute(tool_name: str = "open_discord_bot_wizard", **kwargs: Any) -> Dict[str, Any]:
    # Compatibility dispatcher routing generic execute() calls to the appropriate Discord Bot tool
    logger.debug(f"[discord_bot] Compatibility execute() routing tool_name='{tool_name}' args={kwargs}")
    dispatch_map: Dict[str, Callable[..., Dict[str, Any]]] = {
        "discord_bot_status": discord_bot_status,
        "discord_bot_control": discord_bot_control,
        "discord_send_message": discord_send_message,
        "discord_list_guilds_and_channels": discord_list_guilds_and_channels,
        "discord_read_messages": discord_read_messages,
        "discord_list_members": discord_list_members,
        "discord_manage_access_group": discord_manage_access_group,
        "open_discord_bot_wizard": open_discord_bot_wizard,
    }
    handler = dispatch_map.get(str(tool_name).strip(), open_discord_bot_wizard)
    return handler(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    # Secondary fallback alias expected by ToolExtractor
    return execute(**kwargs)
