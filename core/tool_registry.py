from __future__ import annotations
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from core.extension_manager import extension_manager
from core.logger import logger
from core.notification import notification_manager, theme_manager
from core.ui.settings.config_store import (
    BASE_DIR,
    CONSTANTS_PATH,
    get_setting,
    load_settings,
    update_setting,
)


# Handler signature: (arguments, context) -> (result_dict, persist_chat_bool)
ToolHandler = Callable[[Dict[str, Any], Optional[Dict[str, Any]]], Tuple[Dict[str, Any], bool]]


def _load_english_stopwords() -> Set[str]:
    # Loads English stopwords from the stop-words package with safe missing-dependency fallback
    try:
        from stop_words import get_stop_words

        return set(get_stop_words("english"))
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency("stop-words", "English stopword filtering")
        return set()


# Stopwords ignored during metadata-driven keyword matching
_STOPWORDS: Set[str] = _load_english_stopwords()

# Common HTTP URL detector for automatic fetch_webpage activation
_URL_PATTERN: re.Pattern[str] = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def _resolve_io_path(raw_path: str) -> Path:
    # Expands user home (~) and resolves relative paths against the Ethorax workspace root
    clean: str = str(raw_path or "").strip()
    if not clean or clean == ".":
        return BASE_DIR.resolve()
    expanded: Path = Path(clean).expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    return (BASE_DIR / expanded).resolve()


def _resolve_io_path_exact(raw_path: str) -> Path:
    # Expands ~ and resolves relative paths against BASE_DIR without dereferencing a final symlink
    clean: str = str(raw_path or "").strip()
    if not clean or clean == ".":
        return BASE_DIR.resolve()
    expanded: Path = Path(clean).expanduser()
    if not expanded.is_absolute():
        expanded = BASE_DIR / expanded
    return Path(os.path.abspath(str(expanded)))


def _unique_non_conflicting_path(candidate: Path) -> Path:
    # Returns a non-conflicting sibling path by appending ' (1)', ' (2)', etc.
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    parent: Path = candidate.parent
    stem: str = candidate.stem
    suffix: str = candidate.suffix
    counter: int = 1
    while True:
        alt: Path = parent / f"{stem} ({counter}){suffix}"
        if not alt.exists() and not alt.is_symlink():
            return alt
        counter += 1


def _move_path_to_trash(target: Path) -> Tuple[bool, str, str]:
    # Non-destructively moves a file or folder to the OS Trash / Recycle Bin
    try:
        from send2trash import send2trash

        send2trash(str(target))
        return True, "send2trash", f"Moved to Trash: '{target}'"
    except ImportError:
        pass
    except Exception as exc:
        return False, "send2trash", f"Failed to move '{target}' to Trash: {exc}"

    # Native Windows Recycle Bin fallback via SHFileOperationW (zero extra dependencies)
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class _SHFILEOPSTRUCTW(ctypes.Structure):
                if ctypes.sizeof(ctypes.c_void_p) == 4:
                    _pack_ = 1
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", wintypes.WORD),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            FO_DELETE: int = 3
            FOF_SILENT: int = 0x0004
            FOF_NOCONFIRMATION: int = 0x0010
            FOF_ALLOWUNDO: int = 0x0040
            FOF_NOERRORUI: int = 0x0400

            op = _SHFILEOPSTRUCTW()
            op.hwnd = None
            op.wFunc = FO_DELETE
            op.pFrom = str(target) + "\0\0"
            op.pTo = None
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
            op.fAnyOperationsAborted = False
            op.hNameMappings = None
            op.lpszProgressTitle = None

            res_code: int = int(ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)))
            if res_code == 0 and not op.fAnyOperationsAborted:
                return True, "win32_recycle_bin", f"Moved to Recycle Bin: '{target}'"
            return (
                False,
                "win32_recycle_bin",
                f"Windows Recycle Bin operation failed for '{target}' (code={res_code}, aborted={bool(op.fAnyOperationsAborted)}).",
            )
        except Exception as exc:
            return False, "win32_recycle_bin", f"Failed to move '{target}' to Recycle Bin: {exc}"

    # macOS Trash fallback (~/.Trash)
    if sys.platform == "darwin":
        try:
            trash_dir: Path = Path.home() / ".Trash"
            trash_dir.mkdir(parents=True, exist_ok=True)
            dest: Path = _unique_non_conflicting_path(trash_dir / target.name)
            shutil.move(str(target), str(dest))
            return True, "macos_trash", f"Moved to Trash: '{target}' -> '{dest}'"
        except Exception as exc:
            return False, "macos_trash", f"Failed to move '{target}' to Trash: {exc}"

    # Linux Trash fallback: gio trash -> trash-put -> FreeDesktop.org Trash spec
    gio_bin: Optional[str] = shutil.which("gio")
    if gio_bin:
        try:
            proc = subprocess.run(
                [gio_bin, "trash", str(target)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0:
                return True, "gio_trash", f"Moved to Trash: '{target}'"
        except Exception as exc:
            logger.debug(f"gio trash fallback failed for '{target}': {exc}")

    trash_put: Optional[str] = shutil.which("trash-put")
    if trash_put:
        try:
            proc = subprocess.run(
                [trash_put, str(target)],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0:
                return True, "trash_cli", f"Moved to Trash: '{target}'"
        except Exception as exc:
            logger.debug(f"trash-put fallback failed for '{target}': {exc}")

    try:
        from urllib.parse import quote

        xdg_data: str = os.environ.get("XDG_DATA_HOME", "").strip()
        trash_root: Path = Path(xdg_data) / "Trash" if xdg_data else (Path.home() / ".local" / "share" / "Trash")
        files_dir: Path = trash_root / "files"
        info_dir: Path = trash_root / "info"
        files_dir.mkdir(parents=True, exist_ok=True)
        info_dir.mkdir(parents=True, exist_ok=True)

        dest = _unique_non_conflicting_path(files_dir / target.name)
        info_file: Path = info_dir / f"{dest.name}.trashinfo"
        deletion_date: str = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        info_content: str = (
            "[Trash Info]\n"
            f"Path={quote(str(target), safe='/')}\n"
            f"DeletionDate={deletion_date}\n"
        )
        info_file.write_text(info_content, encoding="utf-8")
        shutil.move(str(target), str(dest))
        return True, "freedesktop_trash", f"Moved to Trash: '{target}' -> '{dest}'"
    except Exception as exc:
        return False, "freedesktop_trash", f"Failed to move '{target}' to Trash: {exc}" 


def _open_folder_in_file_manager(target_dir: Path) -> Tuple[bool, str]:
    # Opens a local directory in the OS native file manager (Windows Explorer / Ubuntu xdg-open / macOS open)
    resolved: Path = target_dir.resolve()
    if not resolved.exists():
        return False, f"Folder does not exist: '{resolved}'"
    if not resolved.is_dir():
        return False, f"Path is not a directory: '{resolved}'"

    try:
        if sys.platform == "win32":
            os.startfile(str(resolved))  # type: ignore[attr-defined]
            return True, f"Opened folder: '{resolved}'"
        if sys.platform == "darwin":
            subprocess.Popen(
                ["open", str(resolved)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Opened folder: '{resolved}'"

        xdg_open: Optional[str] = shutil.which("xdg-open")
        if xdg_open:
            subprocess.Popen(
                [xdg_open, str(resolved)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Opened folder: '{resolved}'"

        gio_bin: Optional[str] = shutil.which("gio")
        if gio_bin:
            subprocess.Popen(
                [gio_bin, "open", str(resolved)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, f"Opened folder: '{resolved}'"

        return False, "No supported Linux file manager opener found (tried xdg-open and gio)."
    except Exception as exc:
        return False, f"Failed to open folder '{resolved}': {exc}"


ALWAYS_ACTIVE_HIDDEN_TOOLS: Tuple[str, ...] = ("save_memory", "ask_user_clarification")

SAVE_MEMORY_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "save_memory",
        "description": (
            "Save or update a durable personal fact, correction, specialization, preference, project/creation detail, "
            "or anything the user asks you to remember (including 'remember that...' / 'make sure you remember...' "
            "referring to earlier conversation turns). Always call this even if related background info already exists, "
            "because MemoryEngine automatically merges updates."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Concise third-person title under 90 characters starting with 'User' (e.g. 'User specializes in Data Science and AI').",
                },
                "content": {
                    "type": "string",
                    "description": "Complete self-contained third-person fact(s) starting with 'User'.",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "1 to 4 lowercase category tags (e.g. ['education', 'ai', 'ethorax']).",
                },
            },
            "required": ["summary", "content"],
        },
    },
}


def is_hidden_always_active_tool(tool_name: str) -> bool:
    return str(tool_name or "").strip() in ALWAYS_ACTIVE_HIDDEN_TOOLS


def filter_visible_tool_names(tool_names: List[str]) -> List[str]:
    return [
        str(name).strip()
        for name in (tool_names or [])
        if str(name).strip() and str(name).strip() not in ALWAYS_ACTIVE_HIDDEN_TOOLS
    ]


ASK_USER_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "ask_user_clarification",
        "description": (
            "Display an interactive clarification form inside the Ethorax Chat UI when the user's instruction "
            "is genuinely ambiguous or missing critical parameters (e.g., folder/file path, action choice, "
            "URL, date, or time). Do NOT call this for clear prompts, greetings, or direct Q&A."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Short form title (e.g. 'Clarify Folder Watch Task').",
                },
                "message": {
                    "type": "string",
                    "description": "Optional concise 1-sentence explanation of what needs clarification.",
                },
                "fields": {
                    "type": "array",
                    "description": "1 to 6 structured fields to ask the user.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "Unique snake_case key returned in answers.",
                            },
                            "label": {
                                "type": "string",
                                "description": "Human-readable question or field label.",
                            },
                            "type": {
                                "type": "string",
                                "enum": ["text", "choice", "multi_select", "path", "url", "date", "time"],
                                "description": (
                                    "Input control type. Use 'choice' with options (e.g. ['Yes', 'No'] or named actions) "
                                    "for single selection, 'multi_select' for multiple chips, 'path' for files/folders, "
                                    "'url' for links, 'date' for calendar picker (YYYY-MM-DD), 'time' for HH:MM dropdowns, "
                                    "or 'text' for free text."
                                ),
                            },
                            "options": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Selectable option labels (required for choice and multi_select).",
                            },
                            "allow_custom": {
                                "type": "boolean",
                                "description": "For choice/multi_select, allow an 'Other...' custom text option.",
                            },
                            "path_mode": {
                                "type": "string",
                                "enum": ["folder", "file", "any"],
                                "description": "For path fields: whether to browse a folder, file, or either.",
                            },
                            "placeholder": {
                                "type": "string",
                                "description": "Optional hint text for text, path, or url inputs.",
                            },
                            "default": {
                                "type": "string",
                                "description": "Optional pre-selected value (YYYY-MM-DD for date, HH:MM for time, or option label).",
                            },
                            "required": {
                                "type": "boolean",
                                "description": "Whether the user must answer this field (default true).",
                            },
                        },
                        "required": ["id", "label", "type"],
                    },
                },
            },
            "required": ["title", "fields"],
        },
    },
}


