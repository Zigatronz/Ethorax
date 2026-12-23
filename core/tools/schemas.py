from __future__ import annotations
from typing import Any, Dict, List, Tuple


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
                "status": {
                    "type": "string",
                    "enum": ["disabled", "enabled", "all_time"],
                    "description": (
                        "Optional memory status: 'enabled' (default normal two-tier recall), "
                        "'all_time' (always injected into every prompt), or 'disabled' (never recalled/injected)."
                    ),
                },
            },
            "required": ["summary", "content"],
        },
    },
}


def is_hidden_always_active_tool(tool_name: str) -> bool:
    return str(tool_name or "").strip() in ALWAYS_ACTIVE_HIDDEN_TOOLS


def is_hidden_tool_enabled(tool_name: str, settings: Dict[str, Any] | None = None) -> bool:
    # Checks Settings to see whether an always-active hidden tool is turned ON by the user
    clean_name: str = str(tool_name or "").strip()
    if clean_name not in ALWAYS_ACTIVE_HIDDEN_TOOLS:
        return True
    active_settings: Dict[str, Any]
    if isinstance(settings, dict):
        active_settings = settings
    else:
        from core.ui.settings.config_store import load_settings

        active_settings = load_settings()
    if clean_name == "save_memory":
        return bool(active_settings.get("hidden_tool_save_memory", True))
    if clean_name == "ask_user_clarification":
        return bool(active_settings.get("hidden_tool_ask_user_clarification", True))
    return True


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
