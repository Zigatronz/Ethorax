from __future__ import annotations
import asyncio
from typing import Any, Dict, List, Optional

from core.logger import logger
from extensions.discord_bot.internal.config import load_bot_config, save_bot_config
from extensions.discord_bot.internal.utils import split_discord_message


class DiscordActionsMixin():
    # Synchronous thread-safe wrappers for Discord Bot read/write/RBAC tool calls

    def send_message_sync(
        self,
        target_id: str,
        message_text: str,
        target_type: str = "channel",
    ) -> Dict[str, Any]:
        # Dispatches a Discord message from desktop Ethorax tools into the running asyncio loop
        clean_id: str = str(target_id).strip()
        if not clean_id.isdigit():
            return {"status": "error", "message": f"Invalid numeric Discord ID: '{target_id}'"}

        with self._lock:  # type: ignore[attr-defined]
            loop = self._loop  # type: ignore[attr-defined]
            client = self._client  # type: ignore[attr-defined]
            connected = self._connected  # type: ignore[attr-defined]

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        async def _dispatch() -> Dict[str, Any]:
            numeric_id: int = int(clean_id)
            chunks: List[str] = split_discord_message(message_text)
            if target_type == "user":
                user_obj = client.get_user(numeric_id)
                if user_obj is None:
                    user_obj = await client.fetch_user(numeric_id)
                if user_obj is None:
                    return {"status": "error", "message": f"Discord user {clean_id} not found."}
                for chunk in chunks:
                    await user_obj.send(chunk)
                return {
                    "status": "success",
                    "message": f"Sent {len(chunks)} message chunk(s) via DM to user {clean_id}.",
                }

            channel_obj = client.get_channel(numeric_id)
            if channel_obj is None:
                channel_obj = await client.fetch_channel(numeric_id)
            if channel_obj is None or not hasattr(channel_obj, "send"):
                return {"status": "error", "message": f"Discord channel {clean_id} not found or not sendable."}
            for chunk in chunks:
                await channel_obj.send(chunk)
            return {
                "status": "success",
                "message": f"Sent {len(chunks)} message chunk(s) to channel {clean_id}.",
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_dispatch(), loop)
            return dict(future.result(timeout=15.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed to send message: {exc}")
            return {"status": "error", "message": f"Failed to send Discord message: {exc}"}

    def list_guilds_and_channels_sync(self, guild_filter: str = "") -> Dict[str, Any]:
        # Lists connected Discord guilds and their text channels from the running client
        with self._lock:  # type: ignore[attr-defined]
            loop = self._loop  # type: ignore[attr-defined]
            client = self._client  # type: ignore[attr-defined]
            connected = self._connected  # type: ignore[attr-defined]

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        clean_filter: str = str(guild_filter or "").strip().lower()

        async def _collect() -> Dict[str, Any]:
            guilds_out: List[Dict[str, Any]] = []
            for guild in list(getattr(client, "guilds", []) or []):
                g_id: str = str(getattr(guild, "id", ""))
                g_name: str = str(getattr(guild, "name", g_id))
                if clean_filter and clean_filter not in g_name.lower() and clean_filter not in g_id.lower():
                    continue
                channels_out: List[Dict[str, Any]] = []
                for ch in list(getattr(guild, "text_channels", []) or []):
                    channels_out.append(
                        {
                            "channel_id": str(getattr(ch, "id", "")),
                            "name": str(getattr(ch, "name", "")),
                            "category": str(getattr(getattr(ch, "category", None), "name", "") or ""),
                        }
                    )
                guilds_out.append(
                    {
                        "guild_id": g_id,
                        "guild_name": g_name,
                        "member_count": int(getattr(guild, "member_count", 0) or 0),
                        "text_channels": channels_out,
                    }
                )
            return {
                "status": "success",
                "guild_count": len(guilds_out),
                "guilds": guilds_out,
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_collect(), loop)
            return dict(future.result(timeout=15.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed listing guilds/channels: {exc}")
            return {"status": "error", "message": f"Failed listing Discord guilds/channels: {exc}"}

    def read_messages_sync(
        self,
        target_id: str,
        limit: int = 15,
        target_type: str = "channel",
    ) -> Dict[str, Any]:
        # Reads recent messages from a Discord channel or user DM channel
        clean_id: str = str(target_id or "").strip()
        if not clean_id.isdigit():
            return {"status": "error", "message": f"Invalid numeric Discord ID: '{target_id}'"}

        safe_limit: int = max(1, min(50, int(limit or 15)))
        clean_type: str = str(target_type or "channel").strip().lower()

        with self._lock:  # type: ignore[attr-defined]
            loop = self._loop  # type: ignore[attr-defined]
            client = self._client  # type: ignore[attr-defined]
            connected = self._connected  # type: ignore[attr-defined]

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        async def _fetch_history() -> Dict[str, Any]:
            numeric_id: int = int(clean_id)
            target_channel: Any = None
            target_label: str = clean_id

            if clean_type == "user":
                user_obj = client.get_user(numeric_id)
                if user_obj is None:
                    user_obj = await client.fetch_user(numeric_id)
                if user_obj is None:
                    return {"status": "error", "message": f"Discord user {clean_id} not found."}
                target_channel = user_obj.dm_channel or await user_obj.create_dm()
                target_label = f"DM:{getattr(user_obj, 'name', clean_id)}"
            else:
                target_channel = client.get_channel(numeric_id)
                if target_channel is None:
                    target_channel = await client.fetch_channel(numeric_id)
                if target_channel is None or not hasattr(target_channel, "history"):
                    return {"status": "error", "message": f"Discord channel {clean_id} not found or unreadable."}
                target_label = str(getattr(target_channel, "name", clean_id))

            rows: List[Dict[str, Any]] = []
            async for msg in target_channel.history(limit=safe_limit):
                author = getattr(msg, "author", None)
                created_at = getattr(msg, "created_at", None)
                att_names: List[str] = [
                    str(getattr(a, "filename", "file")) for a in list(getattr(msg, "attachments", []) or [])
                ]
                rows.append(
                    {
                        "message_id": str(getattr(msg, "id", "")),
                        "author_id": str(getattr(author, "id", "")) if author is not None else "",
                        "author_name": str(getattr(author, "display_name", getattr(author, "name", "Unknown")))
                        if author is not None
                        else "Unknown",
                        "timestamp": created_at.strftime("%Y-%m-%d %H:%M:%S UTC") if created_at is not None else "",
                        "content": str(getattr(msg, "content", "") or ""),
                        "attachments": att_names,
                    }
                )
            rows.reverse()
            return {
                "status": "success",
                "target_id": clean_id,
                "target_type": clean_type,
                "target_name": target_label,
                "count": len(rows),
                "messages": rows,
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_fetch_history(), loop)
            return dict(future.result(timeout=20.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed reading Discord messages: {exc}")
            return {"status": "error", "message": f"Failed reading Discord messages: {exc}"}

    def list_members_sync(
        self,
        guild_id: str = "",
        search: str = "",
        limit: int = 50,
    ) -> Dict[str, Any]:
        # Lists members visible in connected guilds alongside their Ethorax RBAC roles
        with self._lock:  # type: ignore[attr-defined]
            loop = self._loop  # type: ignore[attr-defined]
            client = self._client  # type: ignore[attr-defined]
            connected = self._connected  # type: ignore[attr-defined]

        if not connected or loop is None or client is None or loop.is_closed():
            return {"status": "error", "message": "Discord Bot is currently offline."}

        clean_gid: str = str(guild_id or "").strip()
        q_low: str = str(search or "").strip().lower()
        safe_limit: int = max(1, min(200, int(limit or 50)))
        cfg: Dict[str, Any] = load_bot_config()

        async def _collect_members() -> Dict[str, Any]:
            members_out: List[Dict[str, Any]] = []
            for guild in list(getattr(client, "guilds", []) or []):
                g_id: str = str(getattr(guild, "id", ""))
                if clean_gid and g_id != clean_gid:
                    continue
                g_name: str = str(getattr(guild, "name", g_id))
                for m in list(getattr(guild, "members", []) or []):
                    m_id: str = str(getattr(m, "id", ""))
                    u_name: str = str(getattr(m, "name", ""))
                    d_name: str = str(getattr(m, "display_name", u_name))
                    if q_low and q_low not in u_name.lower() and q_low not in d_name.lower() and q_low not in m_id:
                        continue
                    members_out.append(
                        {
                            "user_id": m_id,
                            "username": u_name,
                            "display_name": d_name,
                            "is_bot": bool(getattr(m, "bot", False)),
                            "guild_id": g_id,
                            "guild_name": g_name,
                            "ethorax_role": self.resolve_user_role(m_id, cfg),  # type: ignore[attr-defined]
                        }
                    )
                    if len(members_out) >= safe_limit:
                        break
                if len(members_out) >= safe_limit:
                    break
            return {
                "status": "success",
                "count": len(members_out),
                "members": members_out,
            }

        try:
            future = asyncio.run_coroutine_threadsafe(_collect_members(), loop)
            return dict(future.result(timeout=15.0))
        except Exception as exc:
            logger.error(f"[discord_bot] Failed listing Discord members: {exc}")
            return {"status": "error", "message": f"Failed listing Discord members: {exc}"}

    def manage_access_group(
        self,
        action: str = "list_groups",
        user_id: str = "",
        role: str = "",
        channel_id: str = "",
        allow_dm: Optional[bool] = None,
        mention_only_in_guilds: Optional[bool] = None,
        command_prefix: Optional[str] = None,
    ) -> Dict[str, Any]:
        # Reads or modifies Discord Bot RBAC groups (Admin/Member) and channel/DM policies in config.json
        clean_action: str = str(action or "list_groups").strip().lower()
        cfg: Dict[str, Any] = load_bot_config()
        admins: List[str] = list(cfg.get("admin_user_ids", []))
        members: List[str] = list(cfg.get("member_user_ids", []))
        channels: List[str] = list(cfg.get("allowed_channel_ids", []))

        if clean_action == "list_groups":
            return {
                "status": "success",
                "admin_user_ids": admins,
                "member_user_ids": members,
                "allowed_channel_ids": channels,
                "allow_dm": bool(cfg.get("allow_dm", True)),
                "mention_only_in_guilds": bool(cfg.get("mention_only_in_guilds", True)),
                "command_prefix": str(cfg.get("command_prefix", "!")),
            }

        if clean_action == "set_user_role":
            uid: str = str(user_id or "").strip()
            target_role: str = str(role or "").strip().lower()
            if not uid.isdigit():
                return {"status": "error", "message": f"Valid numeric user_id is required (got '{user_id}')."}
            admins = [x for x in admins if x != uid]
            members = [x for x in members if x != uid]
            if target_role == "admin":
                admins.append(uid)
            elif target_role == "member":
                members.append(uid)
            elif target_role != "guest":
                return {"status": "error", "message": f"Invalid role '{role}'. Use 'Admin', 'Member', or 'Guest'."}
            cfg["admin_user_ids"] = admins
            cfg["member_user_ids"] = members
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Updated Discord user {uid} to role '{target_role.capitalize()}'.",
                "admin_user_ids": admins,
                "member_user_ids": members,
            }

        if clean_action == "remove_user":
            uid = str(user_id or "").strip()
            if not uid.isdigit():
                return {"status": "error", "message": f"Valid numeric user_id is required (got '{user_id}')."}
            admins = [x for x in admins if x != uid]
            members = [x for x in members if x != uid]
            cfg["admin_user_ids"] = admins
            cfg["member_user_ids"] = members
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Removed Discord user {uid} from Admin and Member groups (now Guest).",
                "admin_user_ids": admins,
                "member_user_ids": members,
            }

        if clean_action == "add_allowed_channel":
            cid: str = str(channel_id or "").strip()
            if not cid.isdigit():
                return {"status": "error", "message": f"Valid numeric channel_id is required (got '{channel_id}')."}
            if cid not in channels:
                channels.append(cid)
            cfg["allowed_channel_ids"] = channels
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Added Discord channel {cid} to allowed channels.",
                "allowed_channel_ids": channels,
            }

        if clean_action == "remove_allowed_channel":
            cid = str(channel_id or "").strip()
            if not cid.isdigit():
                return {"status": "error", "message": f"Valid numeric channel_id is required (got '{channel_id}')."}
            channels = [x for x in channels if x != cid]
            cfg["allowed_channel_ids"] = channels
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": f"Removed Discord channel {cid} from allowed channels.",
                "allowed_channel_ids": channels,
            }

        if clean_action == "update_policy":
            if allow_dm is not None:
                cfg["allow_dm"] = bool(allow_dm)
            if mention_only_in_guilds is not None:
                cfg["mention_only_in_guilds"] = bool(mention_only_in_guilds)
            if command_prefix is not None and str(command_prefix).strip():
                cfg["command_prefix"] = str(command_prefix).strip()
            save_bot_config(cfg)
            return {
                "status": "success",
                "message": "Updated Discord Bot access policy.",
                "allow_dm": bool(cfg.get("allow_dm", True)),
                "mention_only_in_guilds": bool(cfg.get("mention_only_in_guilds", True)),
                "command_prefix": str(cfg.get("command_prefix", "!")),
            }

        return {
            "status": "error",
            "message": f"Unsupported action '{action}'.",
        }
