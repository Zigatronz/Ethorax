from __future__ import annotations
import importlib.util
from pathlib import Path
from typing import Any, Dict
from PySide6.QtCore import QTimer
from core.logger import logger
from core.extension_manager import get_userdata_path


# Extension metadata constants populated during template scaffolding
EXT_ID: str = "__EXT_ID__"
DISPLAY_NAME: str = "__DISPLAY_NAME__"


def _load_gui_class() -> Any:
    # Loads CPURAMGraphWidget from sibling gui.py in the same folder
    gui_path: Path = Path(__file__).resolve().parent / "gui.py"
    spec = importlib.util.spec_from_file_location(f"ext_graph_gui_{EXT_ID}", str(gui_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load gui.py at {gui_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, "CPURAMGraphWidget")


def on_active() -> None:
    # Invoked when the CPU/RAM monitor extension is activated
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) CPU/RAM monitor activated.")


def on_deactive() -> None:
    # Invoked when the CPU/RAM monitor extension is deactivated
    logger.info(f"{DISPLAY_NAME} ({EXT_ID}) CPU/RAM monitor deactivated.")


def execute(**kwargs: Any) -> Dict[str, Any]:
    # Spawns the frameless PySide6 CPU & RAM Graph window on the main GUI thread
    data_dir: Path = get_userdata_path()

    def _launch() -> None:
        widget_cls = _load_gui_class()
        widget = widget_cls()
        widget.show()

    QTimer.singleShot(0, _launch)
    return {
        "status": "success",
        "action": "launched_cpu_ram_graph",
        "storage_path": str(data_dir),
    }


def run(**kwargs: Any) -> Dict[str, Any]:
    # Alias entrypoint for tool execution dispatcher
    return execute(**kwargs)
