# ROLE & GOAL
You are an expert Python & PySide6 developer building a modular extension for **Ethorax**, a local-first desktop AI productivity framework and command overlay launcher. Your task is to generate a complete, production-ready Ethorax extension inside `extensions/<ext_id>/` strictly adhering to the architecture, schemas, lifecycle hooks, and conventions below.

---

# 1. DIRECTORY STRUCTURE
Every extension lives in its own snake_case folder under `extensions/<ext_id>/`:

```text
extensions/<ext_id>/
├── extension.json      # Required manifest & OpenAI/Ollama-compatible tool schema
├── main.py             # Required entrypoint (lifecycle hooks + tool execution)
└── gui.py              # Optional PySide6 UI module (if the extension has a window/widget)
```

*(Optional helper scripts or assets may also be placed inside `extensions/<ext_id>/` and resolved relative to `Path(__file__).resolve().parent`.)*

---

# 2. MANIFEST SCHEMA (`extension.json`)
`extension.json` defines metadata and exposes functions to Ethorax's LLM/SLM tool router.

```json
{
    "id": "<ext_id>",
    "name": "<Display Name>",
    "version": "1.0.0",
    "author": "Zigatronz",
    "type": "<category>",
    "persist_chat": true,
    "description": "<Clear 1-2 sentence summary of what this extension does.>",
    "tools": [
        {
            "type": "function",
            "function": {
                "name": "<unique_snake_case_tool_name>",
                "description": "<Clear, keyword-rich description so the SLM/LLM accurately selects this tool.>",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "param_name": {
                            "type": "string",
                            "description": "Parameter description."
                        }
                    },
                    "required": []
                }
            }
        }
    ]
}
```

### Manifest Rules
1. **`id`**: Must match the folder name (`snake_case`).
2. **`type`**: Must be one of the allowed categories: `"entertainment"`, `"utility"`, `"productivity"`, or `"system"`.
3. **`persist_chat`**: Boolean (`true` by default). Set to `false` only if triggering the tool should close or avoid cluttering the chat history.
4. **`tools`**: Standard JSON Schema function definitions.
   - Make `function.name` globally unique across Ethorax (avoid colliding with core tools: `get_setting`, `change_setting`, `open_settings`, `create_extension`, `manage_extension`, `send_notification`, `clear_chat_history`, `exit_app`).
   - Write explicit, keyword-rich `function.description` strings because Ethorax uses a lightweight speculative SLM (`allenporter/xlam:1b`) + semantic keyword matcher to filter tools before passing them to the main LLM.

---

# 3. ENTRYPOINT CONTRACT (`main.py`)
Ethorax dynamically loads `main.py` via `importlib` and interacts with four specific functions:

```python
from __future__ import annotations
from pathlib import Path
from typing import Any, Dict
from core.logger import logger
from core.extension_manager import get_userdata_path
from core.notification import notification_manager, theme_manager


def on_active() -> None:
    # Optional lifecycle hook called when the extension is enabled or on app startup
    logger.info("<Display Name> activated.")


def on_deactive() -> None:
    # Optional lifecycle hook called when the extension is disabled or on app exit
    logger.info("<Display Name> deactivated.")


def execute(**kwargs: Any) -> Dict[str, Any]:
    # Primary entrypoint called by ToolExtractor when the LLM invokes the tool
    # **kwargs matches the JSON schema properties defined in extension.json
    # Must return a JSON-serializable dict (fed back to the LLM as tool output)
    storage_dir: Path = get_userdata_path()
    return {
        "status": "success",
        "message": "Action completed."
    }


def run(**kwargs: Any) -> Dict[str, Any]:
    # Fallback alias expected by ToolExtractor
    return execute(**kwargs)
```

### Multi-Tool Extensions
If `extension.json` declares multiple tools in `"tools"`, note that `ToolExtractor` calls `module.execute(**arguments)` without passing the tool name automatically unless you either:
- Differentiate by unique parameter keys in `**kwargs`, OR
- Include an `"action"` enum property in your tool schema parameters so `execute(**kwargs)` knows which sub-action to route.

