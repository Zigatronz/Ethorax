# Ethorax Extension Generator Prompt

You are building a modular extension for **Ethorax**, a local-first Python 3.11 + PySide6 desktop AI assistant. Generate a complete, ready-to-run extension inside `extensions/<ext_id>/` following the exact contract below.

---

## 1. Folder Structure

Place all files inside `extensions/<ext_id>/` using a `snake_case` folder name:

```text
extensions/<ext_id>/
├── extension.json      # Required manifest and Ollama/OpenAI tool definitions
├── main.py             # Required entrypoint: on_active(), on_deactive(), execute(), run(), plus tool handlers
├── gui.py              # Optional PySide6 UI classes (only if the extension opens a window/dialog)
├── requirements.txt    # Optional pip dependencies specific to this extension
├── icon.svg            # Optional icon (.svg, .png, .jpg, .jpeg, .ico)
└── banner.svg          # Optional banner (.svg, .png, .jpg, .jpeg, .ico)
```

Rules:
- Resolve read-only static files inside the extension relative to `Path(__file__).resolve().parent`.
- Never store mutable config, databases, logs, or caches inside `extensions/<ext_id>/`; always use `get_userdata_path()` (`userdata/extensions/<ext_id>/`).
- Never store absolute filesystem paths in persistent JSON; store project-relative POSIX paths (for example `userdata/extensions/<ext_id>/state.json`).

---

## 2. Manifest (`extensions/<ext_id>/extension.json`)

Use 4-space JSON indentation:

```json
{
    "id": "<ext_id>",
    "name": "<Display Name>",
    "version": "1.0.0",
    "author": "<Author Name>",
    "type": "<category>",
    "description": "<Clear 1-2 sentence summary of what this extension does.>",
    "tools": [
        {
            "type": "function",
            "targets": [
                "llm"
            ],
            "ui_bound": false,
            "notify_on_complete": true,
            "keywords": [
                "<keyword_1>",
                "<keyword_2>"
            ],
            "function": {
                "name": "<unique_snake_case_tool_name>",
                "description": "<Specific, keyword-rich description so Tier-0 keyword matching and the SLM router select this tool accurately.>",
                "requires_ui_thread": false,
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

Manifest field rules:
1. **`id`**: Must match `extensions/<ext_id>/` (`snake_case`).
2. **`type`**: One of `"entertainment"`, `"utility"`, `"productivity"`, or `"system"`.
3. **`targets`**:
   - `"llm"`: Exposes the tool to local/remote LLM chat and Tool Pruner.
   - `"prompt_overlay"`: Exposes zero-argument quick actions in the `Alt+Space` Prompt Overlay launcher. Use optional `"prompt_overlay_label": "Friendly Action Label"` when needed.
   - Keep `"prompt_overlay"` off tools that require parameters or return read-only queries (`get_*`, `list_*`).
4. **`ui_bound` & `requires_ui_thread`**: Set both to `true` ONLY when a tool creates or updates PySide6 widgets/dialogs. Keep both `false` for pure backend/network/file tools so worker threads, automation tasks, and Mesh RPC can execute them directly.
5. **`notify_on_complete`**: Set to `false` for tools that open a GUI window, and `true` for background actions.
6. **`keywords`**: Concise trigger keywords for Ethorax's zero-VRAM Tier-0 router.
7. **Globally Unique Tool Names**: Never reuse any reserved Ethorax core tool name:
   - Settings & App: `get_setting`, `change_setting`, `open_settings`, `restart_app`, `restart_app_with_admin`, `exit_app`, `send_notification`, `open_ethorax_folder`, `open_extension_folder`, `open_userdata_folder`
   - Extensions & Sessions: `create_extension`, `manage_extension`, `reload_extensions`, `list_chat_sessions`, `get_session_info`, `clear_chat_history`, `ask_user_clarification`
   - Mesh: `list_mesh_peers`, `send_remote_notification`, `run_remote_tool`
   - Web & Attachments: `web_search`, `search_web_images`, `fetch_webpage`, `deep_research`, `analyze_image`, `read_pdf`
   - Filesystem & Math: `list_dir`, `read_file`, `write_file`, `move_path`, `delete_path`, `search_file`, `search_folder`, `calculator`
   - Tasks & Processes: `create_task`, `create_folder_watch_task`, `list_tasks`, `get_task`, `modify_task`, `delete_task`, `toggle_task`, `list_active_apps`, `list_background_processes`, `list_system_services`, `is_process_exist`, `suspend_process`, `resume_process`, `close_process`, `kill_process`
   - Memory: `save_memory`, `update_memory`, `delete_memory`, `search_memory`

---

## 3. Entrypoint (`extensions/<ext_id>/main.py`)

`core/extensions_core/loader.py` imports `extensions/<ext_id>/main.py` dynamically. `core/toolextractor.py` resolves tool calls in this exact priority order:
1. `module.<tool_name>(**arguments)` (recommended when declaring one or more tools)
2. `module.execute(**arguments)`
3. `module.run(**arguments)`

Always implement `on_active()`, `on_deactive()`, `execute(**kwargs)`, `run(**kwargs)`, and top-level handlers matching each declared `function.name`:

```python
from __future__ import annotations
from pathlib import Path
from typing import Any, Dict
from core.extension_manager import get_userdata_path
from core.logger import logger
from core.notification import notification_manager


