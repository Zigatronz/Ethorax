from __future__ import annotations
import asyncio
import json
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Tuple

from core.chat import (
    resolve_ethorax_path,
    save_chat_image_bytes,
    save_chat_pdf_bytes,
)
from core.deep_research import deep_research_engine
from core.logger import logger
from core.searxng import searxng_manager
from core.settings import get_configured_vlm_model, load_settings
from core.toolextractor import tool_extractor
from extensions.discord_bot.internal.config import ACCESS_DENIED_MESSAGE, load_bot_config
from extensions.discord_bot.internal.llm_bridge import _execute_ethorax_tool_threadsafe
from extensions.discord_bot.internal.utils import (
    _detect_discord_image_ext,
    _download_url_bytes_sync,
    _is_image_attachment,
    _is_pdf_attachment,
    split_discord_message,
)


class DiscordMessageHandlerMixin():
    # Incoming Discord message filtering, prefix commands, media capture, and LLM dispatch mixin

    def _should_trigger_on_message(
        self,
        client: Any,
        message: Any,
        cfg: Dict[str, Any],
        discord_mod: Any,
    ) -> Tuple[bool, str, bool]:
        # Checks DM/guild filters, allowed channels, prefix commands, and @Bot mentions
        if message.author.bot:
            return False, "", False
        if client.user is not None and message.author.id == client.user.id:
            return False, "", False

        is_dm: bool = isinstance(message.channel, discord_mod.DMChannel)
        ch_id: str = str(message.channel.id)
        author_id: str = str(message.author.id)
        if is_dm:
            if not bool(cfg.get("allow_dm", True)):
                logger.debug(f"[discord_bot] Ignoring DM from user={author_id} (allow_dm=False)")
                return False, "", False
        else:
            allowed_channels: List[str] = list(cfg.get("allowed_channel_ids", []))
            if allowed_channels and ch_id not in allowed_channels:
                logger.debug(
                    f"[discord_bot] Ignoring message in channel={ch_id} from user={author_id} "
                    "(channel not in allowed_channel_ids)"
                )
                return False, "", False

        raw_content: str = str(message.content or "").strip()
        attachments_list: List[Any] = list(getattr(message, "attachments", []) or [])
        has_media_att: bool = any(
            _is_image_attachment(att) or _is_pdf_attachment(att) for att in attachments_list
        )
        if not raw_content and not has_media_att:
            logger.debug(f"[discord_bot] Ignoring empty message content from user={author_id} in channel={ch_id}")
            return False, "", False

        prefix: str = str(cfg.get("command_prefix", "!")).strip() or "!"
        if raw_content.startswith(prefix):
            cmd_body: str = raw_content[len(prefix):].strip()
            logger.debug(
                f"[discord_bot] Triggered via prefix '{prefix}' from user={author_id} "
                f"in {'DM' if is_dm else f'channel={ch_id}'}: {cmd_body[:120]!r}"
            )
            return True, cmd_body, True

        if is_dm:
            logger.debug(
                f"[discord_bot] Triggered via DM from user={author_id} "
                f"(has_media={has_media_att}): {raw_content[:120]!r}"
            )
            return True, raw_content, False

        mention_only: bool = bool(cfg.get("mention_only_in_guilds", True))
        if mention_only:
            if client.user is None:
                return False, "", False
            mention_a: str = f"<@{client.user.id}>"
            mention_b: str = f"<@!{client.user.id}>"
            if mention_a not in raw_content and mention_b not in raw_content:
                logger.debug(
                    f"[discord_bot] Ignoring guild message in channel={ch_id} from user={author_id} "
                    "(mention_only_in_guilds=True and bot not mentioned)"
                )
                return False, "", False
            stripped: str = raw_content.replace(mention_a, "").replace(mention_b, "").strip()
            logger.debug(
                f"[discord_bot] Triggered via guild @mention from user={author_id} in channel={ch_id} "
                f"(has_media={has_media_att}): {stripped[:120]!r}"
            )
            return True, stripped, False

        logger.debug(
            f"[discord_bot] Triggered via open guild channel={ch_id} from user={author_id} "
            f"(has_media={has_media_att}): {raw_content[:120]!r}"
        )
        return True, raw_content, False

    async def _send_chunked_reply(self, message: Any, text: str) -> None:
        # Replies to Discord message in <=1950 char chunks
        chunks: List[str] = split_discord_message(text)
        logger.debug(
            f"[discord_bot] Sending reply to channel={message.channel.id} "
            f"(chars={len(text)}, chunks={len(chunks)})"
        )
        for idx, chunk in enumerate(chunks):
            if idx == 0:
                await message.reply(chunk, mention_author=False)
            else:
                await message.channel.send(chunk)

    async def _handle_incoming_message(self, client: Any, message: Any, discord_mod: Any) -> None:
        # Enforces RBAC before processing prefix commands or Ollama LLM turns
        turn_start_ts: float = time.time()
        cfg: Dict[str, Any] = load_bot_config()
        triggered, body, is_prefix_cmd = self._should_trigger_on_message(client, message, cfg, discord_mod)
        if not triggered:
            return

        user_id: str = str(message.author.id)
        author_name: str = str(getattr(message.author, "name", user_id))
        role: str = self.resolve_user_role(user_id, cfg)  # type: ignore[attr-defined]
        context_key: str = f"{message.channel.id}:{user_id}"
        logger.info(
            f"[discord_bot] Incoming {'prefix command' if is_prefix_cmd else 'message'} from "
            f"'{author_name}' (id={user_id}, role={role}, channel={message.channel.id})"
        )
        logger.debug(f"[discord_bot] Message payload (context={context_key}): {body[:200]!r}")

        # Fast-path prefix commands (no LLM invocation needed)
        if is_prefix_cmd:
            parts: List[str] = body.split(maxsplit=1)
            cmd_name: str = parts[0].lower() if parts else ""
            cmd_rest: str = parts[1].strip() if len(parts) > 1 else ""

            if cmd_name == "whoami":
                logger.debug(f"[discord_bot] Handling !whoami for user={user_id} role={role}")
                await self._send_chunked_reply(
                    message,
                    f"Discord User ID: `{user_id}`\nEthorax Role: **{role}**",
                )
                return

            if role == "Guest":
                logger.warning(f"[discord_bot] RBAC denied prefix command '!{cmd_name}' for Guest user={user_id}")
                await self._send_chunked_reply(message, ACCESS_DENIED_MESSAGE)
                return

            if cmd_name == "clear":
                prev_len: int = len(self._history_map.get(context_key, []))  # type: ignore[attr-defined]
                self._history_map.pop(context_key, None)  # type: ignore[attr-defined]
                logger.info(f"[discord_bot] Cleared {prev_len} cached message(s) for context={context_key}")
                await self._send_chunked_reply(message, "Conversation context cleared.")
                return

            if cmd_name == "tools":
                if role != "Admin":
                    logger.warning(f"[discord_bot] RBAC denied '!tools' for role={role} user={user_id}")
                    await self._send_chunked_reply(
                        message,
                        "Access denied: Only **Admin** users may list or execute Ethorax tools.",
                    )
                    return
                summaries: List[Dict[str, str]] = tool_extractor.get_tool_summaries()
                logger.debug(f"[discord_bot] Returning {len(summaries)} tool summaries for !tools")
                if not summaries:
                    await self._send_chunked_reply(message, "No enabled Ethorax tools found.")
                    return
                lines: List[str] = [f"**Enabled Ethorax Tools ({len(summaries)}):**"]
                for tool_item in summaries:
                    lines.append(f"- `{tool_item['name']}`: {tool_item['description']}")
                await self._send_chunked_reply(message, "\n".join(lines))
                return

            if cmd_name == "run":
                if role != "Admin":
                    logger.warning(f"[discord_bot] RBAC denied '!run' for role={role} user={user_id}")
                    await self._send_chunked_reply(
                        message,
                        "Access denied: Only **Admin** users may execute Ethorax tools.",
                    )
                    return
                if not cmd_rest:
                    await self._send_chunked_reply(
                        message,
                        "Usage: `!run <tool_name> [json_args]`",
                    )
                    return
                run_parts: List[str] = cmd_rest.split(maxsplit=1)
                tool_name: str = run_parts[0].strip()
                tool_args: Dict[str, Any] = {}
                if len(run_parts) > 1 and run_parts[1].strip():
                    try:
                        parsed_args = json.loads(run_parts[1].strip())
                        if not isinstance(parsed_args, dict):
                            await self._send_chunked_reply(
                                message,
                                "Error: `[json_args]` must be a JSON object (e.g. `{\"key\": \"value\"}`).",
                            )
                            return
                        tool_args = parsed_args
                    except Exception as exc:
                        logger.debug(f"[discord_bot] Invalid JSON args for !run '{tool_name}': {exc}")
                        await self._send_chunked_reply(
                            message,
                            f"Invalid JSON arguments: `{exc}`",
                        )
                        return

                logger.info(f"[discord_bot] Executing direct Admin !run tool='{tool_name}' args={tool_args}")
                async with message.channel.typing():
                    loop = asyncio.get_running_loop()
                    result_data = await loop.run_in_executor(
                        None,
                        _execute_ethorax_tool_threadsafe,
                        tool_name,
                        tool_args,
                    )
                formatted_out: str = json.dumps(result_data, indent=4)
                await self._send_chunked_reply(
                    message,
                    f"**Tool `{tool_name}` result:**\n```json\n{formatted_out}\n```",
                )
                return

            if cmd_name == "research":
                if role != "Admin":
                    logger.warning(f"[discord_bot] RBAC denied '!research' for role={role} user={user_id}")
                    await self._send_chunked_reply(
                        message,
                        "Access denied: Only **Admin** users may run Deep Research.",
                    )
                    return
                if not searxng_manager.is_available():
                    await self._send_chunked_reply(
                        message,
                        "Deep Research requires an active approved SearXNG instance in Ethorax Settings.",
                    )
                    return
                if not cmd_rest:
                    await self._send_chunked_reply(
                        message,
                        "Usage: `!research <topic or research question>`",
                    )
                    return
                logger.info(f"[discord_bot] Executing Admin !research topic='{cmd_rest[:120]}'")
                async with message.channel.typing():
                    loop = asyncio.get_running_loop()
                    res_obj: Dict[str, Any] = await loop.run_in_executor(
                        None,
                        deep_research_engine.run_research,
                        cmd_rest,
                    )
                if str(res_obj.get("status", "")).lower() != "success":
                    await self._send_chunked_reply(
                        message,
                        f"Deep Research failed: {res_obj.get('message', 'Unknown error')}",
                    )
                    return
                report_text: str = str(
                    res_obj.get("report_markdown") or res_obj.get("report", "No report produced.")
                )
                await self._send_chunked_reply(message, report_text)
                res_images: List[str] = list(res_obj.get("image_paths", []) or [])
                if res_images:
                    files_to_send: List[Any] = []
                    for rel_img in res_images[:3]:
                        abs_img: Path = resolve_ethorax_path(rel_img)
                        if abs_img.is_file():
                            files_to_send.append(discord_mod.File(str(abs_img)))
                    if files_to_send:
                        try:
                            await message.channel.send(files=files_to_send)
                        except Exception as img_exc:
                            logger.debug(f"[discord_bot] Failed sending research images: {img_exc}")
                return

            logger.debug(f"[discord_bot] Unrecognized prefix '!{cmd_name}'; falling through to LLM turn.")
            if not body:
                return

        if role == "Guest":
            logger.warning(f"[discord_bot] RBAC denied LLM message for Guest user={user_id}")
            await self._send_chunked_reply(message, ACCESS_DENIED_MESSAGE)
            return

        # Collect image and PDF attachments from current message, replied-to message, and embeds
        source_messages: List[Any] = [message]
        msg_ref: Any = getattr(message, "reference", None)
        if msg_ref is not None:
            ref_msg: Any = getattr(msg_ref, "resolved", None)
            if ref_msg is None and getattr(msg_ref, "message_id", None):
                try:
                    ref_msg = await message.channel.fetch_message(int(msg_ref.message_id))
                except Exception as ref_exc:
                    logger.debug(f"[discord_bot] Could not fetch replied-to message: {ref_exc}")
            if ref_msg is not None:
                source_messages.append(ref_msg)

        image_attachments: List[Any] = []
        pdf_attachments: List[Any] = []
        embed_image_urls: List[str] = []

        for src_msg in source_messages:
            for att in list(getattr(src_msg, "attachments", []) or []):
                if _is_image_attachment(att):
                    image_attachments.append(att)
                elif _is_pdf_attachment(att):
                    pdf_attachments.append(att)
            for emb in list(getattr(src_msg, "embeds", []) or []):
                emb_img = getattr(emb, "image", None)
                emb_thumb = getattr(emb, "thumbnail", None)
                for candidate_obj in (emb_img, emb_thumb):
                    cand_url: str = str(getattr(candidate_obj, "url", "") or "").strip()
                    if cand_url and cand_url.lower().startswith(("http://", "https://")) and cand_url not in embed_image_urls:
                        embed_image_urls.append(cand_url)

        saved_image_rel_paths: List[str] = []
        saved_pdf_rel_paths: List[str] = []
        loop = asyncio.get_running_loop()

        if image_attachments or (not image_attachments and embed_image_urls):
            ethorax_settings: Dict[str, Any] = load_settings()
            configured_vlm: str = get_configured_vlm_model(ethorax_settings)
            if image_attachments and not configured_vlm:
                logger.warning(
                    f"[discord_bot] User={user_id} sent {len(image_attachments)} image(s) but vlm_model is unset."
                )
                await self._send_chunked_reply(
                    message,
                    "Image input requires a Vision Language Model (VLM) such as `moondream:latest` "
                    "to be configured in Ethorax **Settings -> AI & Ollama**.",
                )
                return

            if configured_vlm:
                for att in image_attachments[:4]:
                    raw_img_bytes: bytes = b""
                    att_name: str = str(getattr(att, "filename", "image.png") or "image.png")
                    att_ct: str = str(getattr(att, "content_type", "") or "")
                    try:
                        raw_img_bytes = await att.read()
                    except Exception as read_exc:
                        logger.warning(
                            f"[discord_bot] att.read() failed for '{att_name}' ({read_exc}); trying CDN URL fallback."
                        )
                    if not raw_img_bytes:
                        fallback_url: str = str(getattr(att, "url", "") or getattr(att, "proxy_url", "") or "")
                        if fallback_url:
                            try:
                                raw_img_bytes = await loop.run_in_executor(
                                    None,
                                    _download_url_bytes_sync,
                                    fallback_url,
                                )
                            except Exception as dl_exc:
                                logger.error(
                                    f"[discord_bot] CDN fallback download failed for '{att_name}': {dl_exc}"
                                )
                    if raw_img_bytes:
                        ext: str = _detect_discord_image_ext(raw_img_bytes, filename=att_name, content_type=att_ct)
                        rel_path: str = save_chat_image_bytes(raw_img_bytes, ext=ext)
                        saved_image_rel_paths.append(rel_path)
                        logger.info(
                            f"[discord_bot] Saved Discord image '{att_name}' ({len(raw_img_bytes)} bytes) -> '{rel_path}'"
                        )

                if not saved_image_rel_paths and embed_image_urls:
                    for emb_u in embed_image_urls[:2]:
                        try:
                            raw_emb: bytes = await loop.run_in_executor(None, _download_url_bytes_sync, emb_u)
                            if raw_emb:
                                ext = _detect_discord_image_ext(raw_emb, filename=urllib.parse.urlparse(emb_u).path)
                                rel_path = save_chat_image_bytes(raw_emb, ext=ext)
                                saved_image_rel_paths.append(rel_path)
                                logger.info(
                                    f"[discord_bot] Saved Discord embed image ({len(raw_emb)} bytes) -> '{rel_path}'"
                                )
                        except Exception as emb_exc:
                            logger.debug(f"[discord_bot] Embed image download skipped: {emb_exc}")

        for pdf_att in pdf_attachments[:3]:
            raw_pdf: bytes = b""
            pdf_name: str = str(getattr(pdf_att, "filename", "document.pdf") or "document.pdf")
            try:
                raw_pdf = await pdf_att.read()
            except Exception as pdf_exc:
                fallback_pdf_url: str = str(getattr(pdf_att, "url", "") or getattr(pdf_att, "proxy_url", "") or "")
                if fallback_pdf_url:
                    try:
                        raw_pdf = await loop.run_in_executor(None, _download_url_bytes_sync, fallback_pdf_url)
                    except Exception:
                        logger.error(f"[discord_bot] Failed downloading PDF '{pdf_name}': {pdf_exc}")
            if raw_pdf:
                rel_pdf: str = save_chat_pdf_bytes(raw_pdf, original_name=pdf_name)
                saved_pdf_rel_paths.append(rel_pdf)
                logger.info(f"[discord_bot] Saved Discord PDF '{pdf_name}' ({len(raw_pdf)} bytes) -> '{rel_pdf}'")

        if not body and not saved_image_rel_paths and not saved_pdf_rel_paths:
            await self._send_chunked_reply(
                message,
                f"Hello! You are authorized as **{role}**. Ask a question or type `{cfg.get('command_prefix', '!')}whoami`.",
            )
            return

        if body:
            effective_prompt: str = body
        elif saved_image_rel_paths:
            effective_prompt = "Describe and analyze this image."
        else:
            effective_prompt = "Summarize this attached PDF document."

        async with message.channel.typing():
            reply_text: str = await loop.run_in_executor(
                None,
                self._run_llm_turn_sync,  # type: ignore[attr-defined]
                context_key,
                effective_prompt,
                role,
                int(cfg.get("max_history_turns", 10)),
                saved_image_rel_paths,
                saved_pdf_rel_paths,
            )

        await self._send_chunked_reply(message, reply_text)
        total_ms: float = (time.time() - turn_start_ts) * 1000.0
        logger.debug(
            f"[discord_bot] Completed Discord message turn for context={context_key} "
            f"in {total_ms:.1f}ms (reply_chars={len(reply_text)}, "
            f"images={len(saved_image_rel_paths)}, pdfs={len(saved_pdf_rel_paths)})"
        )
