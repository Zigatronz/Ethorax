from __future__ import annotations
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple


# Open-Meteo REST endpoints
FORECAST_API_URL: str = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY_API_URL: str = "https://air-quality-api.open-meteo.com/v1/air-quality"
ARCHIVE_API_URL: str = "https://archive-api.open-meteo.com/v1/archive"
GEOCODING_API_URL: str = "https://geocoding-api.open-meteo.com/v1/search"

# Standard WMO weather interpretation codes
WMO_WEATHER_CODES: Dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

# WMO codes representing storm or heavy rain hazard
STORM_WMO_CODES: set[int] = {65, 67, 81, 82, 86, 95, 96, 99}


def _decode_wmo(code: Any) -> str:
    # Converts numeric WMO code into human-readable weather description
    try:
        int_code: int = int(round(float(code)))
    except Exception:
        return "Unknown"
    return WMO_WEATHER_CODES.get(int_code, f"Weather code {int_code}")


def _wind_cardinal(degrees: Any) -> str:
    # Converts wind azimuth degrees into 16-point compass direction
    try:
        deg: float = float(degrees) % 360.0
    except Exception:
        return ""
    directions: List[str] = [
        "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
        "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
    ]
    idx: int = int((deg + 11.25) // 22.5) % 16
    return directions[idx]


def _classify_us_aqi(us_aqi: Optional[float]) -> Tuple[str, str]:
    # Maps US AQI value to health category and haze advisory
    if us_aqi is None:
        return "Unknown", "No AQI data available."
    if us_aqi <= 50:
        return "Good", "Clean air with minimal haze."
    if us_aqi <= 100:
        return "Moderate", "Acceptable air quality; slight haze possible for sensitive individuals."
    if us_aqi <= 150:
        return "Unhealthy for Sensitive Groups", "Noticeable haze; sensitive groups should limit prolonged outdoor exertion."
    if us_aqi <= 200:
        return "Unhealthy", "Elevated haze/particulates; reduce outdoor activity."
    if us_aqi <= 300:
        return "Very Unhealthy", "Heavy haze alert; avoid outdoor exertion and consider wearing an N95 mask."
    return "Hazardous", "Severe air quality emergency; remain indoors with air filtration."


def _safe_round(val: Any, digits: int = 1) -> Optional[float]:
    # Safely rounds numeric numpy/float values while converting NaN to None
    try:
        num: float = float(val)
        if num != num:
            return None
        return round(num, digits)
    except Exception:
        return None


def _unit_params(units: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    # Returns Open-Meteo unit query overrides and human-readable unit labels
    clean_u: str = str(units or "metric").strip().lower()
    if clean_u == "imperial":
        return (
            {
                "temperature_unit": "fahrenheit",
                "wind_speed_unit": "mph",
                "precipitation_unit": "inch",
            },
            {"temp": "°F", "wind": "mph", "precip": "in"},
        )
    return (
        {
            "temperature_unit": "celsius",
            "wind_speed_unit": "kmh",
            "precipitation_unit": "mm",
        },
        {"temp": "°C", "wind": "km/h", "precip": "mm"},
    )


def _format_epoch_iso(epoch_sec: int, utc_offset_sec: int) -> str:
    # Formats Unix epoch timestamp using the Open-Meteo response's local UTC offset
    tz = timezone(timedelta(seconds=int(utc_offset_sec)))
    return datetime.fromtimestamp(int(epoch_sec), tz=tz).strftime("%Y-%m-%d %H:%M")


def _build_series_timestamps(start_epoch: int, end_epoch: int, interval_sec: int, utc_offset_sec: int) -> List[str]:
    # Reconstructs local timestamps for Open-Meteo flatbuffers hourly/daily series
    out: List[str] = []
    if interval_sec <= 0:
        return out
    tz = timezone(timedelta(seconds=int(utc_offset_sec)))
    cur: int = int(start_epoch)
    end_int: int = int(end_epoch)
    while cur < end_int:
        dt = datetime.fromtimestamp(cur, tz=tz)
        out.append(dt.strftime("%Y-%m-%d %H:%M") if interval_sec < 86400 else dt.strftime("%Y-%m-%d"))
        cur += interval_sec
    return out


def _location_display(geo: Dict[str, Any]) -> str:
    # Joins resolved geographic components into a clean display label
    parts: List[str] = [p for p in (geo.get("name"), geo.get("admin1"), geo.get("country")) if p]
    return ", ".join(parts)
