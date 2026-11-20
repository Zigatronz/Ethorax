from __future__ import annotations
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.logger import logger
from core.extension_manager import get_userdata_path


# Extension metadata constants populated during template scaffolding
EXT_ID: str = "__EXT_ID__"
DISPLAY_NAME: str = "__DISPLAY_NAME__"


def on_active() -> None:
    # Invoked when the external runner extension is activated
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) external runner activated.")


def on_deactive() -> None:
    # Invoked when the external runner extension is deactivated
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) external runner deactivated.")


def execute(command: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
    # Runs worker_script.py or a custom command and captures output
    storage_dir: Path = get_userdata_path()
    script_path: Path = Path(__file__).resolve().parent / "worker_script.py"

    cmd_list: List[str] = (
        [sys.executable, str(script_path)] if not command else command.split()
    )
    try:
        proc: subprocess.CompletedProcess[str] = subprocess.run(
            cmd_list,
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        return {
            "status": "success" if proc.returncode == 0 else "error",
            "returncode": proc.returncode,
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
            "userdata_dir": str(storage_dir),
        }
    except Exception as exc:
        logger.error(f"Subprocess execution error in {EXT_ID}: {exc}")
        return {"status": "error", "message": str(exc)}


def run(**kwargs: Any) -> Dict[str, Any]:
    # Alias entrypoint for tool execution dispatcher
    return execute(**kwargs)
