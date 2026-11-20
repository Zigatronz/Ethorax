from __future__ import annotations
import importlib.util
import json
import re
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from PySide6.QtCore import QObject, QThread, Signal
from core.logger import logger
from core.settings import load_settings, get_setting, update_setting
from core.extension_manager import extension_manager
from core.notification import notification_manager, theme_manager
from core.create_extension import scaffold_extension


# Base directory for the Ethorax application
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Path to system constants
CONSTANTS_PATH: Path = BASE_DIR / "core" / "constants.json"

# Tools that construct Qt widgets, open dialogs, or trigger Qt application lifecycle actions
UI_BOUND_TOOLS: Set[str] = {
    "open_settings",
    "create_extension",
    "open_discord_bot_wizard",
    "send_notification",
    "exit_app",
    "restart_app",
    "reload_extensions",
}

# Tool name prefixes that indicate interactive GUI/window launchers
UI_BOUND_TOOL_PREFIXES: Tuple[str, ...] = (
    "open_",
    "show_",
)

# Core tools that are ONLY exposed when an approved SearXNG instance is available
SEARXNG_ONLY_TOOLS: Set[str] = {
    "web_search",
    "fetch_webpage",
    "deep_research",
}


def is_ui_bound_tool(tool_name: str) -> bool:
    # Returns True only when a tool requires Qt main-thread execution (widgets, dialogs, or app lifecycle)
    clean_name: str = str(tool_name).strip().lower()
    if not clean_name:
        return False
    if clean_name in UI_BOUND_TOOLS:
        return True
    if clean_name.startswith(UI_BOUND_TOOL_PREFIXES):
        return True

    # Allow extensions to explicitly opt into UI-thread execution in manifest.json
    try:
        enabled_exts: Dict[str, Dict[str, Any]] = extension_manager.get_enabled_extensions()
        for manifest in enabled_exts.values():
            if not bool(manifest.get("requires_ui_thread", False)):
                continue
            for tool_def in manifest.get("tools", []):
                fn_name: str = str(tool_def.get("function", {}).get("name", "")).strip().lower()
                if fn_name == clean_name:
                    return True
    except Exception as exc:
        logger.debug(f"Failed to check extension requires_ui_thread metadata for '{clean_name}': {exc}")

    return False


def get_core_tool_schemas() -> List[Dict[str, Any]]:
    # Loads built-in core tool schemas from constants.json
    if not CONSTANTS_PATH.is_file():
        return []
    try:
        with open(CONSTANTS_PATH, "r", encoding="utf-8") as file_handle:
            data: Dict[str, Any] = json.load(file_handle)
            return list(data.get("core_tools", []))
    except Exception as exc:
        logger.error(f"Error loading core tools: {exc}")
        return []


