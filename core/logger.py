from __future__ import annotations
import inspect
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional


# Root directory of Ethorax project
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Path to persistent settings
SETTINGS_PATH: Path = BASE_DIR / "userdata" / "settings.json"

# Path to log output folder
LOGS_DIR: Path = BASE_DIR / "userdata" / "logs"

# Ensure logs directory exists
LOGS_DIR.mkdir(parents=True, exist_ok=True)


class EthoraxLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Determine relative file path with line number
        try:
            rel_file = str(Path(record.pathname).relative_to(BASE_DIR))
        except Exception:
            rel_file = record.filename
        file_lineno: str = f"{rel_file}:{record.lineno}"

        # Resolve class and function name from stack frame if possible
        func_name: str = record.funcName
        class_name: str = ""

        # Inspect current call stack to locate the calling class instance
        stack = inspect.stack()
        for frame_info in stack:
            frame = frame_info.frame
            if frame.f_code.co_name == func_name and frame.f_code.co_filename == record.pathname:
                if "self" in frame.f_locals:
                    class_name = frame.f_locals["self"].__class__.__name__
                elif "cls" in frame.f_locals and isinstance(frame.f_locals["cls"], type):
                    class_name = frame.f_locals["cls"].__name__
                break

        # Construct class/function scope tag
        if class_name:
            scope_tag: str = f"{class_name} > {func_name}"
        else:
            scope_tag: str = func_name

        timestamp: str = datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S")
        record_msg: str = record.getMessage()

        # Format: [date time] [log level] [file and line] [class/func] log msg
        formatted: str = f"[{timestamp}] [{record.levelname}] [{file_lineno}] [{scope_tag}] {record_msg}"

        # Append formatted traceback whenever exc_info or stack_info is attached
        if record.exc_info:
            if not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            formatted = f"{formatted}\n{record.exc_text}"
        if record.stack_info:
            formatted = f"{formatted}\n{self.formatStack(record.stack_info)}"

        return formatted


class FlushingFileHandler(logging.FileHandler):
    # Immediately flushes every log record to disk so errors and debug entries are never lost in buffers
    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        try:
            self.flush()
        except Exception:
            return


def _resolve_log_level(override_level: Optional[str] = None) -> int:
    # Default fallback log level is DEBUG for full diagnostic visibility
    level_str: str = "DEBUG"
    if override_level is not None and str(override_level).strip():
        level_str = str(override_level).strip().upper()
    elif SETTINGS_PATH.is_file():
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as file_handle:
                data: Dict[str, Any] = json.load(file_handle)
                level_str = str(data.get("log_level", "DEBUG")).upper()
        except Exception:
            level_str = "DEBUG"

    # Mapping string names to logging levels
    mapping: Dict[str, int] = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }
    return mapping.get(level_str, logging.DEBUG)


def setup_logger(name: str = "Ethorax") -> logging.Logger:
    # Retrieve configured severity level
    log_level: int = _resolve_log_level()
    logger_instance: logging.Logger = logging.getLogger(name)
    logger_instance.propagate = False

    # Avoid duplicate handlers on re-initialization
    if logger_instance.hasHandlers():
        logger_instance.setLevel(log_level)
        for handler in logger_instance.handlers:
            handler.setLevel(log_level)
        return logger_instance

    logger_instance.setLevel(log_level)

    # Custom structured formatter
    formatter: EthoraxLogFormatter = EthoraxLogFormatter()

    # File log path with date and time
    timestamp_slug: str = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file_path: Path = LOGS_DIR / f"{timestamp_slug}.log"

    # Auto-flushing file handler ensures every DEBUG/ERROR line hits disk immediately
    file_handler: FlushingFileHandler = FlushingFileHandler(
        str(log_file_path),
        encoding="utf-8",
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)
    logger_instance.addHandler(file_handler)

    # Guard console stream handler because pythonw.exe (.pyw) sets sys.stdout to None on Windows
    if sys.stdout is not None:
        console_handler: logging.StreamHandler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(log_level)
        console_handler.setFormatter(formatter)
        logger_instance.addHandler(console_handler)

    return logger_instance


# Centralized singleton logger instance
logger: logging.Logger = setup_logger()


def refresh_logger_level(override_level: Optional[str] = None) -> None:
    # Dynamically updates the logger and all attached handlers when log_level changes in settings
    new_level: int = _resolve_log_level(override_level)
    logger.setLevel(new_level)
    for handler in logger.handlers:
        handler.setLevel(new_level)
    logger.info(f"Logger severity dynamically updated to {logging.getLevelName(new_level)}")
