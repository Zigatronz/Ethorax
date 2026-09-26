import os
import json
from typing import Any, Dict, Optional
from core.logger import get_logger

# Define file paths
ROOT_DIR: str = os.path.dirname(os.path.dirname(__file__))
CONSTANTS_FILE: str = os.path.join(os.path.dirname(__file__), "constants.json")
SETTINGS_FILE: str = os.path.join(ROOT_DIR, "userdata", "settings.json")


def load_constants() -> Dict[str, Any]:
    # Load central static constants from core/constants.json
    if not os.path.exists(CONSTANTS_FILE):
        raise FileNotFoundError(f"Missing core constants file: {CONSTANTS_FILE}")
    
    with open(CONSTANTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def load_settings() -> Dict[str, Any]:
    # Load runtime user settings from userdata/settings.json
    constants: Dict[str, Any] = load_constants()
    default_settings: Dict[str, Any] = constants.get("default_settings", {})

    if not os.path.exists(SETTINGS_FILE):
        save_settings(default_settings)
        logger = get_logger()
        logger.info(f"Created default settings file: {SETTINGS_FILE}")
        return default_settings

    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            user_settings: Dict[str, Any] = json.load(f)
            # Merge user settings with defaults for missing keys
            for key, val in default_settings.items():
                if key not in user_settings:
                    user_settings[key] = val
            return user_settings
    except Exception as e:
        get_logger().error(f"Failed to read settings.json, falling back to defaults: {e}")
        return default_settings


def save_settings(settings: Dict[str, Any]) -> bool:
    # Persist updated settings map to userdata/settings.json
    os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        logger = get_logger()
        logger.info(f"Settings saved to: {SETTINGS_FILE}")
        return True
    except Exception as e:
        get_logger().error(f"Failed to write settings.json: {e}")
        return False


def get_setting_key(key: str, default: Optional[Any] = None) -> Any:
    # Retrieve a specific settings value by key
    settings: Dict[str, Any] = load_settings()
    return settings.get(key, default)


def update_setting_key(key: str, value: Any) -> str:
    # Updates a specific core setting key in settings.json
    settings: Dict[str, Any] = load_settings()
    
    # Type cast numerical values
    if key == "slm_debounce_ms":
        try:
            value = int(value)
        except ValueError:
            return f"Error: 'slm_debounce_ms' must be an integer."

    settings[key] = value
    if save_settings(settings):
        get_logger().info(f"Setting updated: {key} -> {value}")
        return f"Successfully updated setting '{key}' to '{value}'."
        
    return f"Failed to save setting '{key}'."