def _extract_semantic_keyword_tools(prompt: str, tool_summaries: List[Dict[str, str]]) -> List[str]:
    # Maps natural-language intent tokens and stems to candidate tool names for reliable multi-tool filtering
    prompt_lower: str = prompt.lower()
    words: set[str] = set(re.findall(r"[a-z0-9_]+", prompt_lower))
    valid_names: set[str] = {tool["name"] for tool in tool_summaries}
    matched: List[str] = []

    intent_synonyms: Dict[str, List[str]] = {
        "get_current_datetime": [
            "time", "date", "datetime", "clock", "hour", "minute", "today",
            "tonight", "morning", "afternoon", "evening", "day", "timezone",
            "am", "pm", "11pm", "12pm", "midnight", "noon", "now", "current",
        ],
        "send_notification": [
            "notify", "notification", "notifications", "alert", "remind",
            "reminder", "popup", "toast", "blast",
        ],
        "open_settings": [
            "settings", "preferences", "configure", "options",
        ],
        "get_setting": [
            "setting", "settings", "config", "configuration", "log_level",
            "hotkey", "theme", "debounce", "port", "host",
        ],
        "change_setting": [
            "change", "set", "update", "modify", "switch", "setting",
            "settings", "log_level", "hotkey", "theme", "username",
        ],
        "create_extension": [
            "create", "scaffold", "new", "template", "wizard", "extension",
        ],
        "manage_extension": [
            "enable", "disable", "toggle", "extension", "extensions", "plugin",
        ],
        "clear_chat_history": [
            "clear", "reset", "wipe", "fresh", "history",
        ],
        "open_cookie_jar": [
            "cookie", "cookiejar", "fortune", "jar",
        ],
        "discord_bot_status": [
            "discord", "bot", "status", "online", "latency", "guild",
        ],
        "discord_bot_control": [
            "discord", "bot", "start", "stop", "restart",
        ],
        "discord_send_message": [
            "discord", "send", "message", "channel", "dm", "post",
        ],
        "open_discord_bot_wizard": [
            "discord", "wizard", "setup", "token", "bot", "configure",
        ],
        "exit_app": [
            "exit", "quit", "terminate", "shutdown",
        ],
        "reload_extensions": [
            "reload", "refresh", "rescan", "extensions",
        ],
        "restart_app": [
            "restart", "reboot", "relaunch",
        ],
        "list_mesh_peers": [
            "mesh", "peer", "peers", "machine", "machines", "devices", "lan", "remote",
        ],
        "send_remote_notification": [
            "remote", "mesh", "peer", "machine", "send", "notify", "notification", "alert",
        ],
        "run_remote_tool": [
            "remote", "mesh", "peer", "machine", "run", "execute", "control",
        ],
        "web_search": [
            "search", "web", "online", "internet", "google", "searxng", "lookup",
            "news", "latest", "find", "article", "price", "who", "what",
        ],
        "fetch_webpage": [
            "fetch", "scrape", "read", "webpage", "website", "page", "url",
            "http", "https", "link", "summarize", "article",
        ],
        "deep_research": [
            "research", "deep", "investigate", "comprehensive", "report",
            "compare", "comparison", "analysis", "analyze", "in-depth",
        ],
        "get_current_weather": [
            "weather", "temperature", "temp", "humidity", "wind", "outside",
            "hot", "cold", "climate", "forecast", "degrees",
        ],
        "get_hourly_forecast": [
            "hourly", "hour", "feels", "cloud", "clouds", "weather", "forecast",
            "temperature", "wind", "tonight", "afternoon", "morning",
        ],
        "get_daily_forecast": [
            "daily", "week", "weekly", "days", "tomorrow", "sunrise", "sunset",
            "uv", "forecast", "weather", "min", "max",
        ],
        "get_rain_storm_tracking": [
            "rain", "raining", "storm", "storms", "thunderstorm", "precipitation",
            "shower", "showers", "umbrella", "gust", "gusts", "cape", "monsoon",
        ],
        "get_air_quality": [
            "air", "aqi", "haze", "smog", "pollution", "pm25", "pm2", "pm10",
            "dust", "ozone", "quality", "smoke", "visibility",
        ],
        "get_historical_weather": [
            "historical", "history", "past", "yesterday", "last", "archive",
            "previous", "weather", "was",
        ],
    }

    for tool in tool_summaries:
        t_name: str = tool["name"]
        t_lower: str = t_name.lower()
        t_parts: List[str] = [p for p in t_lower.split("_") if len(p) > 2 and p not in ("get", "set", "open", "run")]

        if t_lower in prompt_lower:
            matched.append(t_name)
            continue

        if any(part in words or part in prompt_lower for part in t_parts):
            matched.append(t_name)
            continue

        synonyms: List[str] = intent_synonyms.get(t_name, [])
        if any(
            (syn in words) or (len(syn) >= 4 and syn in prompt_lower) or re.search(r"\b\d{1,2}\s*(?:am|pm)\b", prompt_lower) and t_name == "get_current_datetime"
            for syn in synonyms
        ):
            if t_name in valid_names and t_name not in matched:
                matched.append(t_name)

    return matched


