from __future__ import annotations
import asyncio
import threading
from typing import Any, Dict, List, Optional, Tuple

from core.logger import logger
from core.notification import notification_manager
from extensions.discord_bot.internal.actions import DiscordActionsMixin
from extensions.discord_bot.internal.config import load_bot_config
from extensions.discord_bot.internal.llm_bridge import DiscordLLMMixin
from extensions.discord_bot.internal.message_handler import DiscordMessageHandlerMixin


class DiscordBotService(DiscordActionsMixin, DiscordMessageHandlerMixin, DiscordLLMMixin):
    # Event-driven zero-CPU-idle Discord Bot controller running in a single daemon asyncio thread
    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client: Any = None
        self._running: bool = False
        self._connected: bool = False
        self._bot_username: str = ""
        self._bot_user_id: str = ""
        self._guild_count: int = 0
        self._last_error: str = ""
        self._history_map: Dict[str, List[Dict[str, Any]]] = {}
        self._wizard_window: Any = None

    def resolve_user_role(self, user_id: str, config: Optional[Dict[str, Any]] = None) -> str:
        # Evaluates Discord User ID against RBAC groups: Admin, Member, or Guest
        cfg: Dict[str, Any] = config if config is not None else load_bot_config()
        uid: str = str(user_id).strip()
        if uid in cfg.get("admin_user_ids", []):
            return "Admin"
        if uid in cfg.get("member_user_ids", []):
            return "Member"
        return "Guest"

    def get_status(self) -> Dict[str, Any]:
        # Returns structured runtime telemetry for discord_bot_status and Setup Wizard UI
        cfg: Dict[str, Any] = load_bot_config()
        latency_ms: Optional[float] = None
        with self._lock:
            is_connected: bool = self._connected
            is_running: bool = self._running
            username: str = self._bot_username
            guild_count: int = self._guild_count
            last_error: str = self._last_error
            client = self._client

        if is_connected and client is not None:
            try:
                raw_latency: float = float(getattr(client, "latency", 0.0))
                if raw_latency == raw_latency and raw_latency >= 0.0:
                    latency_ms = round(raw_latency * 1000.0, 1)
                guild_count = len(getattr(client, "guilds", []))
            except Exception:
                latency_ms = None

        return {
            "status": "online" if is_connected else ("connecting" if is_running else "offline"),
            "online": is_connected,
            "running": is_running,
            "bot_username": username or "Not connected",
            "latency_ms": latency_ms,
            "guild_count": guild_count,
            "admin_count": len(cfg.get("admin_user_ids", [])),
            "member_count": len(cfg.get("member_user_ids", [])),
            "token_configured": bool(cfg.get("bot_token", "")),
            "command_prefix": cfg.get("command_prefix", "!"),
            "last_error": last_error,
        }

    def start(self) -> Tuple[bool, str]:
        # Spawns the single daemon asyncio thread if token is configured and discord.py is installed
        cfg: Dict[str, Any] = load_bot_config()
        token: str = str(cfg.get("bot_token", "")).strip()
        if not token:
            msg: str = "Discord Bot Token is not configured yet. Open the Discord Bot Wizard to set it."
            with self._lock:
                self._last_error = msg
            logger.info(f"[discord_bot] {msg}")
            return False, msg

        try:
            import discord
        except ImportError:
            err_msg: str = (
                "The 'discord.py' package is not installed. "
                "Install it with: pip install discord.py"
            )
            with self._lock:
                self._last_error = err_msg
            logger.error(f"[discord_bot] {err_msg}")
            notification_manager.notify(
                title="Discord Bot Dependency Missing",
                message=err_msg,
                level="error",
            )
            return False, err_msg

        with self._lock:
            if self._running and self._thread is not None and self._thread.is_alive():
                return True, "Discord Bot is already running."
            self._running = True
            self._connected = False
            self._last_error = ""

        thread: threading.Thread = threading.Thread(
            target=self._run_event_loop,
            args=(token, discord),
            name="Ethorax-DiscordBot",
            daemon=True,
        )
        with self._lock:
            self._thread = thread
        thread.start()
        logger.info("[discord_bot] Background asyncio Discord Bot thread started.")
        return True, "Discord Bot starting..."

    def stop(self) -> Tuple[bool, str]:
        # Gracefully closes the Discord client and joins the background asyncio thread
        with self._lock:
            loop = self._loop
            client = self._client
            thread = self._thread
            was_running: bool = self._running or (thread is not None and thread.is_alive())
            self._running = False

        if not was_running:
            return True, "Discord Bot is already stopped."

        if loop is not None and client is not None and not loop.is_closed():
            try:
                fut = asyncio.run_coroutine_threadsafe(client.close(), loop)
                fut.result(timeout=6.0)
            except Exception as exc:
                logger.debug(f"[discord_bot] Client close returned: {exc}")

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5.0)

        with self._lock:
            self._connected = False
            self._bot_username = ""
            self._bot_user_id = ""
            self._guild_count = 0
            self._client = None
            self._loop = None
            self._thread = None

        logger.info("[discord_bot] Discord Bot stopped cleanly.")
        return True, "Discord Bot stopped."

    def restart(self) -> Tuple[bool, str]:
        # Stops any running Discord client and starts fresh with latest config.json
        self.stop()
        return self.start()

    def _run_event_loop(self, token: str, discord_mod: Any) -> None:
        # Runs the isolated asyncio event loop with minimal gateway intents for ~0% idle CPU
        loop: asyncio.AbstractEventLoop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        intents = discord_mod.Intents.default()
        intents.message_content = True
        intents.presences = False
        intents.typing = False

        client = discord_mod.Client(intents=intents)
        service = self

        @client.event
        async def on_ready() -> None:
            user_str: str = str(client.user) if client.user else "Unknown"
            user_id_str: str = str(client.user.id) if client.user else ""
            guilds_cnt: int = len(client.guilds)
            guild_names: List[str] = [str(getattr(g, "name", g.id)) for g in client.guilds]
            with service._lock:
                service._connected = True
                service._bot_username = user_str
                service._bot_user_id = user_id_str
                service._guild_count = guilds_cnt
                service._last_error = ""
            logger.info(
                f"[discord_bot] Connected as '{user_str}' (id={user_id_str}) across {guilds_cnt} guild(s)."
            )
            logger.debug(f"[discord_bot] Connected guilds: {guild_names}")

        @client.event
        async def on_disconnect() -> None:
            with service._lock:
                service._connected = False
            logger.warning("[discord_bot] Gateway disconnected from Discord.")

        @client.event
        async def on_resumed() -> None:
            with service._lock:
                service._connected = True
            logger.info("[discord_bot] Gateway session resumed with Discord.")

        @client.event
        async def on_message(message: Any) -> None:
            await service._handle_incoming_message(client, message, discord_mod)

        with self._lock:
            self._loop = loop
            self._client = client

        try:
            loop.run_until_complete(client.start(token))
        except Exception as exc:
            err_text: str = f"Discord Bot connection error: {exc}"
            with self._lock:
                self._last_error = err_text
            logger.error(f"[discord_bot] {err_text}")
        finally:
            try:
                if not client.is_closed():
                    loop.run_until_complete(client.close())
            except Exception as close_exc:
                logger.debug(f"[discord_bot] Cleanup close warning: {close_exc}")
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception as gather_exc:
                logger.debug(f"[discord_bot] Pending task cleanup warning: {gather_exc}")
            try:
                loop.close()
            except Exception as loop_exc:
                logger.debug(f"[discord_bot] Loop close warning: {loop_exc}")
            with self._lock:
                self._connected = False
                self._running = False
                self._client = None
                self._loop = None

    def open_wizard_ui(self) -> Dict[str, Any]:
        # Opens the PySide6 Discord Bot Setup Wizard dialog non-blockingly on the UI thread
        logger.debug("[discord_bot] Opening Discord Bot Setup Wizard dialog.")
        try:
            from extensions.discord_bot.gui import DiscordBotWizardDialog

            if self._wizard_window is not None:
                try:
                    self._wizard_window.close()
                except Exception:
                    self._wizard_window = None

            self._wizard_window = DiscordBotWizardDialog(bot_service=self)
            self._wizard_window.show()
            self._wizard_window.raise_()
            self._wizard_window.activateWindow()
            logger.info("[discord_bot] Discord Bot Setup Wizard opened successfully.")
            return {
                "status": "success",
                "action": "opened_discord_bot_wizard",
                "message": "Discord Bot Setup Wizard opened.",
            }
        except Exception as exc:
            logger.error(f"[discord_bot] Failed to open Setup Wizard UI: {exc}", exc_info=True)
            return {"status": "error", "message": f"Failed to open Discord Bot Wizard: {exc}"}


# Singleton service instance shared across lifecycle hooks, tools, and Setup Wizard GUI
discord_bot_service: DiscordBotService = DiscordBotService()
