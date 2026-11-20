from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
from core.logger import logger
from core.extension_manager import get_userdata_path


# Extension metadata constants populated during template scaffolding
EXT_ID: str = "__EXT_ID__"
DISPLAY_NAME: str = "__DISPLAY_NAME__"


def on_active() -> None:
    # Invoked when the extension is enabled or activated at startup
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) on_active triggered.")


def on_deactive() -> None:
    # Invoked when the extension is disabled or on application exit
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) on_deactive triggered.")


def execute(**kwargs: Any) -> Dict[str, Any]:
    # Example command storing invocation timestamp in isolated userdata folder
    storage_dir: Path = get_userdata_path()
    state_file: Path = storage_dir / "example_state.json"
    now_str: str = datetime.now().isoformat()

    payload: Dict[str, Any] = {
        "extension": EXT_ID,
        "name": DISPLAY_NAME,
        "last_executed": now_str,
        "parameters_received": kwargs,
    }
    try:
        with open(state_file, "w", encoding="utf-8") as file_handle:
            json.dump(payload, file_handle, indent=4)
    except Exception as exc:
        logger.warning(f"Could not write state file: {exc}")

    return {
        "status": "success",
        "message": f"Executed {DISPLAY_NAME} example command.",
        "timestamp": now_str,
        "userdata_dir": str(storage_dir),
    }


def run(**kwargs: Any) -> Dict[str, Any]:
    # Alias entrypoint for tool execution dispatcher
    return execute(**kwargs)
