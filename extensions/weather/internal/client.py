from __future__ import annotations
from pathlib import Path
from typing import Any, Optional, Tuple

from core.extension_manager import get_userdata_path
from core.logger import logger


# Cached singleton openmeteo_requests.Client instance
_OPENMETEO_CLIENT: Optional[Any] = None


def _get_openmeteo_client() -> Tuple[Optional[Any], str]:
    # Lazily creates an openmeteo_requests.Client backed by requests_cache + retry_requests
    global _OPENMETEO_CLIENT
    if _OPENMETEO_CLIENT is not None:
        return _OPENMETEO_CLIENT, ""

    try:
        import openmeteo_requests
    except ImportError:
        from core.dependencies import notify_missing_dependency

        notify_missing_dependency(
            "openmeteo-requests",
            feature_name="Weather Forecast extension",
            extra_packages=["requests-cache", "retry-requests"],
        )
        return None, (
            "The 'openmeteo-requests' package is not installed. "
            "Install it with: pip install openmeteo-requests requests-cache retry-requests"
        )

    session: Any = None
    try:
        import requests_cache
        from retry_requests import retry

        cache_path: Path = get_userdata_path("weather") / "openmeteo_cache"
        cached_sess = requests_cache.CachedSession(str(cache_path), expire_after=600)
        session = retry(cached_sess, retries=3, backoff_factor=0.3)
    except ImportError as imp_exc:
        from core.dependencies import notify_missing_dependency

        missing_mod: str = str(getattr(imp_exc, "name", "") or "requests-cache")
        pip_pkg: str = "retry-requests" if "retry" in missing_mod else "requests-cache"
        notify_missing_dependency(pip_pkg, feature_name="Weather Forecast caching/retries")
        logger.debug(f"[weather] Optional requests-cache/retry-requests unavailable ({imp_exc}); using default session.")
    except Exception as exc:
        logger.debug(f"[weather] Optional requests-cache/retry-requests unavailable ({exc}); using default session.")

    _OPENMETEO_CLIENT = (
        openmeteo_requests.Client(session=session)
        if session is not None
        else openmeteo_requests.Client()
    )
    logger.debug("[weather] Initialized openmeteo_requests.Client successfully.")
    return _OPENMETEO_CLIENT, ""
