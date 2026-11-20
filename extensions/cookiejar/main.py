from __future__ import annotations
from typing import Any, Dict, Optional
from PySide6.QtCore import QTimer
from core.logger import logger
from core.extension_manager import get_userdata_path
from extensions.cookiejar.gui import CookieJarWidget


def on_active() -> None:
    # Invoked when the cookie jar extension is activated
    logger.info("CookieJar extension activated and ready.")


def on_deactive() -> None:
    # Invoked when the cookie jar extension is deactivated or on app exit
    logger.info("CookieJar extension deactivated.")


def execute(custom_topic: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
    # Resolves isolated persistent userdata directory
    data_dir = get_userdata_path()

    # Launches the glassmorphic Fortune Cookie widget on the main GUI thread
    def _launch() -> None:
        widget: CookieJarWidget = CookieJarWidget(topic=custom_topic)
        widget.show()

    QTimer.singleShot(0, _launch)

    return {
        "status": "success",
        "action": "opened_cookie_jar",
        "topic": custom_topic or "general",
        "storage_path": str(data_dir),
    }


def run(**kwargs: Any) -> Dict[str, Any]:
    # Standard entrypoint alias
    return execute(**kwargs)