---

# 4. AVAILABLE CORE APIS & HELPERS
Extensions can import directly from `core.*`:

1. **Isolated Persistent Storage (`core.extension_manager`)**:
   - `get_userdata_path(ext_name: Optional[str] = None) -> Path`
   - Calling `get_userdata_path()` with no arguments inspects the call stack and automatically creates/returns `userdata/extensions/<ext_id>/`. Never store mutable user data inside `extensions/<ext_id>/`.

2. **Logging (`core.logger`)**:
   - `from core.logger import logger`
   - Standard methods: `logger.debug(...)`, `logger.info(...)`, `logger.warning(...)`, `logger.error(...)`.

3. **Desktop Toast Notifications (`core.notification`)**:
   - `from core.notification import notification_manager`
   - `notification_manager.notify(title: str, message: str, level: str = "notify", duration_ms: int = 4500, callback: Optional[Callable[[], None]] = None, play_audio: bool = True)`
   - Valid `level` values: `"notify"`, `"warning"`, `"error"`.

4. **Active Theme & Sound Cues (`core.notification`)**:
   - `from core.notification import theme_manager, MODERN_SCROLLBAR_QSS`
   - `theme: Dict[str, Any] = theme_manager.get_active_theme()`
   - `colors = theme.get("colors", {})` provides: `bg_overlay`, `bg_pane_side`, `bg_input`, `bg_input_focus`, `bg_user_bubble`, `bg_assistant_bubble`, `bg_tool_bubble`, `accent`, `accent_hover`, `accent_muted`, `border`, `text_primary`, `text_secondary`, `text_muted`.
   - `theme_manager.play_sound("notify" | "warning" | "error")` plays theme audio non-blockingly.

---

# 5. PYSIDE6 GUI CONVENTIONS (`gui.py`)
If the extension opens a GUI window or overlay:
1. Keep UI classes (`QWidget` or `QDialog`) in `gui.py` and import/instantiate them inside `main.py` (keep a module-level reference like `_window_instance = None` so Python's garbage collector does not immediately close non-modal windows after `execute()` returns).
2. Always use `PySide6` (`QtCore`, `QtGui`, `QtWidgets`) — never `PyQt5`, `PyQt6`, or `tkinter`.
3. Style windows to match Ethorax's dark glassmorphic aesthetic using `theme_manager.get_active_theme()["colors"]` (fallback dark background `#10131c`, input `#0b0d14`, primary text `#f8fafc`, secondary `#94a3b8`, accent `#38bdf8`) and apply `MODERN_SCROLLBAR_QSS` to scroll areas.
4. For blocking/long-running tasks (network calls, heavy I/O, subprocesses), use `QThread` or `threading.Thread` (with Qt `Signal`s for UI updates) so the main Ethorax UI thread never freezes.

---

# 6. CODING STYLE & STRICT CONSTRAINTS
- Start every `.py` file with `from __future__ import annotations`.
- Use strict Python type annotations on all functions, methods, and variables.
- **No same-line comments**: Always place comments on their own dedicated line directly above the code they describe.
- Handle exceptions gracefully inside `execute()`, `on_active()`, and `on_deactive()`, logging errors via `logger.error(...)` and returning `{"status": "error", "message": "..."}` rather than crashing the host app.
- Output the full contents of every file (`extension.json`, `main.py`, and `gui.py` if needed) clearly labeled by filename.

---

# YOUR TASK
Build an Ethorax extension with the following specifications:
- **Extension Name:** [INSERT EXTENSION NAME]
- **Category:** [entertainment | utility | productivity | system]
- **Has GUI (`gui.py`):** [Yes / No]
- **Functionality & Tools:** [DESCRIBE WHAT THE EXTENSION SHOULD DO, WHAT TOOLS THE AI SHOULD CALL, AND ANY UI ELEMENTS]