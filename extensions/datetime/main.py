from __future__ import annotations
import os
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, Optional
from core.logger import logger


def on_active() -> None:
    # Invoked when the datetime extension is enabled or initialized
    logger.info("DateTime extension activated.")


def on_deactive() -> None:
    # Invoked when the datetime extension is disabled or application is exiting
    logger.info("DateTime extension deactivated.")


def execute(timezone_name: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
    # Resolves current system date and time
    now_local: datetime = datetime.now()
    now_utc: datetime = datetime.now(timezone.utc)

    # Offset calculations for common requested zones
    target_dt: datetime = now_local
    zone_label: str = "Local System Time"

    tz_input = timezone_name or kwargs.get("timezone")
    if tz_input:
        tz_lower: str = str(tz_input).strip().lower()
        if "tokyo" in tz_lower or "jst" in tz_lower:
            target_dt = now_utc + timedelta(hours=9)
            zone_label = "Tokyo (JST, UTC+9)"
        elif "utc" in tz_lower or "gmt" in tz_lower:
            target_dt = now_utc
            zone_label = "UTC"
        elif "est" in tz_lower or "new york" in tz_lower:
            target_dt = now_utc - timedelta(hours=5)
            zone_label = "Eastern Standard Time (UTC-5)"
        elif "pst" in tz_lower or "pacific" in tz_lower:
            target_dt = now_utc - timedelta(hours=8)
            zone_label = "Pacific Standard Time (UTC-8)"

    return {
        "status": "success",
        "zone": zone_label,
        "iso_timestamp": target_dt.isoformat(),
        "formatted_time": target_dt.strftime("%I:%M:%S %p"),
        "formatted_date": target_dt.strftime("%A, %B %d, %Y"),
        "day_of_week": target_dt.strftime("%A"),
    }


def run(**kwargs: Any) -> Dict[str, Any]:
    # Alias entry point matching execution dispatcher
    return execute(**kwargs)