def ensure_save_memory_schema(schemas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    # Places save_memory first so it receives primary tool-selection attention
    others: List[Dict[str, Any]] = []
    for item in (schemas or []):
        if not isinstance(item, dict):
            continue
        fn_name: str = str((item.get("function") or {}).get("name", "")).strip()
        if fn_name == "save_memory":
            continue
        others.append(item)
    return [SAVE_MEMORY_TOOL_SCHEMA] + others


def ensure_ask_user_schema(schemas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    # Injects Chat UI-exclusive ask_user_clarification schema without duplicating existing entries
    cleaned: List[Dict[str, Any]] = []
    for item in (schemas or []):
        if not isinstance(item, dict):
            continue
        fn_name: str = str((item.get("function") or {}).get("name", "")).strip()
        if fn_name == "ask_user_clarification":
            continue
        cleaned.append(item)
    return cleaned + [ASK_USER_TOOL_SCHEMA]


class ToolRegistry:
    # Unified metadata-driven registry for core tools and dynamically loaded extension tools
    def __init__(self) -> None:
        self._core_handlers: Dict[str, ToolHandler] = {}
        self._core_ui_bound_overrides: Dict[str, bool] = {}
        self._core_notify_overrides: Dict[str, bool] = {}
        self._cached_metadata: Optional[List[Dict[str, Any]]] = None

    def invalidate_metadata_cache(self) -> None:
        self._cached_metadata = None

    def register_core_tool(
        self,
        name: str,
        ui_bound: Optional[bool] = None,
        notify_on_complete: Optional[bool] = None,
    ) -> Callable[[ToolHandler], ToolHandler]:
        # Decorator registering a core tool handler without hardcoded dispatch chains
        clean_name: str = str(name or "").strip()

        def _decorator(fn: ToolHandler) -> ToolHandler:
            if clean_name:
                self._core_handlers[clean_name] = fn
                if ui_bound is not None:
                    self._core_ui_bound_overrides[clean_name] = bool(ui_bound)
                if notify_on_complete is not None:
                    self._core_notify_overrides[clean_name] = bool(notify_on_complete)
            return fn

        return _decorator

    def _check_requirement(self, requirement: str) -> bool:
        # Evaluates declarative capability requirements declared in tool manifests
        req_key: str = str(requirement or "").strip().lower()
        if not req_key:
            return True
        if req_key == "searxng":
            try:
                from core.searxng import searxng_manager

                return bool(searxng_manager.is_available())
            except Exception:
                return False
        if req_key == "vlm":
            try:
                from core.ui.settings.config_store import get_configured_vlm_model

                return bool(get_configured_vlm_model())
            except Exception:
                return False
        return True

    def _requirements_satisfied(self, raw_tool: Dict[str, Any]) -> bool:
        reqs: Any = raw_tool.get("requires", [])
        if not isinstance(reqs, list) or not reqs:
            return True
        return all(self._check_requirement(str(r)) for r in reqs)

    def _load_raw_core_tools(self) -> List[Dict[str, Any]]:
        if not CONSTANTS_PATH.is_file():
            return []
        try:
            with open(CONSTANTS_PATH, "r", encoding="utf-8") as fh:
                data: Dict[str, Any] = json.load(fh)
            return [t for t in list(data.get("core_tools", []) or []) if isinstance(t, dict)]
        except Exception as exc:
            logger.error(f"Failed to read core_tools from constants.json: {exc}")
            return []

    def _strip_to_ollama_schema(self, raw_tool: Dict[str, Any]) -> Dict[str, Any]:
        # Returns clean Ollama-compatible tool schema stripped of Ethorax internal metadata keys
        return {
            "type": str(raw_tool.get("type", "function")),
            "function": dict(raw_tool.get("function", {})),
        }

    def get_core_tool_schemas(self, include_metadata: bool = False) -> List[Dict[str, Any]]:
        # Returns all currently available core tool schemas from constants.json
        results: List[Dict[str, Any]] = []
        for raw_tool in self._load_raw_core_tools():
            if not self._requirements_satisfied(raw_tool):
                continue
            results.append(dict(raw_tool) if include_metadata else self._strip_to_ollama_schema(raw_tool))
        return results

    def _is_raw_tool_allowed_on_surface(self, raw_tool: Dict[str, Any], surface: str = "default") -> bool:
        # Restricts tools declaring 'surfaces' (e.g. ['chat_ui']) from leaking into bots/RPC/headless surfaces
        raw_surfaces: Any = raw_tool.get("surfaces")
        if raw_surfaces is None:
            return True
        if isinstance(raw_surfaces, str):
            raw_surfaces = [raw_surfaces]
        if not isinstance(raw_surfaces, list) or not raw_surfaces:
            return True
        allowed: Set[str] = {str(s or "").strip().lower() for s in raw_surfaces if str(s or "").strip()}
        if not allowed or "all" in allowed:
            return True
        return str(surface or "default").strip().lower() in allowed

    def get_all_tool_metadata(self, force_refresh: bool = False, surface: str = "default") -> List[Dict[str, Any]]:
        # Aggregates core + enabled extension tool metadata and filters dynamic runtime requirements & surfaces live
        if force_refresh or self._cached_metadata is None:
            raw_combined: List[Dict[str, Any]] = []
            for raw_core in self._load_raw_core_tools():
                item: Dict[str, Any] = dict(raw_core)
                t_name: str = str(item.get("function", {}).get("name", "")).strip()
                if not str(item.get("group", "")).strip() and t_name:
                    item["group"] = f"core:{t_name}"
                raw_combined.append(item)

            enabled_exts: Dict[str, Dict[str, Any]] = extension_manager.get_enabled_extensions()
            for ext_id, manifest in enabled_exts.items():
                ext_group: str = f"ext:{ext_id}"
                for raw_tool in list(manifest.get("tools", []) or []):
                    if not isinstance(raw_tool, dict):
                        continue
                    if "function" in raw_tool and "name" in raw_tool["function"]:
                        ext_item: Dict[str, Any] = dict(raw_tool)
                        if not str(ext_item.get("group", "")).strip():
                            ext_item["group"] = ext_group
                        raw_combined.append(ext_item)

            self._cached_metadata = [dict(item) for item in raw_combined]

        return [
            dict(item)
            for item in self._cached_metadata
            if self._requirements_satisfied(item) and self._is_raw_tool_allowed_on_surface(item, surface=surface)
        ]

    def _resolve_tool_targets(self, raw_tool: Dict[str, Any]) -> Set[str]:
        # Resolves declared execution surfaces ('llm', 'prompt_overlay') with backward-compatible defaults
        explicit_targets: Set[str] = set()
        raw_targets: Any = raw_tool.get("targets")
        if isinstance(raw_targets, str):
            raw_targets = [raw_targets]
        if isinstance(raw_targets, list):
            for entry in raw_targets:
                token: str = str(entry or "").strip().lower()
                if token in ("both", "all"):
                    explicit_targets.update({"llm", "prompt_overlay"})
                elif token in ("llm", "chat"):
                    explicit_targets.add("llm")
                elif token in ("prompt_overlay", "overlay", "launcher"):
                    explicit_targets.add("prompt_overlay")

        has_explicit_bools: bool = ("llm_tool" in raw_tool) or ("prompt_overlay_tool" in raw_tool)
        if explicit_targets:
            targets: Set[str] = set(explicit_targets)
        elif has_explicit_bools:
            targets = set()
            if bool(raw_tool.get("llm_tool", True)):
                targets.add("llm")
            if bool(raw_tool.get("prompt_overlay_tool", False)):
                targets.add("prompt_overlay")
        else:
            # Backward-compatible default: all tools are LLM-capable; zero-required-arg action tools also appear in Prompt Overlay,
            # while read-only query tools (get_*, list_*) stay LLM-only unless explicitly opted in.
            targets = {"llm"}
            func_meta: Dict[str, Any] = dict(raw_tool.get("function") or {})
            func_name_low: str = str(func_meta.get("name", "")).strip().lower()
            params: Dict[str, Any] = dict(func_meta.get("parameters") or {})
            required_params: List[str] = list(params.get("required") or [])
            is_query_tool: bool = func_name_low.startswith(("get_", "list_"))
            if len(required_params) == 0 and not is_query_tool:
                targets.add("prompt_overlay")

        if "llm_tool" in raw_tool:
            if bool(raw_tool.get("llm_tool")):
                targets.add("llm")
            else:
                targets.discard("llm")
        if "prompt_overlay_tool" in raw_tool:
            if bool(raw_tool.get("prompt_overlay_tool")):
                targets.add("prompt_overlay")
            else:
                targets.discard("prompt_overlay")

        return targets

    def _is_raw_llm_tool(self, raw_tool: Dict[str, Any]) -> bool:
        return "llm" in self._resolve_tool_targets(raw_tool)

    def _is_raw_prompt_overlay_tool(self, raw_tool: Dict[str, Any]) -> bool:
        return "prompt_overlay" in self._resolve_tool_targets(raw_tool)

    def _find_raw_tool_metadata(self, tool_name: str) -> Optional[Dict[str, Any]]:
        clean: str = str(tool_name or "").strip()
        if not clean:
            return None
        for raw_tool in self.get_all_tool_metadata():
            if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                return raw_tool
        for raw_tool in self._load_raw_core_tools():
            if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                return raw_tool
        all_exts: Dict[str, Dict[str, Any]] = getattr(
            extension_manager,
            "extensions",
            extension_manager.get_enabled_extensions(),
        )
        for _ext_id, manifest in all_exts.items():
            for raw_tool in list(manifest.get("tools", []) or []):
                if isinstance(raw_tool, dict) and str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                    return raw_tool
        return None

    def is_llm_tool(self, tool_name: str) -> bool:
        raw_tool: Optional[Dict[str, Any]] = self._find_raw_tool_metadata(tool_name)
        return self._is_raw_llm_tool(raw_tool) if raw_tool is not None else False

    def is_prompt_overlay_tool(self, tool_name: str) -> bool:
        raw_tool: Optional[Dict[str, Any]] = self._find_raw_tool_metadata(tool_name)
        return self._is_raw_prompt_overlay_tool(raw_tool) if raw_tool is not None else False

    def should_notify_on_complete(self, tool_name: str, default: bool = True) -> bool:
        # Determines whether a tool should emit a completion toast notification after execution
        clean: str = str(tool_name or "").strip()
        if not clean:
            return default
        if clean in self._core_notify_overrides:
            return self._core_notify_overrides[clean]
        raw_tool: Optional[Dict[str, Any]] = self._find_raw_tool_metadata(clean)
        if raw_tool is not None and "notify_on_complete" in raw_tool:
            return bool(raw_tool.get("notify_on_complete"))
        return default

    def get_prompt_overlay_tools(self) -> List[Dict[str, Any]]:
        # Returns all tools declared (or defaulted) as Prompt Overlay tools without requiring duplicate manifests
        friendly_aliases: Dict[str, str] = {
            "open_settings": "open settings",
            "open_cookie_jar": "open cookiejar",
            "open_discord_bot_wizard": "open discord bot",
            "discord_bot_status": "discord bot status",
            "clear_chat_history": "clear chat history",
            "create_extension": "create new extension",
            "reload_extensions": "reload extensions",
            "restart_app": "restart ethorax",
            "list_mesh_peers": "list mesh peers",
            "exit_app": "exit ethorax",
        }
        results: List[Dict[str, Any]] = []
        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_prompt_overlay_tool(raw_tool):
                continue
            func: Dict[str, Any] = dict(raw_tool.get("function") or {})
            name: str = str(func.get("name", "")).strip()
            if not name:
                continue
            custom_label: str = str(raw_tool.get("prompt_overlay_label", "")).strip()
            display_label: str = custom_label or friendly_aliases.get(name, name.replace("_", " "))
            results.append({
                "tool_name": name,
                "display": display_label,
                "description": str(func.get("description", "")),
                "notify_on_complete": self.should_notify_on_complete(name, default=True),
            })
        return results

    def get_all_tool_schemas(self, surface: str = "default") -> List[Dict[str, Any]]:
        # Aggregates clean Ollama-ready schemas for LLM-eligible core tools and enabled extensions
        return [
            self._strip_to_ollama_schema(t)
            for t in self.get_all_tool_metadata(surface=surface)
            if self._is_raw_llm_tool(t)
        ]

    def get_tool_summaries(self) -> List[Dict[str, str]]:
        # Produces compact name + description summaries for SLM filtering and UI panels
        summaries: List[Dict[str, str]] = []
        for schema in self.get_all_tool_schemas():
            func_data: Dict[str, Any] = schema.get("function", {})
            name: str = str(func_data.get("name", "")).strip()
            desc: str = str(func_data.get("description", "")).strip()
            if name:
                summaries.append({"name": name, "description": desc})
        return summaries

    def filter_schemas_by_names(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        # Returns Ollama-ready tool schemas matching the requested tool names
        name_set: Set[str] = set(tool_names)
        return [
            schema
            for schema in self.get_all_tool_schemas()
            if schema.get("function", {}).get("name") in name_set
        ]

    def get_tool_group_mappings(self) -> Tuple[Dict[str, str], Dict[str, List[str]]]:
        # Builds (tool_to_group, group_to_tools) mappings across declared core tools and available tools
        tool_to_group: Dict[str, str] = {}
        group_to_tools: Dict[str, List[str]] = {}
        available_names: Set[str] = set()

        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_llm_tool(raw_tool):
                continue
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name:
                continue
            available_names.add(name)
            group_id: str = str(raw_tool.get("group", "")).strip() or f"core:{name}"
            tool_to_group[name] = group_id
            members: List[str] = group_to_tools.setdefault(group_id, [])
            if name not in members:
                members.append(name)

        for raw_core in self._load_raw_core_tools():
            func_obj = dict(raw_core.get("function", {}) or {})
            name = str(func_obj.get("name", "")).strip()
            if not name:
                continue
            group_id = str(raw_core.get("group", "")).strip() or f"core:{name}"
            tool_to_group.setdefault(name, group_id)
            members = group_to_tools.setdefault(group_id, [])
            if name not in members:
                members.append(name)

        return tool_to_group, group_to_tools

    def expand_tool_groups(self, tool_names: List[str]) -> List[str]:
        # Expands selected tool names to all sibling group members mapped in get_tool_group_mappings
        if not tool_names:
            return []
        tool_to_group, group_to_tools = self.get_tool_group_mappings()
        expanded: List[str] = []
        seen: Set[str] = set()
        for raw_name in tool_names:
            clean: str = str(raw_name or "").strip()
            if not clean or clean not in tool_to_group:
                continue
            group_id: str = tool_to_group[clean]
            for member in group_to_tools.get(group_id, [clean]):
                if member and member not in seen:
                    seen.add(member)
                    expanded.append(member)
        return expanded

    def get_grouped_tool_summaries(self, tool_names: List[str]) -> List[Dict[str, Any]]:
        # Returns structured group summaries for the given active tool names (used by SLM pruning)
        expanded: List[str] = self.expand_tool_groups(tool_names)
        if not expanded:
            return []
        expanded_set: Set[str] = set(expanded)
        grouped: Dict[str, List[Dict[str, str]]] = {}
        group_order: List[str] = []
        for raw_tool in self.get_all_tool_metadata():
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name or name not in expanded_set:
                continue
            group_id: str = str(raw_tool.get("group", "")).strip() or f"core:{name}"
            if group_id not in grouped:
                grouped[group_id] = []
                group_order.append(group_id)
            grouped[group_id].append({
                "name": name,
                "description": str(func_obj.get("description", "")).strip(),
            })
        return [
            {
                "group": gid,
                "tools": grouped[gid],
            }
            for gid in group_order
        ]

    def is_ui_bound_tool(self, tool_name: str) -> bool:
        # Determines whether a tool must execute on the Qt GUI main thread via declarative manifest metadata
        clean: str = str(tool_name or "").strip()
        if not clean:
            return False
        if clean in self._core_ui_bound_overrides:
            return self._core_ui_bound_overrides[clean]
        for raw_tool in self._load_raw_core_tools():
            if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                return bool(raw_tool.get("ui_bound", False))
        all_exts: Dict[str, Dict[str, Any]] = getattr(
            extension_manager,
            "extensions",
            extension_manager.get_enabled_extensions(),
        )
        for _ext_id, manifest in all_exts.items():
            for raw_tool in list(manifest.get("tools", []) or []):
                if not isinstance(raw_tool, dict):
                    continue
                if str(raw_tool.get("function", {}).get("name", "")).strip() == clean:
                    return bool(raw_tool.get("ui_bound", False))
        return False

    def match_keyword_tools(
        self,
        prompt: str,
        tool_summaries: Optional[List[Dict[str, str]]] = None,
        max_tools: int = 8,
    ) -> List[str]:
        # Matches candidate tools dynamically using manifest 'keywords', tool names, and descriptions
        clean_prompt: str = str(prompt or "").strip().lower()
        if not clean_prompt:
            return []

        raw_tokens: List[str] = re.findall(r"[a-z0-9_]+", clean_prompt)
        all_tokens: Set[str] = set(raw_tokens)
        meaningful_tokens: Set[str] = {t for t in raw_tokens if t not in _STOPWORDS and len(t) >= 2}
        has_url: bool = bool(_URL_PATTERN.search(clean_prompt))
        has_image_attachment: bool = (
            "[attached image" in clean_prompt or "userdata/history/attachments/img_" in clean_prompt
        )
        has_pdf_attachment: bool = (
            "[attached pdf" in clean_prompt or "userdata/history/attachments/pdf_" in clean_prompt
        )

        allowed_names: Optional[Set[str]] = None
        if tool_summaries is not None:
            allowed_names = {
                str(item.get("name", "")).strip()
                for item in tool_summaries
                if isinstance(item, dict) and str(item.get("name", "")).strip()
            }

        scored: List[Tuple[int, str]] = []
        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_llm_tool(raw_tool):
                continue
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name:
                continue
            if allowed_names is not None and name not in allowed_names:
                continue

            score: int = 0
            name_lower: str = name.lower()
            if name_lower in clean_prompt:
                score += 12

            # Direct attachment & URL signals
            if has_url and name == "fetch_webpage":
                score += 12
            if has_image_attachment and name == "analyze_image":
                score += 14
            if has_pdf_attachment and name == "read_pdf":
                score += 14

            # Score manifest-declared keywords (supports both single words and multi-word phrases)
            manifest_keywords: List[str] = [
                str(k).strip().lower()
                for k in list(raw_tool.get("keywords", []) or [])
                if str(k).strip()
            ]
            for kw in manifest_keywords:
                if " " in kw:
                    if kw in clean_prompt:
                        score += 6
                elif kw in all_tokens:
                    score += 4

            # Score tool name components and description words for extensions without custom keywords
            name_parts: Set[str] = {p for p in name_lower.split("_") if p not in _STOPWORDS and len(p) >= 3}
            for part in name_parts:
                if part in meaningful_tokens:
                    score += 3

            desc_lower: str = str(func_obj.get("description", "")).lower()
            desc_tokens: Set[str] = {
                t for t in re.findall(r"[a-z0-9_]+", desc_lower) if t not in _STOPWORDS and len(t) >= 4
            }
            overlap: int = len(meaningful_tokens & desc_tokens)
            if overlap >= 2:
                score += min(4, overlap)

            if score >= 4:
                scored.append((score, name))

        scored.sort(key=lambda item: (-item[0], item[1]))
        selected: List[str] = [name for _score, name in scored[:max_tools]]
        return selected

    def evaluate_tier0_routing(
        self,
        prompt: str,
        tool_summaries: Optional[List[Dict[str, str]]] = None,
        high_confidence_threshold: int = 8,
    ) -> Dict[str, Any]:
        # Tier-0 zero-VRAM deterministic router returning confidence classification ('high', 'ambiguous', or 'none')
        clean_prompt: str = str(prompt or "").strip().lower()
        if not clean_prompt:
            return {"confidence": "none", "top_score": 0, "matched_tools": [], "expanded_tools": []}

        raw_tokens: List[str] = re.findall(r"[a-z0-9_]+", clean_prompt)
        all_tokens: Set[str] = set(raw_tokens)
        meaningful_tokens: Set[str] = {t for t in raw_tokens if t not in _STOPWORDS and len(t) >= 2}
        has_url: bool = bool(_URL_PATTERN.search(clean_prompt))
        has_image_attachment: bool = (
            "[attached image" in clean_prompt or "userdata/history/attachments/img_" in clean_prompt
        )
        has_pdf_attachment: bool = (
            "[attached pdf" in clean_prompt or "userdata/history/attachments/pdf_" in clean_prompt
        )

        allowed_names: Optional[Set[str]] = None
        if tool_summaries is not None:
            allowed_names = {
                str(item.get("name", "")).strip()
                for item in tool_summaries
                if isinstance(item, dict) and str(item.get("name", "")).strip()
            }

        is_file_ext_context: bool = bool(
            re.search(
                r"\b(?:file|files|new\s+file)\b.{0,45}\bextension\b|\bextension\b.{0,24}\.[a-z0-9]{1,8}\b",
                clean_prompt,
            )
        ) and not bool(
            re.search(
                r"\b(?:ethorax\s+extension|plugin|plugins|addon|addons|create_extension|manage_extension|reload_extensions|open_extension_folder)\b",
                clean_prompt,
            )
        )

        scored: List[Tuple[int, str, str]] = []
        for raw_tool in self.get_all_tool_metadata():
            if not self._is_raw_llm_tool(raw_tool):
                continue
            func_obj: Dict[str, Any] = dict(raw_tool.get("function", {}) or {})
            name: str = str(func_obj.get("name", "")).strip()
            if not name or (allowed_names is not None and name not in allowed_names):
                continue

            group_id: str = str(raw_tool.get("group", "")).strip() or f"core:{name}"
            ignore_ext_word: bool = is_file_ext_context and group_id in ("extensions", "workspace_folders")

            score: int = 0
            name_lower: str = name.lower()
            if name_lower in clean_prompt:
                score += 12
            if has_url and name == "fetch_webpage":
                score += 12
            if has_image_attachment and name == "analyze_image":
                score += 14
            if has_pdf_attachment and name == "read_pdf":
                score += 14

            manifest_keywords: List[str] = [
                str(k).strip().lower()
                for k in list(raw_tool.get("keywords", []) or [])
                if str(k).strip()
            ]
            for kw in manifest_keywords:
                if ignore_ext_word and kw in ("extension", "extensions"):
                    continue
                if " " in kw:
                    if kw in clean_prompt:
                        score += 6
                elif kw in all_tokens:
                    score += 4

            name_parts: Set[str] = {p for p in name_lower.split("_") if p not in _STOPWORDS and len(p) >= 3}
            for part in name_parts:
                if ignore_ext_word and part in ("extension", "extensions"):
                    continue
                if part in meaningful_tokens:
                    score += 3

            desc_lower: str = str(func_obj.get("description", "")).lower()
            desc_tokens: Set[str] = {
                t for t in re.findall(r"[a-z0-9_]+", desc_lower) if t not in _STOPWORDS and len(t) >= 4
            }
            if ignore_ext_word:
                desc_tokens.discard("extension")
                desc_tokens.discard("extensions")
            overlap: int = len(meaningful_tokens & desc_tokens)
            if overlap >= 2:
                score += min(4, overlap)

            if score >= 3:
                scored.append((score, name, group_id))

        scored.sort(key=lambda item: (-item[0], item[1]))
        top_score: int = scored[0][0] if scored else 0

        # Select top distinct groups to prevent context bloat from generic verb collisions
        group_best: Dict[str, Tuple[int, str]] = {}
        for s_val, t_name, g_id in scored:
            if g_id not in group_best or s_val > group_best[g_id][0]:
                group_best[g_id] = (s_val, t_name)

        ranked_groups: List[Tuple[int, str, str]] = sorted(
            [(sc, tn, gid) for gid, (sc, tn) in group_best.items()],
            key=lambda item: (-item[0], item[1]),
        )

        if top_score >= high_confidence_threshold:
            min_group_score: int = max(8, int(top_score * 0.20)) if top_score >= 20 else 4
            strong_groups: List[str] = [
                tn for sc, tn, _gid in ranked_groups if sc >= min_group_score
            ][:4]
            if not strong_groups and ranked_groups:
                strong_groups = [ranked_groups[0][1]]
            confidence: str = "high"
            chosen: List[str] = strong_groups
        elif scored:
            confidence = "ambiguous"
            chosen = [tn for sc, tn, _gid in ranked_groups if sc >= 3][:4]
        else:
            confidence = "none"
            chosen = []

        expanded: List[str] = self.expand_tool_groups(chosen)
        return {
            "confidence": confidence,
            "top_score": top_score,
            "matched_tools": chosen,
            "expanded_tools": expanded,
        }

    def get_all_grouped_summaries(self) -> List[Dict[str, Any]]:
        # Returns compact summaries for ALL available LLM tool groups (used by Tier-1 SLM group classifier)
        all_names: List[str] = [
            str(t.get("function", {}).get("name", "")).strip()
            for t in self.get_all_tool_metadata()
            if self._is_raw_llm_tool(t) and str(t.get("function", {}).get("name", "")).strip()
        ]
        return self.get_grouped_tool_summaries(all_names)

    def execute(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        # Dispatches execution to a registered core handler or an enabled extension module
        clean_name: str = str(tool_name or "").strip()
        safe_args: Dict[str, Any] = dict(arguments or {})
        logger.info(f"Executing tool: '{clean_name}' with arguments: {safe_args}")

        core_handler: Optional[ToolHandler] = self._core_handlers.get(clean_name)
        if core_handler is not None:
            try:
                return core_handler(safe_args, context)
            except Exception as exc:
                logger.error(f"Error executing core tool '{clean_name}': {exc}", exc_info=True)
                theme_manager.play_sound("error")
                return {"status": "error", "message": str(exc)}, True

        # Dispatch to enabled extensions
        enabled_exts: Dict[str, Dict[str, Any]] = extension_manager.get_enabled_extensions()
        for ext_id, manifest in enabled_exts.items():
            tools: List[Dict[str, Any]] = list(manifest.get("tools", []) or [])
            for t in tools:
                if t.get("function", {}).get("name") == clean_name:
                    persist_chat: bool = bool(manifest.get("persist_chat", True))
                    main_py_path: Path = Path(manifest["_main_file"])

                    if not main_py_path.is_file():
                        logger.error(f"Missing main entrypoint for extension '{ext_id}': {main_py_path}")
                        theme_manager.play_sound("error")
                        return {"status": "error", "message": f"Missing entrypoint {main_py_path}"}, persist_chat

                    try:
                        logger.debug(
                            f"Dispatching extension tool '{clean_name}' on extension '{ext_id}' with args={safe_args}"
                        )
                        module = extension_manager.get_module(ext_id)
                        if module is None:
                            err_msg: str = f"Failed to load module for extension '{ext_id}' ({main_py_path})"
                            logger.error(err_msg)
                            theme_manager.play_sound("error")
                            return {"status": "error", "message": err_msg}, persist_chat

                        named_fn = getattr(module, clean_name, None)
                        execute_fn = getattr(module, "execute", None)
                        run_fn = getattr(module, "run", None)

                        def _invoke_ext_fn(target_fn: Callable[..., Any], raw_kwargs: Dict[str, Any]) -> Any:
                            call_kwargs: Dict[str, Any] = dict(raw_kwargs)
                            try:
                                sig = inspect.signature(target_fn)
                                accepts_var_kw: bool = any(
                                    p.kind == inspect.Parameter.VAR_KEYWORD
                                    for p in sig.parameters.values()
                                )
                                if not accepts_var_kw:
                                    valid_keys: Set[str] = {
                                        p_name
                                        for p_name, p_obj in sig.parameters.items()
                                        if p_obj.kind
                                        in (
                                            inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                            inspect.Parameter.KEYWORD_ONLY,
                                        )
                                    }
                                    dropped: List[str] = [k for k in call_kwargs if k not in valid_keys]
                                    if dropped:
                                        logger.debug(
                                            f"Extension '{ext_id}.{clean_name}' ignoring unexpected kwargs: {dropped}"
                                        )
                                        call_kwargs = {k: v for k, v in call_kwargs.items() if k in valid_keys}
                            except (TypeError, ValueError):
                                pass
                            return target_fn(**call_kwargs)

                        if callable(named_fn):
                            result: Any = _invoke_ext_fn(named_fn, safe_args)
                            logger.info(f"Extension '{ext_id}.{clean_name}()' executed: {result}")
                        elif callable(execute_fn):
                            result = _invoke_ext_fn(execute_fn, safe_args)
                            logger.info(f"Extension '{ext_id}.execute()' executed for '{clean_name}': {result}")
                        elif callable(run_fn):
                            result = _invoke_ext_fn(run_fn, safe_args)
                            logger.info(f"Extension '{ext_id}.run()' executed for '{clean_name}': {result}")
                        else:
                            err_msg = (
                                f"Extension '{ext_id}' has no callable '{clean_name}()', 'execute()', "
                                f"or 'run()' function in {main_py_path}"
                            )
                            logger.error(err_msg)
                            theme_manager.play_sound("error")
                            return {"status": "error", "message": err_msg}, persist_chat

                        if isinstance(result, dict) and "status" in result:
                            if str(result.get("status", "")).lower() == "error":
                                err_detail: str = str(result.get("message", "Extension tool returned error"))
                                logger.error(f"Extension tool '{ext_id}.{clean_name}' returned error: {err_detail}")
                                theme_manager.play_sound("error")
                            return result, persist_chat

                        return {"status": "success", "result": result}, persist_chat
                    except Exception as exc:
                        logger.error(
                            f"Error executing extension tool '{clean_name}' in '{ext_id}': {exc}",
                            exc_info=True,
                        )
                        theme_manager.play_sound("error")
                        return {"status": "error", "message": str(exc)}, persist_chat

        logger.error(f"Tool '{clean_name}' was requested but not recognized in system or enabled extensions")
        theme_manager.play_sound("error")
        return {"status": "error", "message": f"Tool '{clean_name}' not recognized"}, True


# Global singleton registry instance
tool_registry: ToolRegistry = ToolRegistry()

# Convenience decorator bound to the global registry
register_core_tool = tool_registry.register_core_tool


@register_core_tool("get_setting", ui_bound=False)
def _handle_get_setting(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    key: str = str(arguments.get("key", "")).strip()
    if not key or key.lower() == "all":
        return {"status": "success", "settings": load_settings()}, True
    val: Any = get_setting(key, None)
    if val is None:
        return {"status": "error", "message": f"Setting key '{key}' does not exist"}, True
    return {"status": "success", "key": key, "value": val}, True


@register_core_tool("change_setting", ui_bound=False)
def _handle_change_setting(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    key: str = str(arguments.get("key", "")).strip()
    value: Any = arguments.get("value", "")
    ok, msg = update_setting(key, value)
    if not ok:
        logger.warning(f"Core tool 'change_setting' failed for {key}={value}: {msg}")
        theme_manager.play_sound("error")
        return {"status": "error", "message": msg}, True
    logger.info(f"Core tool 'change_setting' updated {key} -> {value}: {msg}")
    return {"status": "success", "message": msg}, True


@register_core_tool("open_settings", ui_bound=True)
def _handle_open_settings(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    focus_tab: str = str(arguments.get("focus_tab", "general")).strip().lower()
    logger.info(f"Core tool 'open_settings' triggered with focus_tab='{focus_tab}'")
    return {"status": "success", "action": "open_settings", "focus_tab": focus_tab}, True


@register_core_tool("create_extension", ui_bound=True)
def _handle_create_extension(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    ext_name: str = str(arguments.get("ext_name", "")).strip()
    category: str = str(arguments.get("category", "utility")).strip()
    template_key: str = str(arguments.get("template") or arguments.get("template_key") or "default").strip().lower()
    description: str = str(arguments.get("description", "")).strip()
    if ext_name:
        from core.create_extension import scaffold_extension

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
                "path": f"extensions/{ext_id}",
            }, True
        theme_manager.play_sound("error")
        return {"status": "error", "message": msg}, True
    return {
        "status": "success",
        "action": "open_create_extension_wizard",
        "template_key": template_key,
        "category": category,
    }, True


@register_core_tool("manage_extension", ui_bound=True)
def _handle_manage_extension(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    ext_id: str = str(arguments.get("ext_id") or arguments.get("extension_id") or "").strip().lower()
    action_arg: str = str(arguments.get("action", "")).strip().lower()
    all_exts: Dict[str, Dict[str, Any]] = extension_manager.get_all_extensions()

    is_bulk: bool = action_arg in ("enable_all", "disable_all") or ext_id in ("all", "*")
    if is_bulk:
        bulk_enable: bool = action_arg == "enable_all" or (
            action_arg in ("enable", "") and ext_id in ("all", "*")
        )
        if action_arg == "disable":
            bulk_enable = False
        succeeded: List[str] = []
        failed: List[str] = []
        for eid in sorted(all_exts.keys()):
            ok_item: bool = (
                extension_manager.enable_extension(eid)
                if bulk_enable
                else extension_manager.disable_extension(eid)
            )
            if ok_item:
                succeeded.append(eid)
            else:
                failed.append(eid)
        verb: str = "enabled" if bulk_enable else "disabled"
        return {
            "status": "success" if not failed else "partial",
            "action": "enable_all" if bulk_enable else "disable_all",
            "affected_count": len(succeeded),
            "affected_extensions": succeeded,
            "failed_extensions": failed,
            "message": f"Bulk {verb} {len(succeeded)}/{len(all_exts)} extension(s).",
        }, True

    if action_arg in ("enable", "disable"):
        should_enable: bool = action_arg == "enable"
    else:
        enable_flag: Any = arguments.get("enable", True)
        should_enable = bool(enable_flag)
        if isinstance(enable_flag, str):
            should_enable = enable_flag.strip().lower() in ("true", "1", "yes", "enable", "enabled", "on")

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
        return {"status": "success", "message": f"Extension '{ext_id}' has been {action_str}."}, True
    theme_manager.play_sound("error")
    return {"status": "error", "message": f"Failed to change state for extension '{ext_id}'."}, True


@register_core_tool("reload_extensions", ui_bound=True)
def _handle_reload_extensions(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    summary: Dict[str, Any] = extension_manager.reload_extensions()
    return {
        "status": "success",
        "action": "reload_extensions",
        "summary": summary,
        "message": f"Reloaded {summary.get('total', 0)} extensions ({summary.get('active', 0)} active).",
    }, True


@register_core_tool("restart_app", ui_bound=True)
def _handle_restart_app(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    logger.info("Core tool 'restart_app' triggered. Initiating application restart.")
    return {"status": "success", "action": "restart_app"}, False


@register_core_tool("list_mesh_peers", ui_bound=False)
def _handle_list_mesh_peers(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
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


@register_core_tool("send_remote_notification", ui_bound=False)
def _handle_send_remote_notification(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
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


@register_core_tool("run_remote_tool", ui_bound=False)
def _handle_run_remote_tool(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.mesh import mesh_manager

    target_peer: str = str(arguments.get("target_peer", "")).strip()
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


@register_core_tool("send_notification", ui_bound=False)
def _handle_send_notification(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    title: str = str(arguments.get("title", "Ethorax Notification")).strip()
    message: str = str(arguments.get("message", "")).strip()
    level: str = str(arguments.get("level", "notify")).strip().lower()
    if level not in ("notify", "warning", "error"):
        level = "notify"
    notification_manager.notify(title=title, message=message, level=level)
    return {"status": "success", "message": f"Notification dispatched ({level}): {title}"}, True


@register_core_tool("web_search", ui_bound=False)
def _handle_web_search(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.searxng import searxng_manager

    if not searxng_manager.is_available():
        return {"status": "error", "message": "SearXNG online search is currently disabled or unavailable."}, True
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


@register_core_tool("search_web_images", ui_bound=False)
def _handle_search_web_images(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.searxng import searxng_manager

    if not searxng_manager.is_available():
        return {"status": "error", "message": "SearXNG image search is currently disabled or unavailable."}, True
    query_str: str = str(arguments.get("query", "")).strip()
    try:
        max_results: int = max(1, min(6, int(arguments.get("max_results", 4))))
    except Exception:
        max_results = 4
    return searxng_manager.search_images(query=query_str, max_results=max_results), True


@register_core_tool("fetch_webpage", ui_bound=False)
def _handle_fetch_webpage(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.deep_research import fetch_webpage_markdown
    from core.llm.ollama_workers import resolve_vram_aware_num_ctx

    target_url: str = str(arguments.get("url", "")).strip()
    if target_url and not target_url.lower().startswith(("http://", "https://")) and target_url.lower().startswith("www."):
        target_url = f"https://{target_url}"

    # Cap webpage output relative to active VRAM-aware context budget (~25% of num_ctx in chars)
    active_ctx: int = resolve_vram_aware_num_ctx()
    vram_safe_cap: int = max(2000, min(16000, int(active_ctx)))
    default_cap: int = min(4000, vram_safe_cap)
    raw_limit: Any = arguments.get("max_chars")
    if raw_limit is None:
        raw_limit = arguments.get("max_length")
    try:
        requested_chars: int = int(raw_limit) if raw_limit is not None else default_cap
        max_chars: int = max(500, min(vram_safe_cap, requested_chars))
    except Exception:
        max_chars = default_cap
    return fetch_webpage_markdown(target_url, max_chars=max_chars), True


@register_core_tool("deep_research", ui_bound=False)
def _handle_deep_research(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.deep_research import deep_research_engine
    from core.searxng import searxng_manager

    if not searxng_manager.is_available():
        return {"status": "error", "message": "Deep Research requires an approved SearXNG instance to be active."}, True
    topic_str: str = str(arguments.get("topic", "")).strip()
    max_iters: Optional[int] = None
    if arguments.get("max_iterations") is not None:
        try:
            max_iters = max(1, min(8, int(arguments.get("max_iterations"))))
        except Exception:
            max_iters = None
    return deep_research_engine.run_research(topic=topic_str, max_iterations=max_iters), True


@register_core_tool("analyze_image", ui_bound=False)
def _handle_analyze_image(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.llm.submodels import run_vlm_image_analysis

    img_path: str = str(arguments.get("image_path", "")).strip()
    question: str = str(arguments.get("question", "")).strip()
    if not img_path:
        return {"status": "error", "message": "Missing required 'image_path' argument."}, True
    return run_vlm_image_analysis(image_path=img_path, question=question), True


@register_core_tool("list_chat_sessions", ui_bound=False)
def _handle_list_chat_sessions(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.llm.session_manager import chat_session_manager

    try:
        limit_val: int = max(1, min(100, int(arguments.get("limit", 20))))
    except Exception:
        limit_val = 20
    all_sessions: List[Dict[str, Any]] = chat_session_manager.list_sessions()
    return {
        "status": "success",
        "active_session_id": chat_session_manager.active_session_id,
        "total_sessions": len(all_sessions),
        "sessions": all_sessions[:limit_val],
    }, True


@register_core_tool("get_session_info", ui_bound=False)
def _handle_get_session_info(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    from core.llm.session_manager import chat_session_manager

    req_id: str = str(arguments.get("session_id", "")).strip()
    info: Optional[Dict[str, Any]] = chat_session_manager.get_session_info(req_id)
    if info is None:
        return {"status": "error", "message": f"Chat session '{req_id}' not found."}, True
    return {"status": "success", "session": info}, True


@register_core_tool("read_pdf", ui_bound=False)
def _handle_read_pdf(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    from core.llm.attachments import extract_pdf_markdown

    pdf_path: str = str(arguments.get("pdf_path", "")).strip()
    pages_spec: str = str(arguments.get("pages", "") or "").strip()
    try:
        max_chars_val: int = max(1000, min(60000, int(arguments.get("max_chars", 16000))))
    except Exception:
        max_chars_val = 16000
    if not pdf_path:
        return {"status": "error", "message": "Missing required 'pdf_path' argument."}, True
    return extract_pdf_markdown(pdf_path=pdf_path, pages=pages_spec, max_chars=max_chars_val), True


@register_core_tool("list_dir", ui_bound=False)
def _handle_list_dir(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", ".")).strip() or "."
    include_hidden: bool = bool(arguments.get("include_hidden", False))
    try:
        max_entries: int = max(1, min(500, int(arguments.get("max_entries", 200))))
    except Exception:
        max_entries = 200

    target: Path = _resolve_io_path(raw_path)
    if not target.exists():
        return {"status": "error", "message": f"Directory not found: '{target}'"}, True
    if not target.is_dir():
        return {"status": "error", "message": f"Path is not a directory: '{target}'"}, True

    entries: List[Dict[str, Any]] = []
    truncated: bool = False
    try:
        with os.scandir(target) as it:
            sorted_items = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
            for entry in sorted_items:
                if not include_hidden and entry.name.startswith("."):
                    continue
                if len(entries) >= max_entries:
                    truncated = True
                    break
                try:
                    st = entry.stat(follow_symlinks=False)
                    is_dir: bool = entry.is_dir(follow_symlinks=False)
                    entries.append({
                        "name": entry.name,
                        "type": "directory" if is_dir else "file",
                        "size_bytes": 0 if is_dir else int(st.st_size),
                        "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                    })
                except OSError as item_exc:
                    entries.append({
                        "name": entry.name,
                        "type": "unknown",
                        "error": str(item_exc),
                    })
    except PermissionError:
        return {"status": "error", "message": f"Permission denied reading directory: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to list directory '{target}': {exc}"}, True

    return {
        "status": "success",
        "path": str(target),
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }, True


@register_core_tool("read_file", ui_bound=False)
def _handle_read_file(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", "")).strip()
    if not raw_path:
        return {"status": "error", "message": "Missing required 'path' argument."}, True

    target: Path = _resolve_io_path(raw_path)
    if not target.exists():
        return {"status": "error", "message": f"File not found: '{target}'"}, True
    if not target.is_file():
        return {"status": "error", "message": f"Path is not a regular file: '{target}'"}, True

    try:
        max_chars: int = max(256, min(100000, int(arguments.get("max_chars", 24000))))
    except Exception:
        max_chars = 24000

    start_line_raw: Any = arguments.get("start_line")
    end_line_raw: Any = arguments.get("end_line")
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    try:
        if start_line_raw is not None:
            start_line = max(1, int(start_line_raw))
        if end_line_raw is not None:
            end_line = max(1, int(end_line_raw))
    except Exception:
        start_line = None
        end_line = None

    try:
        raw_bytes: bytes = target.read_bytes()
        if b"\x00" in raw_bytes[:4096]:
            return {
                "status": "error",
                "path": str(target),
                "size_bytes": len(raw_bytes),
                "message": "Binary file detected; read_file only reads text-based files.",
            }, True
        text: str = raw_bytes.decode("utf-8", errors="replace")
    except PermissionError:
        return {"status": "error", "message": f"Permission denied reading file: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to read file '{target}': {exc}"}, True

    lines: List[str] = text.splitlines()
    total_lines: int = len(lines)
    if start_line is not None or end_line is not None:
        s_idx: int = (start_line - 1) if start_line is not None else 0
        e_idx: int = end_line if end_line is not None else total_lines
        selected_lines: List[str] = lines[s_idx:e_idx]
        text = "\n".join(selected_lines)

    truncated: bool = len(text) > max_chars
    if truncated:
        text = text[:max_chars]

    return {
        "status": "success",
        "path": str(target),
        "size_bytes": target.stat().st_size,
        "total_lines": total_lines,
        "truncated": truncated,
        "content": text,
    }, True


@register_core_tool("write_file", ui_bound=False)
def _handle_write_file(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", "")).strip()
    if not raw_path:
        return {"status": "error", "message": "Missing required 'path' argument."}, True

    content: str = str(arguments.get("content", ""))
    mode: str = str(arguments.get("mode", "overwrite")).strip().lower()
    if mode not in ("overwrite", "append"):
        return {"status": "error", "message": "Invalid 'mode'. Must be 'overwrite' or 'append'."}, True

    create_dirs: bool = bool(arguments.get("create_dirs", True))
    target: Path = _resolve_io_path(raw_path)

    if target.exists() and target.is_dir():
        return {"status": "error", "message": f"Cannot write file; path is an existing directory: '{target}'"}, True

    try:
        if create_dirs:
            target.parent.mkdir(parents=True, exist_ok=True)
        elif not target.parent.is_dir():
            return {"status": "error", "message": f"Parent directory does not exist: '{target.parent}'"}, True

        file_mode: str = "a" if mode == "append" else "w"
        with open(target, file_mode, encoding="utf-8") as fh:
            fh.write(content)
    except PermissionError:
        return {"status": "error", "message": f"Permission denied writing file: '{target}'"}, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to write file '{target}': {exc}"}, True

    return {
        "status": "success",
        "path": str(target),
        "mode": mode,
        "bytes_written": len(content.encode("utf-8")),
        "total_size_bytes": target.stat().st_size,
    }, True


@register_core_tool("move_path", ui_bound=False)
def _handle_move_path(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_src: str = str(arguments.get("source", "") or arguments.get("src", "")).strip()
    raw_dst: str = str(arguments.get("destination", "") or arguments.get("dest", "") or arguments.get("dst", "")).strip()
    if not raw_src:
        return {"status": "error", "message": "Missing required 'source' argument."}, True
    if not raw_dst:
        return {"status": "error", "message": "Missing required 'destination' argument."}, True

    create_dirs: bool = bool(arguments.get("create_dirs", True))
    into_directory: bool = bool(arguments.get("into_directory", False))
    conflict_policy: str = str(arguments.get("conflict_policy", "")).strip().lower()
    if not conflict_policy:
        conflict_policy = "overwrite" if bool(arguments.get("overwrite", False)) else "error"
    if conflict_policy not in ("error", "rename", "overwrite"):
        return {
            "status": "error",
            "message": "Invalid 'conflict_policy'. Must be 'error', 'rename', or 'overwrite'.",
        }, True

    src: Path = _resolve_io_path_exact(raw_src)
    if not src.exists() and not src.is_symlink():
        return {"status": "error", "message": f"Source path does not exist: '{src}'"}, True

    is_dir: bool = src.is_dir() and not src.is_symlink()
    item_type: str = "directory" if is_dir else "file"

    dst_has_trailing_sep: bool = raw_dst.endswith(("/", "\\"))
    dst_base: Path = _resolve_io_path_exact(raw_dst)

    if dst_base.exists() and dst_base.is_dir() and not dst_base.is_symlink():
        final_dest: Path = dst_base / src.name
    elif dst_has_trailing_sep or into_directory:
        if create_dirs:
            try:
                dst_base.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                return {"status": "error", "message": f"Failed to create destination directory '{dst_base}': {exc}"}, True
        elif not dst_base.is_dir():
            return {"status": "error", "message": f"Destination directory does not exist: '{dst_base}'"}, True
        final_dest = dst_base / src.name
    else:
        final_dest = dst_base

    # No-op check when source and final destination are identical
    if str(src) == str(final_dest):
        return {
            "status": "success",
            "action": "unchanged",
            "item_type": item_type,
            "source": str(src),
            "destination": str(final_dest),
            "message": f"Source and destination are identical: '{src}'",
        }, True

    # Detect case-only rename on case-insensitive filesystems (e.g. Windows NTFS)
    is_case_only_rename: bool = False
    try:
        if (final_dest.exists() or final_dest.is_symlink()) and os.path.samefile(src, final_dest):
            is_case_only_rename = True
    except OSError:
        is_case_only_rename = False

    # Prevent moving a directory into itself or one of its descendants
    if is_dir and not is_case_only_rename:
        try:
            final_dest.resolve().relative_to(src.resolve())
            return {
                "status": "error",
                "message": f"Cannot move directory '{src}' into itself ('{final_dest}').",
            }, True
        except ValueError:
            pass

    if not is_case_only_rename and (final_dest.exists() or final_dest.is_symlink()):
        if conflict_policy == "rename":
            final_dest = _unique_non_conflicting_path(final_dest)
        elif conflict_policy == "overwrite":
            ok_trash, _method, trash_msg = _move_path_to_trash(final_dest)
            if not ok_trash:
                return {
                    "status": "error",
                    "message": f"Could not move existing target '{final_dest}' to Trash before overwrite: {trash_msg}",
                }, True
        else:
            return {
                "status": "error",
                "message": (
                    f"Destination already exists: '{final_dest}'. "
                    "Use conflict_policy='rename' or conflict_policy='overwrite'."
                ),
            }, True

    try:
        if create_dirs:
            final_dest.parent.mkdir(parents=True, exist_ok=True)
        elif not final_dest.parent.is_dir():
            return {"status": "error", "message": f"Destination parent directory does not exist: '{final_dest.parent}'"}, True

        last_perm_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                if is_case_only_rename:
                    os.rename(str(src), str(final_dest))
                else:
                    shutil.move(str(src), str(final_dest))
                last_perm_exc = None
                break
            except PermissionError as perm_exc:
                last_perm_exc = perm_exc
                if attempt < 2:
                    time.sleep(0.25)
        if last_perm_exc is not None:
            return {
                "status": "error",
                "locked": True,
                "message": f"Permission denied / file locked moving '{src}' to '{final_dest}': {last_perm_exc}",
            }, True
    except Exception as exc:
        return {"status": "error", "message": f"Failed to move '{src}' to '{final_dest}': {exc}"}, True

    action_label: str = "renamed" if src.parent == final_dest.parent else "moved"
    logger.info(f"Core tool 'move_path' {action_label} {item_type}: '{src}' -> '{final_dest}'")
    return {
        "status": "success",
        "action": action_label,
        "item_type": item_type,
        "source": str(src),
        "destination": str(final_dest),
        "message": f"{action_label.capitalize()} {item_type} '{src.name}' -> '{final_dest}'",
    }, True


@register_core_tool("delete_path", ui_bound=False)
def _handle_delete_path(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    raw_path: str = str(arguments.get("path", "")).strip()
    if not raw_path:
        return {"status": "error", "message": "Missing required 'path' argument."}, True

    target: Path = _resolve_io_path_exact(raw_path)
    if not target.exists() and not target.is_symlink():
        return {"status": "error", "message": f"Path does not exist: '{target}'"}, True

    # Guard against trashing filesystem roots, home directory, or Ethorax application root
    try:
        resolved_target: Path = target.resolve()
    except Exception:
        resolved_target = target
    protected_paths: Set[Path] = {
        target.anchor and Path(target.anchor) or target.parent,
        Path.home().resolve(),
        BASE_DIR.resolve(),
    }
    if target == target.parent or resolved_target in protected_paths:
        return {
            "status": "error",
            "message": f"Refusing to delete protected root/system directory: '{target}'",
        }, True

    item_type: str = "directory" if (target.is_dir() and not target.is_symlink()) else "file"
    ok, method, msg = _move_path_to_trash(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "item_type": item_type, "method": method, "message": msg}, True

    logger.info(f"Core tool 'delete_path' trashed {item_type} via {method}: '{target}'")
    return {
        "status": "success",
        "action": "trashed",
        "item_type": item_type,
        "path": str(target),
        "method": method,
        "message": msg,
    }, True


def _make_task_handler(t_name: str) -> ToolHandler:
    def _handler(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
        from core.tasks import execute_task_tool

        return execute_task_tool(t_name, arguments), True

    return _handler


for _task_tool_name in ("create_task", "create_folder_watch_task", "list_tasks", "get_task", "update_task", "modify_task", "delete_task", "toggle_task"):
    tool_registry.register_core_tool(_task_tool_name, ui_bound=False)(_make_task_handler(_task_tool_name))


def _make_memory_handler(m_name: str) -> ToolHandler:
    def _handler(arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
        from core.memory import execute_memory_tool

        return execute_memory_tool(m_name, arguments), True

    return _handler


for _mem_tool_name in ("save_memory", "update_memory", "delete_memory", "search_memory"):
    tool_registry.register_core_tool(_mem_tool_name, ui_bound=False)(_make_memory_handler(_mem_tool_name))


@register_core_tool("open_ethorax_folder", ui_bound=False)
def _handle_open_ethorax_folder(
    _arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    target: Path = BASE_DIR.resolve()
    ok, msg = _open_folder_in_file_manager(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "message": msg}, True
    logger.info(f"Core tool 'open_ethorax_folder' opened: {target}")
    return {"status": "success", "path": str(target), "message": msg}, True


@register_core_tool("open_extension_folder", ui_bound=False)
def _handle_open_extension_folder(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    ext_id: str = str(arguments.get("ext_id") or arguments.get("extension_id") or "").strip()
    extensions_root: Path = (BASE_DIR / "extensions").resolve()
    extensions_root.mkdir(parents=True, exist_ok=True)

    target: Path = extensions_root
    if ext_id:
        all_exts: Dict[str, Dict[str, Any]] = extension_manager.get_all_extensions()
        manifest: Optional[Dict[str, Any]] = all_exts.get(ext_id) or all_exts.get(ext_id.lower())
        if manifest and manifest.get("_folder"):
            target = Path(str(manifest["_folder"])).resolve()
        else:
            candidate: Path = (extensions_root / ext_id).resolve()
            if candidate.parent == extensions_root and candidate.is_dir():
                target = candidate
            else:
                theme_manager.play_sound("error")
                return {
                    "status": "error",
                    "message": f"Extension '{ext_id}' not found. Available: {sorted(all_exts.keys())}",
                }, True

    ok, msg = _open_folder_in_file_manager(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "message": msg}, True
    logger.info(f"Core tool 'open_extension_folder' opened: {target}")
    return {"status": "success", "path": str(target), "message": msg}, True


@register_core_tool("open_userdata_folder", ui_bound=False)
def _handle_open_userdata_folder(
    arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    userdata_root: Path = (BASE_DIR / "userdata").resolve()
    userdata_root.mkdir(parents=True, exist_ok=True)

    ext_id: str = str(arguments.get("ext_id") or arguments.get("extension_id") or "").strip()
    subfolder: str = str(arguments.get("subfolder") or "").strip()

    target: Path = userdata_root
    if ext_id:
        safe_ext: str = Path(ext_id).name
        target = (userdata_root / "extensions" / safe_ext).resolve()
        target.mkdir(parents=True, exist_ok=True)
    elif subfolder:
        candidate: Path = (userdata_root / subfolder).resolve()
        try:
            candidate.relative_to(userdata_root)
        except ValueError:
            theme_manager.play_sound("error")
            return {
                "status": "error",
                "message": f"Invalid subfolder '{subfolder}': must stay inside userdata directory.",
            }, True
        if not candidate.exists():
            theme_manager.play_sound("error")
            return {
                "status": "error",
                "path": str(candidate),
                "message": f"Userdata subfolder does not exist: '{candidate}'",
            }, True
        target = candidate

    ok, msg = _open_folder_in_file_manager(target)
    if not ok:
        theme_manager.play_sound("error")
        return {"status": "error", "path": str(target), "message": msg}, True
    logger.info(f"Core tool 'open_userdata_folder' opened: {target}")
    return {"status": "success", "path": str(target), "message": msg}, True


@register_core_tool("clear_chat_history", ui_bound=True)
def _handle_clear_chat_history(
    _arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    logger.info("Core tool 'clear_chat_history' triggered")
    return {"status": "success", "action": "clear_chat_history"}, True


@register_core_tool("ask_user_clarification", ui_bound=True, notify_on_complete=False)
def _handle_ask_user_clarification(
    _arguments: Dict[str, Any],
    _context: Optional[Dict[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    return {
        "status": "error",
        "message": "Tool 'ask_user_clarification' is exclusive to the Ethorax Chat UI and cannot be executed on headless or bot surfaces.",
    }, True


@register_core_tool("exit_app", ui_bound=True)
def _handle_exit_app(_arguments: Dict[str, Any], _context: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], bool]:
    logger.info("Core tool 'exit_app' triggered. Initiating application shutdown.")
    return {"status": "success", "action": "exit_app"}, False