class SLMFilterWorker(QThread):
    # Emits list of predicted tool names upon completion
    filter_completed: Signal = Signal(list)
    # Emits error description if filtering encountered a failure
    filter_failed: Signal = Signal(str)

    def __init__(
        self,
        prompt: str,
        tool_summaries: List[Dict[str, str]],
        host: str,
        port: int,
        model_name: str,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.prompt: str = prompt
        self.tool_summaries: List[Dict[str, str]] = tool_summaries
        self.host: str = host
        self.port: int = port
        self.model_name: str = model_name
        self._is_aborted: bool = False

    def abort(self) -> None:
        # Signals worker to cancel and discard results
        self._is_aborted = True

    def run(self) -> None:
        # Background worker routine querying local Ollama instance with allenporter/xlam:1b
        if not self.prompt.strip() or not self.tool_summaries:
            if not self._is_aborted:
                self.filter_completed.emit([])
            return

        endpoint: str = f"http://{self.host}:{self.port}/api/generate"

        # Format minimal tool candidate list
        tools_formatted: str = "\n".join(
            [f"- {tool['name']}: {tool['description']}" for tool in self.tool_summaries]
        )

        system_instruction: str = (
            "You are a strict, low-latency speculative tool selector for a desktop productivity launcher. "
            "Examine the user prompt and the list of available tools. "
            "Include ALL tools needed to fulfill conditional or multi-step prompts (for example, both a time/state check tool and an action/notification tool). "
            "Output ONLY a valid JSON array of tool name strings that are relevant to fulfilling the user prompt. "
            "If no tools are relevant, output an empty JSON array []. Do not include markdown code blocks or explanations."
        )

        payload_prompt: str = (
            f"Available Tools:\n{tools_formatted}\n\n"
            f"User Prompt:\n{self.prompt}\n\n"
            "JSON array of relevant tool names:"
        )

        # Keep SLM resident in VRAM for 10m on every speculative pass and disable slow thinking chains
        request_body: Dict[str, Any] = {
            "model": self.model_name,
            "prompt": payload_prompt,
            "system": system_instruction,
            "stream": False,
            "think": False,
            "keep_alive": "10m",
            "options": {
                "temperature": 0.0,
                "num_predict": 128,
            },
        }

        logger.debug(f"Executing speculative SLM filter with model '{self.model_name}' for query: '{self.prompt}'")

        keyword_matches: List[str] = _extract_semantic_keyword_tools(self.prompt, self.tool_summaries)

        try:
            raw_data: bytes = json.dumps(request_body).encode("utf-8")
            req: urllib.request.Request = urllib.request.Request(
                endpoint,
                data=raw_data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )

            with urllib.request.urlopen(req, timeout=25.0) as response:
                if self._is_aborted:
                    logger.debug("SLM worker was aborted during network request.")
                    return
                resp_bytes: bytes = response.read()
                resp_json: Dict[str, Any] = json.loads(resp_bytes.decode("utf-8"))
                raw_response: str = str(resp_json.get("response", "")).strip()

            if self._is_aborted:
                return

            # Extract JSON list using regex
            match: Optional[re.Match[str]] = re.search(r"\[.*?\]", raw_response, re.DOTALL)
            matched_names: List[str] = []

            if match:
                try:
                    parsed: Any = json.loads(match.group(0))
                    if isinstance(parsed, list):
                        valid_names: set[str] = {tool["name"] for tool in self.tool_summaries}
                        matched_names = [str(item) for item in parsed if str(item) in valid_names]
                except Exception:
                    matched_names = []

            # Union SLM predictions with semantic keyword matches so multi-step conditional tools are never missed
            for kw_tool in keyword_matches:
                if kw_tool not in matched_names:
                    matched_names.append(kw_tool)

            logger.debug(f"SLM predicted {len(matched_names)} tools: {matched_names}")
            if not self._is_aborted:
                self.filter_completed.emit(matched_names)

        except Exception as exc:
            logger.debug(f"Speculative SLM filter network fallback: {exc}")
            if not self._is_aborted:
                self.filter_completed.emit(keyword_matches)


class ToolExtractor:
    def __init__(self) -> None:
        self._initialized: bool = True

    def get_all_tool_schemas(self) -> List[Dict[str, Any]]:
        # Aggregates built-in core tools (gating SearXNG tools on live availability) and enabled extension tools
        from core.searxng import searxng_manager
        searxng_ready: bool = searxng_manager.is_available()

        schemas: List[Dict[str, Any]] = []
        for core_schema in get_core_tool_schemas():
            fn_name: str = str(core_schema.get("function", {}).get("name", "")).strip()
            if fn_name in SEARXNG_ONLY_TOOLS and not searxng_ready:
                continue
            schemas.append(core_schema)

        enabled_exts: Dict[str, Dict[str, Any]] = extension_manager.get_enabled_extensions()

        for ext_id, manifest in enabled_exts.items():
            ext_tools: List[Dict[str, Any]] = manifest.get("tools", [])
            for tool_def in ext_tools:
                schemas.append(tool_def)

        return schemas

    def get_tool_summaries(self) -> List[Dict[str, str]]:
        # Generates concise 1-sentence summaries for the lightweight SLM
        summaries: List[Dict[str, str]] = []
        all_schemas: List[Dict[str, Any]] = self.get_all_tool_schemas()

        for schema in all_schemas:
            func_data: Dict[str, Any] = schema.get("function", {})
            name: str = func_data.get("name", "")
            desc: str = func_data.get("description", "")
            if name:
                summaries.append({"name": name, "description": desc})

        return summaries

    def filter_schemas_by_names(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        # Filters aggregated tool schemas matching specified tool names
        all_schemas: List[Dict[str, Any]] = self.get_all_tool_schemas()
        name_set: set[str] = set(tool_names)
        return [
            schema for schema in all_schemas
            if schema.get("function", {}).get("name") in name_set
        ]

    def execute_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        # Dispatches and executes either core tools or extension modules
        logger.info(f"Executing tool: '{tool_name}' with arguments: {arguments}")

        # Core tool: get_setting (Requirement 20)
        if tool_name == "get_setting":
            key: str = str(arguments.get("key", "")).strip()
            if not key or key.lower() == "all":
                all_cfg: Dict[str, Any] = load_settings()
                return {"status": "success", "settings": all_cfg}, True
            val: Any = get_setting(key, None)
            if val is None:
                return {"status": "error", "message": f"Setting key '{key}' does not exist"}, True
            return {"status": "success", "key": key, "value": val}, True

        # Core tool: change_setting (Requirement 19 & 20)
        if tool_name == "change_setting":
            key = str(arguments.get("key", "")).strip()
            value: Any = arguments.get("value", "")
            ok, msg = update_setting(key, value)
            if not ok:
                logger.warning(f"Core tool 'change_setting' failed for {key}={value}: {msg}")
                theme_manager.play_sound("error")
                return {"status": "error", "message": msg}, True
            logger.info(f"Core tool 'change_setting' updated {key} -> {value}: {msg}")
            return {"status": "success", "message": msg}, True

        # Core tool: open_settings
        if tool_name == "open_settings":
            focus_tab: str = str(arguments.get("focus_tab", "general")).strip().lower()
            logger.info(f"Core tool 'open_settings' triggered with focus_tab='{focus_tab}'")
            return {"status": "success", "action": "open_settings", "focus_tab": focus_tab}, True

        # Core tool: create_extension (Requirement 26)
        if tool_name == "create_extension":
            ext_name: str = str(arguments.get("ext_name", "")).strip()
            category: str = str(arguments.get("category", "Utilities")).strip()
            template_key: str = str(arguments.get("template_key", "default")).strip().lower()
            description: str = str(arguments.get("description", "")).strip()

            if ext_name:
                ok, ext_id, msg = scaffold_extension(
                    ext_name=ext_name,
                    category=category,
                    template_id=template_key,
                    description=description,
                    open_folder_after=True,
                )
                if ok:
                    return {
                        "status": "success",
                        "extension_id": ext_id,
                        "message": msg,
                        "path": str(BASE_DIR / "extensions" / ext_id),
                    }, True
                theme_manager.play_sound("error")
                return {"status": "error", "message": msg}, True

            return {
                "status": "success",
                "action": "open_create_extension_wizard",
                "template_key": template_key,
                "category": category,
            }, True

        # Core tool: manage_extension (Requirement 20)
        if tool_name == "manage_extension":
            ext_id: str = str(arguments.get("ext_id") or arguments.get("extension_id") or "").strip().lower()
            action_arg: str = str(arguments.get("action", "")).strip().lower()
            if action_arg in ("enable", "disable"):
                should_enable: bool = action_arg == "enable"
            else:
                enable_flag: Any = arguments.get("enable", True)
                should_enable = bool(enable_flag)
                if isinstance(enable_flag, str):
                    should_enable = enable_flag.strip().lower() in ("true", "1", "yes", "enable", "enabled", "on")

            all_exts: Dict[str, Dict[str, Any]] = extension_manager.get_all_extensions()
            if ext_id not in all_exts:
                theme_manager.play_sound("error")
                return {
                    "status": "error",
                    "message": f"Extension '{ext_id}' not found. Available: {list(all_exts.keys())}",
                }, True

            if should_enable:
                success: bool = extension_manager.enable_extension(ext_id)
                action_str: str = "enabled"
            else:
                success = extension_manager.disable_extension(ext_id)
                action_str = "disabled"

            if success:
                return {
                    "status": "success",
                    "message": f"Extension '{ext_id}' has been {action_str}.",
                }, True
            theme_manager.play_sound("error")
            return {
                "status": "error",
                "message": f"Failed to change state for extension '{ext_id}'.",
            }, True

        # Core tool: reload_extensions
        if tool_name == "reload_extensions":
            summary: Dict[str, Any] = extension_manager.reload_extensions()
            return {
                "status": "success",
                "action": "reload_extensions",
                "summary": summary,
                "message": f"Reloaded {summary.get('total', 0)} extensions ({summary.get('active', 0)} active).",
            }, True

        # Core tool: restart_app
        if tool_name == "restart_app":
            logger.info("Core tool 'restart_app' triggered. Initiating application restart.")
            return {"status": "success", "action": "restart_app"}, False

        # Core tool: list_mesh_peers (pure backend read, safe on any worker thread)
        if tool_name == "list_mesh_peers":
            from core.mesh import mesh_manager
            start_ts: float = time.time()
            peers: List[Dict[str, Any]] = mesh_manager.get_paired_peers()
            local_id, local_host = mesh_manager.get_node_identity()
            is_running: bool = mesh_manager.is_running()
            elapsed_ms: float = (time.time() - start_ts) * 1000.0
            logger.debug(
                f"Core tool 'list_mesh_peers' resolved {len(peers)} paired peer(s) in {elapsed_ms:.1f}ms "
                f"(local='{local_host}', port={mesh_manager.active_mesh_port}, running={is_running})"
            )
            return {
                "status": "success",
                "local_node": {
                    "node_id": local_id,
                    "hostname": local_host,
                    "port": mesh_manager.active_mesh_port,
                    "running": is_running,
                },
                "peers": peers,
                "count": len(peers),
            }, True

        # Core tool: send_remote_notification
        if tool_name == "send_remote_notification":
            from core.mesh import mesh_manager
            target_peer: str = str(arguments.get("target_peer", "")).strip()
            title: str = str(arguments.get("title", "Ethorax Mesh Notification")).strip()
            message: str = str(arguments.get("message", "")).strip()
            level: str = str(arguments.get("level", "notify")).strip().lower()
            if level not in ("notify", "warning", "error"):
                level = "notify"
            ok, resp, err = mesh_manager.send_rpc(
                target_peer=target_peer,
                action="notify",
                payload={"title": title, "message": message, "level": level},
                timeout=12.0,
            )
            if not ok:
                theme_manager.play_sound("error")
                return {"status": "error", "message": err}, True
            return {"status": "success", "target_peer": target_peer, "remote_response": resp}, True

        # Core tool: run_remote_tool
        if tool_name == "run_remote_tool":
            from core.mesh import mesh_manager
            target_peer = str(arguments.get("target_peer", "")).strip()
            remote_tool: str = str(arguments.get("tool_name", "")).strip()
            remote_args: Dict[str, Any] = dict(arguments.get("arguments", {}) or {})
            ok, resp, err = mesh_manager.send_rpc(
                target_peer=target_peer,
                action="execute_tool",
                payload={"tool_name": remote_tool, "arguments": remote_args},
                timeout=25.0,
            )
            if not ok:
                theme_manager.play_sound("error")
                return {"status": "error", "message": err}, True
            return {"status": "success", "target_peer": target_peer, "remote_response": resp}, True

        # Core tool: send_notification (Requirement 14)
        if tool_name == "send_notification":
            title = str(arguments.get("title", "Ethorax Notification")).strip()
            message = str(arguments.get("message", "")).strip()
            level = str(arguments.get("level", "notify")).strip().lower()
            if level not in ("notify", "warning", "error"):
                level = "notify"
            notification_manager.notify(title=title, message=message, level=level)
            return {
                "status": "success",
                "message": f"Notification dispatched ({level}): {title}",
            }, True

        # Core tool: web_search (SearXNG online search; requires approved SearXNG instance)
        if tool_name == "web_search":
            from core.searxng import searxng_manager
            if not searxng_manager.is_available():
                return {
                    "status": "error",
                    "message": "SearXNG online search is currently disabled or unavailable.",
                }, True
            query_str: str = str(arguments.get("query", "")).strip()
            try:
                max_results: int = max(1, min(15, int(arguments.get("max_results", 6))))
            except Exception:
                max_results = 6
            categories: str = str(arguments.get("categories", "general")).strip() or "general"
            time_range: str = str(arguments.get("time_range", "")).strip()
            return searxng_manager.search(
                query=query_str,
                max_results=max_results,
                categories=categories,
                time_range=time_range,
            ), True

        # Core tool: fetch_webpage (curl_cffi + trafilatura Markdown extraction)
        if tool_name == "fetch_webpage":
            from core.searxng import searxng_manager
            from core.deep_research import fetch_webpage_markdown
            if not searxng_manager.is_available():
                return {
                    "status": "error",
                    "message": "Webpage fetching requires SearXNG online search to be enabled.",
                }, True
            target_url: str = str(arguments.get("url", "")).strip()
            try:
                max_chars: int = max(500, min(20000, int(arguments.get("max_chars", 7500))))
            except Exception:
                max_chars = 7500
            return fetch_webpage_markdown(target_url, max_chars=max_chars), True

        # Core tool: deep_research (4-block iterative Planner -> SearXNG -> Scrape & Summarize -> Final Report)
        if tool_name == "deep_research":
            from core.searxng import searxng_manager
            from core.deep_research import deep_research_engine
            if not searxng_manager.is_available():
                return {
                    "status": "error",
                    "message": "Deep Research requires an approved SearXNG instance to be active.",
                }, True
            topic_str: str = str(arguments.get("topic", "")).strip()
            try:
                max_iters: int = max(1, min(5, int(arguments.get("max_iterations", 3))))
            except Exception:
                max_iters = 3
            return deep_research_engine.run_research(topic=topic_str, max_iterations=max_iters), True

        # Core tool: clear_chat_history
        if tool_name == "clear_chat_history":
            logger.info("Core tool 'clear_chat_history' triggered")
            return {"status": "success", "action": "clear_chat_history"}, True

        # Core tool: exit_app (matching flow.jpg)
        if tool_name == "exit_app":
            logger.info("Core tool 'exit_app' triggered. Initiating application shutdown.")
            return {"status": "success", "action": "exit_app"}, False

        # Search inside enabled extensions
        enabled_exts: Dict[str, Dict[str, Any]] = extension_manager.get_enabled_extensions()
        for ext_id, manifest in enabled_exts.items():
            tools: List[Dict[str, Any]] = manifest.get("tools", [])
            for t in tools:
                if t.get("function", {}).get("name") == tool_name:
                    # Extension tool found
                    persist_chat: bool = bool(manifest.get("persist_chat", True))
                    main_py_path: Path = Path(manifest["_main_file"])

                    if not main_py_path.is_file():
                        logger.error(f"Missing main entrypoint for extension '{ext_id}': {main_py_path}")
                        theme_manager.play_sound("error")
                        return {"status": "error", "message": f"Missing entrypoint {main_py_path}"}, persist_chat

                    # Reuse singleton module from ExtensionManager so active extension state is preserved
                    try:
                        logger.debug(
                            f"Dispatching extension tool '{tool_name}' on extension '{ext_id}' with args={arguments}"
                        )
                        module = extension_manager.get_module(ext_id)
                        if module is None:
                            err_msg: str = f"Failed to load module for extension '{ext_id}' ({main_py_path})"
                            logger.error(err_msg)
                            theme_manager.play_sound("error")
                            return {"status": "error", "message": err_msg}, persist_chat

                        # Dispatch priority: 1) exact tool-named function, 2) execute(), 3) run()
                        named_fn = getattr(module, tool_name, None)
                        execute_fn = getattr(module, "execute", None)
                        run_fn = getattr(module, "run", None)

                        if callable(named_fn):
                            result: Any = named_fn(**arguments)
                            logger.info(f"Extension '{ext_id}.{tool_name}()' executed: {result}")
                        elif callable(execute_fn):
                            result = execute_fn(**arguments)
                            logger.info(f"Extension '{ext_id}.execute()' executed for '{tool_name}': {result}")
                        elif callable(run_fn):
                            result = run_fn(**arguments)
                            logger.info(f"Extension '{ext_id}.run()' executed for '{tool_name}': {result}")
                        else:
                            err_msg = (
                                f"Extension '{ext_id}' has no callable '{tool_name}()', 'execute()', "
                                f"or 'run()' function in {main_py_path}"
                            )
                            logger.error(err_msg)
                            theme_manager.play_sound("error")
                            return {
                                "status": "error",
                                "message": err_msg,
                            }, persist_chat

                        # Propagate structured status dicts cleanly instead of masking tool errors as success
                        if isinstance(result, dict) and "status" in result:
                            if str(result.get("status", "")).lower() == "error":
                                err_detail: str = str(result.get("message", "Extension tool returned error"))
                                logger.error(f"Extension tool '{ext_id}.{tool_name}' returned error: {err_detail}")
                                theme_manager.play_sound("error")
                            return result, persist_chat

                        return {"status": "success", "result": result}, persist_chat

                    except Exception as exc:
                        logger.error(
                            f"Error executing extension tool '{tool_name}' in '{ext_id}': {exc}",
                            exc_info=True,
                        )
                        theme_manager.play_sound("error")
                        return {"status": "error", "message": str(exc)}, persist_chat

        logger.error(f"Tool '{tool_name}' was requested but not recognized in system or enabled extensions")
        theme_manager.play_sound("error")
        return {"status": "error", "message": f"Tool '{tool_name}' not recognized"}, True


# Global singleton tool extractor instance
tool_extractor: ToolExtractor = ToolExtractor()
