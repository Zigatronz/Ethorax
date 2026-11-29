from __future__ import annotations
import logging
from typing import Any

try:
    from core.logger import logger as _ethorax_logger
except ImportError:
    _ethorax_logger = None


DEFAULT_MAX_LOG_LINES: int = 1000


class _EthoraxLoggerAdapter:
    def __init__(self, component: str) -> None:
        self._prefix: str = f"[ytdlp_mp3.{component}] "
        self._fallback: logging.Logger = logging.getLogger(f"ytdlp_mp3.{component}")

    def debug(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        text: str = f"{self._prefix}{msg}"
        if _ethorax_logger is not None:
            _ethorax_logger.debug(text, *args, **kwargs)
            return
        self._fallback.debug(text, *args, **kwargs)

    def info(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        text: str = f"{self._prefix}{msg}"
        if _ethorax_logger is not None:
            _ethorax_logger.info(text, *args, **kwargs)
            return
        self._fallback.info(text, *args, **kwargs)

    def warning(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        text: str = f"{self._prefix}{msg}"
        if _ethorax_logger is not None:
            _ethorax_logger.warning(text, *args, **kwargs)
            return
        self._fallback.warning(text, *args, **kwargs)

    def error(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        text: str = f"{self._prefix}{msg}"
        if _ethorax_logger is not None:
            _ethorax_logger.error(text, *args, **kwargs)
            return
        self._fallback.error(text, *args, **kwargs)

    def critical(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        text: str = f"{self._prefix}{msg}"
        if _ethorax_logger is not None:
            _ethorax_logger.critical(text, *args, **kwargs)
            return
        self._fallback.critical(text, *args, **kwargs)

    def log(self, level: int, msg: Any, *args: Any, **kwargs: Any) -> None:
        if level >= logging.ERROR:
            self.error(msg, *args, **kwargs)
        elif level >= logging.WARNING:
            self.warning(msg, *args, **kwargs)
        elif level >= logging.INFO:
            self.info(msg, *args, **kwargs)
        else:
            self.debug(msg, *args, **kwargs)


def configure_logging(max_lines: int = DEFAULT_MAX_LOG_LINES) -> None:
    _ = max_lines
    return


def get_logger(name: str) -> _EthoraxLoggerAdapter:
    short_name: str = str(name or "main").rsplit(".", 1)[-1]
    return _EthoraxLoggerAdapter(short_name)
