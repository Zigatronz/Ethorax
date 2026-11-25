from __future__ import annotations
from typing import Any, Callable, Dict

from core.logger import logger
from extensions.weather.internal import (
    AIR_QUALITY_API_URL,
    ARCHIVE_API_URL,
    FORECAST_API_URL,
    GEOCODING_API_URL,
    STORM_WMO_CODES,
    WMO_WEATHER_CODES,
    _PLACEHOLDER_LOCATIONS,
    _build_series_timestamps,
    _classify_us_aqi,
    _decode_wmo,
    _format_epoch_iso,
    _get_geocode_memory_path,
    _get_openmeteo_client,
    _is_placeholder_location,
    _load_geocode_memory,
    _location_display,
    _normalize_address_key,
    _resolve_location,
    _safe_round,
    _save_geocode_memory,
    _unit_params,
    _wind_cardinal,
    get_air_quality,
    get_current_weather,
    get_daily_forecast,
    get_historical_weather,
    get_hourly_forecast,
    get_rain_storm_tracking,
)


def on_active() -> None:
    logger.info("[weather] Weather Forecast extension activated (Open-Meteo ready).")


def on_deactive() -> None:
    logger.info("[weather] Weather Forecast extension deactivated.")


def execute(tool_name: str = "get_current_weather", **kwargs: Any) -> Dict[str, Any]:
    # Compatibility router mapping execute() calls to the requested weather function
    dispatch: Dict[str, Callable[..., Dict[str, Any]]] = {
        "get_current_weather": get_current_weather,
        "get_hourly_forecast": get_hourly_forecast,
        "get_daily_forecast": get_daily_forecast,
        "get_rain_storm_tracking": get_rain_storm_tracking,
        "get_air_quality": get_air_quality,
        "get_historical_weather": get_historical_weather,
    }
    handler = dispatch.get(str(tool_name).strip(), get_current_weather)
    return handler(**kwargs)


def run(**kwargs: Any) -> Dict[str, Any]:
    # Secondary fallback alias expected by ToolExtractor
    return execute(**kwargs)