def on_active() -> None:
    # Lifecycle hook called on startup or when the user enables the extension
    logger.info("<Display Name> activated.")


def on_deactive() -> None:
    # Lifecycle hook called on disable, extension reload, or application shutdown
    logger.info("<Display Name> deactivated.")


def my_example_tool(query: str = "") -> Dict[str, Any]:
    try:
        storage_dir: Path = get_userdata_path()
        return {
            "status": "success",
            "storage": str(storage_dir),
            "message": f"Processed query: {query}",
        }
    except Exception as exc:
        logger.error(f"my_example_tool failed: {exc}", exc_info=True)
        return {"status": "error", "message": str(exc)}


def execute(**kwargs: Any) -> Dict[str, Any]:
    return my_example_tool(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    return execute(**kwargs)
```

Return contract:
- Always return a JSON-serializable `Dict[str, Any]` containing `"status": "success" | "error"` and `"message"`.
- Catch exceptions inside lifecycle hooks and tool functions, log via `logger.error(...)`, and return `{"status": "error", "message": ...}`.

---

## 4. Available Core APIs

Use only existing Ethorax core helpers:
- **Userdata storage**: `from core.extension_manager import get_userdata_path` -> returns `Path("userdata/extensions/<ext_id>")`. Write JSON atomically (`.tmp` then `.replace()`).
- **Logging**: `from core.logger import logger` (`debug`, `info`, `warning`, `error`).
- **Toast notifications**: `from core.notification import notification_manager` -> `notification_manager.notify(title, message, level="notify", duration_ms=5000, callback=None, play_audio=True)`. Valid levels: `"notify"`, `"warning"`, `"error"`. Minimum duration: `5000` ms.
- **Interactive Prompt Overlay confirmation/selection**: `from core.prompt_overlay import prompt_overlay` -> `prompt_overlay.enqueue_dialog(question=..., options=[...], callback=..., on_dismiss_callback=..., show_all_on_empty=True, placeholder=...)`. Always use this instead of `QMessageBox` or `input()` outside Chat UI.
- **Settings**: `from core.settings import load_settings, get_setting, update_setting, get_configured_main_model, get_configured_slm_model, get_configured_vlm_model`.
- **Optional dependency guard**: wrap third-party imports in `try / except ImportError` and call `from core.dependencies import notify_missing_dependency`:
  ```python
  try:
      import some_package
  except ImportError:
      notify_missing_dependency("some-package", "<Display Name>")
      return {"status": "error", "message": "Missing library 'some-package'. Run: pip install some-package"}
  ```

---

## 5. Optional PySide6 UI (`extensions/<ext_id>/gui.py`)

Follow these rules only when the extension provides a GUI window or dialog:
1. Use `PySide6` (`QtCore`, `QtGui`, `QtWidgets`) — never `PyQt5`, `PyQt6`, or `tkinter`.
2. Store a module-level window reference in `main.py` (`_dialog: Optional[QDialog] = None`) so non-modal windows are not garbage-collected when the tool returns.
3. Never hardcode static color hex palettes. Call `apply_theme(self)` from `core.theme`, read dynamic semantic tokens with `get_colors()` / `get_color()` / `get_ramp()` / `color_with_alpha()`, use `build_scrollbar_qss()`, and connect custom refreshes to `theme_manager.theme_changed`.
4. Set the window icon and screen placement using `load_ethorax_icon()` and `center_widget_on_cursor_screen(self)` (in `showEvent`) from `core.notification`.
5. Never auto-close extension dialogs on outside clicks; allow dismissal via `Esc` or a Close button.
6. Keep network/Ollama/disk-heavy operations off the Qt GUI thread (`QThread`, `QThreadPool`, or daemon `threading.Thread`), and stop threads/timers cleanly in `on_deactive()`.

---

## 6. Coding Rules & Output Format

- Start every `.py` file with `from __future__ import annotations`.
- Add complete type annotations to all functions, methods, parameters, and return types.
- Place every `#` comment on its own dedicated line above the code (zero same-line inline comments).
- Never use `pass` statements or `# TODO` placeholders (use `return` or `continue` instead).
- Format `.json` files with 4-space indentation.
- Output complete file contents labeled by relative path inside `extensions/<ext_id>/`.

---

## Task Specification

- **Extension ID:** `__EXT_ID__`
- **Extension Name:** `__DISPLAY_NAME__`
- **Category:** `__CATEGORY__`
- **Has GUI (`gui.py`):** [Yes / No]
- **Functionality & Tools:** [DESCRIBE THE TOOLS, ARGUMENTS, WORKFLOW, AND OPTIONAL UI]