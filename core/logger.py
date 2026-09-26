import os
import inspect
import logging
from datetime import datetime
from typing import Any, Dict, Optional

# Track active logger instance
_logger_instance: Optional[logging.Logger] = None

# ANSI Escape Sequences for terminal coloring
COLOR_CODES = {
    "DEBUG": "\033[36m",     # Cyan
    "INFO": "\033[32m",      # Green
    "WARNING": "\033[33m",   # Yellow
    "ERROR": "\033[31m",     # Red
    "CRITICAL": "\033[1;31m" # Bold Red
}
RESET_CODE = "\033[0m"


class ColoredFormatter(logging.Formatter):
    """Custom formatter to inject ANSI color codes for console output."""
    def format(self, record: logging.LogRecord) -> str:
        log_level = record.levelname
        # Apply color mapping based on level if available
        if log_level in COLOR_CODES:
            color = COLOR_CODES[log_level]
            # Wrap the log level name with its matching color
            record.levelname = f"{color}{log_level}{RESET_CODE}"
            # Optional: You can also wrap the message string in color
            record.msg = f"{color}{record.msg}{RESET_CODE}"
            
        return super().format(record)


class PipelineContextFilter(logging.Filter):
    """Filters and injects the 'path / class / function' string into the log record."""
    
    def filter(self, record: logging.LogRecord) -> bool:
        context_str = f"{record.filename} > {record.funcName}"
        
        # Walk up the stack frames to find the caller's class name dynamically
        frame = inspect.currentframe()
        while frame:
            if frame.f_code.co_filename == record.pathname and frame.f_code.co_name == record.funcName:
                args, _, _, value_dict = inspect.getargvalues(frame)
                if args:
                    first_arg = value_dict.get(args[0])  # Fix tracking safely
                    if first_arg is not None:
                        if hasattr(first_arg, "__class__") and args[0] == "self":
                            class_name = first_arg.__class__.__name__
                            context_str = f"{record.filename} > {class_name} > {record.funcName}"
                        elif isinstance(first_arg, type) and args[0] == "cls":
                            class_name = first_arg.__name__
                            context_str = f"{record.filename} > {class_name} > {record.funcName}"
                break
            frame = frame.f_back
            
        record.path_class_func = context_str
        return True


def init_logger(log_level_str: str = "INFO") -> logging.Logger:
    global _logger_instance
    if _logger_instance is not None:
        return _logger_instance

    # Ensure log output directory exists
    log_dir: str = os.path.join(os.path.dirname(os.path.dirname(__file__)), "userdata", "logs")
    os.makedirs(log_dir, exist_ok=True)

    # Format timestamp for log filename
    session_time: str = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_file_path: str = os.path.join(log_dir, f"{session_time}.log")

    # Resolve log level enum
    log_level: int = getattr(logging, log_level_str.upper(), logging.INFO)

    # Initialize logger
    logger: logging.Logger = logging.getLogger("Ethorax")
    logger.setLevel(log_level)

    # Prevent duplicating handlers if re-initialized
    if not logger.handlers:
        # File Handler (Keeps clean plain-text format for storage)
        file_handler: logging.FileHandler = logging.FileHandler(log_file_path, encoding="utf-8")
        file_handler.setLevel(log_level)
        file_formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] [%(path_class_func)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        file_handler.setFormatter(file_formatter)

        # Console Handler (Uses custom formatting to add colors)
        console_handler: logging.StreamHandler = logging.StreamHandler()
        console_handler.setLevel(log_level)
        console_formatter = ColoredFormatter(
            "[%(asctime)s] [%(levelname)s] [%(path_class_func)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        console_handler.setFormatter(console_formatter)

        # Attach custom contextual filter to both handlers
        context_filter = PipelineContextFilter()
        file_handler.addFilter(context_filter)
        console_handler.addFilter(context_filter)

        logger.addHandler(file_handler)
        logger.addHandler(console_handler)

    _logger_instance = logger
    return logger


def get_logger() -> logging.Logger:
    global _logger_instance
    if _logger_instance is None:
        return init_logger("INFO")
    return _logger_instance
