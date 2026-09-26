import os
import json
import inspect
from typing import Any, Dict, List, Optional, cast
from core.settings import load_constants, load_settings, save_settings
from core.logger import get_logger

ROOT_DIR: str = os.path.dirname(os.path.dirname(__file__))
EXTENSIONS_DIR: str = os.path.join(ROOT_DIR, "extensions")
USERDATA_EXT_DIR: str = os.path.join(ROOT_DIR, "userdata", "extensions")


def get_userdata_path(ext_name: Optional[str] = None) -> str:
    # Resolves isolated storage path under userdata/extensions/<ext_name>
    # If ext_name is not provided, inspects frame stack to infer caller module path
    if not ext_name:
        stack = inspect.stack()
        for frame in stack[1:]:
            filename = frame.filename
            # Match caller file path inside extensions directory
            if "extensions" in filename:
                parts = os.path.normpath(filename).split(os.sep)
                if "extensions" in parts:
                    idx = parts.index("extensions")
                    if idx + 1 < len(parts):
                        ext_name = parts[idx + 1]
                        break

    if not ext_name:
        get_logger().warning("Unable to resolve extension name from call stack. Using default fallback.")
        ext_name = "shared_context"

    target_path = os.path.join(USERDATA_EXT_DIR, ext_name)
    os.makedirs(target_path, exist_ok=True)
    return target_path


class ExtensionManager:
    def __init__(self) -> None:
        self.logger = get_logger()
        self.constants = load_constants()
        self.valid_categories: List[str] = cast( Dict[str, Any], self.constants.get("extension", {}) ).get("categories", [])
        self.discovered_extensions: Dict[str, Dict[str, Any]] = {}
        self.scan_extensions()

    def scan_extensions(self) -> Dict[str, Dict[str, Any]]:
        # Scans extensions directory and validates extension.json metadata files
        self.discovered_extensions.clear()

        if not os.path.exists(EXTENSIONS_DIR):
            os.makedirs(EXTENSIONS_DIR, exist_ok=True)
            return self.discovered_extensions

        for item in os.listdir(EXTENSIONS_DIR):
            ext_folder = os.path.join(EXTENSIONS_DIR, item)
            json_path = os.path.join(ext_folder, "extension.json")

            if os.path.isdir(ext_folder) and os.path.exists(json_path):
                try:
                    with open(json_path, "r", encoding="utf-8") as f:
                        meta = json.load(f)

                    # Validate extension category
                    ext_type = meta.get("type", "utility")
                    if ext_type not in self.valid_categories:
                        self.logger.warning(
                            f"Extension '{item}' has invalid type '{ext_type}'. "
                            f"Must be one of {self.valid_categories}. Defaulting to 'utility'."
                        )
                        meta["type"] = "utility"

                    # Dynamic last modified timestamp override
                    meta["date_last_mod"] = os.path.getmtime(ext_folder)
                    meta["folder_name"] = item
                    self.discovered_extensions[item] = meta

                except Exception as e:
                    self.logger.error(f"Failed to load extension metadata for '{item}': {e}")

        return self.discovered_extensions

    def get_enabled_extensions(self) -> List[str]:
        # Returns active extension keys defined in userdata/settings.json
        settings = load_settings()
        return settings.get("enabled_extensions", [])

    def enable_extension(self, ext_name: str) -> bool:
        # Enables an extension by key
        if ext_name not in self.discovered_extensions:
            self.logger.error(f"Cannot enable unknown extension '{ext_name}'.")
            return False

        settings = load_settings()
        enabled = settings.get("enabled_extensions", [])
        if ext_name not in enabled:
            enabled.append(ext_name)
            settings["enabled_extensions"] = enabled
            save_settings(settings)
            self.logger.info(f"Extension '{ext_name}' enabled.")
        return True

    def disable_extension(self, ext_name: str) -> bool:
        # Disables an extension by key
        settings = load_settings()
        enabled = settings.get("enabled_extensions", [])
        if ext_name in enabled:
            enabled.remove(ext_name)
            settings["enabled_extensions"] = enabled
            save_settings(settings)
            self.logger.info(f"Extension '{ext_name}' disabled.")
        return True

    def get_active_tools(self) -> List[Dict[str, Any]]:
        # Collects executable tool schemas from all enabled extensions
        enabled = self.get_enabled_extensions()
        active_tools = []

        for ext_name in enabled:
            if ext_name in self.discovered_extensions:
                meta = self.discovered_extensions[ext_name]
                tools = meta.get("tools", [])
                for tool in tools:
                    # Inject extension ownership context into tool metadata
                    tool_entry = tool.copy()
                    tool_entry["_extension"] = ext_name
                    tool_entry["_persist_chat"] = meta.get("persist_chat", True)
                    active_tools.append(tool_entry)

        # output example:
        # [
        #     {
        #         'name': 'add_cookie',
        #         'description': 'Add one or more cookies to the cookie jar.',
        #         'parameters': {...},
        #         '_extension': 'cookiejar',
        #         '_persist_chat': True
        #     },
        #     {
        #         'name'name': 'check_cookies',
        #         'description': 'Check how many cookies are currently inside the jar.',
        #         'parameters': {...},
        #         '_extension': 'cookiejar',
        #         '_persist_chat': True
        #     }
        # ]
        return active_tools