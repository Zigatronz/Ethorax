from __future__ import annotations
import json
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.extension_manager import get_userdata_path
from core.logger import logger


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

# Cached singleton openmeteo_requests.Client instance
_OPENMETEO_CLIENT: Optional[Any] = None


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


def _get_geocode_memory_path() -> Path:
    # Returns persistent address -> coordinate memory file inside userdata/extensions/weather/
    return get_userdata_path("weather") / "geocode_memory.json"


# Generic non-geographic placeholder strings LLMs sometimes emit instead of omitting location
_PLACEHOLDER_LOCATIONS: set[str] = {
    "your location",
    "my location",
    "current location",
    "user location",
    "user's location",
    "users location",
    "the user's location",
    "the user location",
    "my current location",
    "your current location",
    "this location",
    "default location",
    "local location",
    "here",
    "right here",
    "local",
    "locally",
    "local area",
    "my area",
    "your area",
    "this area",
    "current area",
    "my city",
    "your city",
    "current city",
    "my town",
    "my address",
    "your address",
    "user address",
    "settings",
    "settings address",
    "configured address",
    "home",
    "my home",
    "default",
    "auto",
    "automatic",
    "detect",
    "unknown",
    "none",
    "null",
    "n/a",
    "na",
    "nearby",
    "around here",
    "where i am",
    "outside",
}


def _normalize_address_key(address: str) -> str:
    # Normalizes an address string for case-insensitive coordinate memory lookup
    return " ".join(str(address or "").strip().lower().split())


def _is_placeholder_location(location_str: str) -> bool:
    # Detects non-geographic placeholder phrases so they fall back to Settings address instead of geocoding
    norm: str = _normalize_address_key(location_str).strip("\"'`()[]{}<>.,!?")
    if not norm:
        return True
    if norm in _PLACEHOLDER_LOCATIONS:
        return True
    import re
    if re.match(
        r"^(?:the\s+)?(?:your|my|user'?s?|current|local|default|configured|this)\s+"
        r"(?:current\s+)?(?:location|address|city|place|area|town|region|position|coordinates?)$",
        norm,
    ):
        return True
    if re.match(r"^(?:<|\{|\[).*(?:location|address|city).*(?:>|\}|\])$", norm):
        return True
    return False


def _load_geocode_memory() -> Dict[str, Dict[str, Any]]:
    # Loads remembered address-to-coordinate mappings from disk and auto-purges poisoned placeholder keys
    mem_path: Path = _get_geocode_memory_path()
    if not mem_path.is_file():
        return {}
    try:
        with open(mem_path, "r", encoding="utf-8") as fh:
            data: Any = json.load(fh)
            if isinstance(data, dict):
                cleaned: Dict[str, Dict[str, Any]] = {}
                removed_keys: List[str] = []
                for k, v in data.items():
                    if _is_placeholder_location(str(k)):
                        removed_keys.append(str(k))
                    else:
                        cleaned[str(k)] = v
                if removed_keys:
                    logger.info(f"[weather] Purged placeholder key(s) from geocode_memory.json: {removed_keys}")
                    _save_geocode_memory(cleaned)
                return cleaned
    except Exception as exc:
        logger.debug(f"[weather] Failed to read geocode memory cache: {exc}")
    return {}


def _save_geocode_memory(memory: Dict[str, Dict[str, Any]]) -> None:
    # Saves remembered address-to-coordinate mappings (refusing placeholder keys) with 4-space JSON indentation
    mem_path: Path = _get_geocode_memory_path()
    sanitized: Dict[str, Dict[str, Any]] = {
        str(k): v for k, v in memory.items() if not _is_placeholder_location(str(k))
    }
    try:
        mem_path.parent.mkdir(parents=True, exist_ok=True)
        with open(mem_path, "w", encoding="utf-8") as fh:
            json.dump(sanitized, fh, indent=4)
    except Exception as exc:
        logger.warning(f"[weather] Failed to save geocode memory cache: {exc}")


def _resolve_location(
    location: str = "",
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    # Resolves coordinates via explicit lat/lon, persistent memory cache, settings address fallback, and geopy Nominatim
    if latitude is not None and longitude is not None:
        try:
            lat_f: float = float(latitude)
            lon_f: float = float(longitude)
            return {
                "name": str(location).strip() or f"{lat_f:.4f}, {lon_f:.4f}",
                "country": "",
                "admin1": "",
                "latitude": lat_f,
                "longitude": lon_f,
                "timezone": "auto",
            }, ""
        except Exception as exc:
            return None, f"Invalid latitude/longitude values: {exc}"

    raw_loc: str = str(location or "").strip()
    clean_loc: str = raw_loc
    if raw_loc and _is_placeholder_location(raw_loc):
        logger.info(
            f"[weather] Ignoring placeholder location '{raw_loc}' from tool call; "
            "falling back to Settings address."
        )
        clean_loc = ""

    used_settings_address: bool = False
    if not clean_loc:
        try:
            from core.settings import get_configured_address
            clean_loc = get_configured_address()
            if clean_loc:
                used_settings_address = True
                logger.debug(f"[weather] Location parameter omitted; using Settings address '{clean_loc}'.")
        except Exception as exc:
            logger.debug(f"[weather] Could not read default address from settings: {exc}")

    if not clean_loc:
        return None, (
            "No location provided and Settings 'address' is blank. "
            "Please provide a location or set your address in Ethorax Settings."
        )

    # Step 1: Check persistent coordinate memory so geopy is never queried repeatedly for known addresses
    norm_key: str = _normalize_address_key(clean_loc)
    memory: Dict[str, Dict[str, Any]] = _load_geocode_memory()
    cached_entry: Optional[Dict[str, Any]] = memory.get(norm_key)
    if (
        isinstance(cached_entry, dict)
        and cached_entry.get("latitude") is not None
        and cached_entry.get("longitude") is not None
    ):
        logger.debug(
            f"[weather] Coordinate memory HIT for '{clean_loc}' -> "
            f"({cached_entry['latitude']}, {cached_entry['longitude']})"
        )
        return {
            "name": str(cached_entry.get("name", clean_loc)),
            "admin1": str(cached_entry.get("admin1", "")),
            "country": str(cached_entry.get("country", "")),
            "latitude": float(cached_entry["latitude"]),
            "longitude": float(cached_entry["longitude"]),
            "timezone": str(cached_entry.get("timezone", "auto")),
            "from_memory": True,
            "from_settings_address": used_settings_address,
        }, ""

    # Step 2: Geocode via geopy.geocoders.Nominatim
    resolved: Optional[Dict[str, Any]] = None
    try:
        from geopy.geocoders import Nominatim

        logger.debug(f"[weather] Geocoding '{clean_loc}' via geopy.geocoders.Nominatim...")
        geolocator = Nominatim(user_agent="Ethorax-Weather/1.1")
        geo_res = geolocator.geocode(clean_loc, timeout=10, addressdetails=True)
        if geo_res is not None:
            raw_addr: Dict[str, Any] = dict((getattr(geo_res, "raw", {}) or {}).get("address", {}) or {})
            city_name: str = str(
                raw_addr.get("city")
                or raw_addr.get("town")
                or raw_addr.get("village")
                or raw_addr.get("municipality")
                or raw_addr.get("county")
                or clean_loc
            ).strip()
            admin1: str = str(raw_addr.get("state") or raw_addr.get("region") or "").strip()
            country: str = str(raw_addr.get("country") or "").strip()
            resolved = {
                "name": city_name,
                "admin1": admin1,
                "country": country,
                "display_name": str(getattr(geo_res, "address", clean_loc)),
                "latitude": float(geo_res.latitude),
                "longitude": float(geo_res.longitude),
                "timezone": "auto",
            }
            logger.info(
                f"[weather] Nominatim geocoded '{clean_loc}' -> ({resolved['latitude']}, {resolved['longitude']})"
            )
    except ImportError:
        from core.dependencies import notify_missing_dependency
        notify_missing_dependency("geopy", feature_name="Weather Nominatim geocoding")
        logger.warning(
            "[weather] 'geopy' is not installed; install via 'pip install geopy'. "
            "Falling back to Open-Meteo geocoding API."
        )
    except Exception as exc:
        logger.warning(f"[weather] geopy Nominatim geocoding failed for '{clean_loc}': {exc}")

    # Step 3: Fallback to Open-Meteo Geocoding API if geopy is unavailable or returned None
    if resolved is None:
        query_params: str = urllib.parse.urlencode({"name": clean_loc, "count": 1, "language": "en", "format": "json"})
        url: str = f"{GEOCODING_API_URL}?{query_params}"
        logger.debug(f"[weather] Fallback geocoding '{clean_loc}' via {url}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Ethorax-Weather/1.1"})
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                payload: Dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            results: List[Dict[str, Any]] = list(payload.get("results", []) or [])
            if results:
                top: Dict[str, Any] = results[0]
                resolved = {
                    "name": str(top.get("name", clean_loc)),
                    "admin1": str(top.get("admin1", "")),
                    "country": str(top.get("country", "")),
                    "latitude": float(top["latitude"]),
                    "longitude": float(top["longitude"]),
                    "timezone": str(top.get("timezone", "auto")),
                }
        except Exception as exc:
            logger.error(f"[weather] Fallback geocoding failed for '{clean_loc}': {exc}")
            return None, f"Failed to geocode '{clean_loc}': {exc}"

    if resolved is None:
        return None, f"Could not find geographic coordinates for location '{clean_loc}'."

    # Persist into coordinate memory cache so future requests avoid redundant geocoding
    memory[norm_key] = {
        "query": clean_loc,
        "name": resolved["name"],
        "admin1": resolved.get("admin1", ""),
        "country": resolved.get("country", ""),
        "latitude": resolved["latitude"],
        "longitude": resolved["longitude"],
        "timezone": resolved.get("timezone", "auto"),
        "cached_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_geocode_memory(memory)
    logger.debug(f"[weather] Stored coordinate memory entry for '{clean_loc}' -> ({resolved['latitude']}, {resolved['longitude']})")

    resolved["from_memory"] = False
    resolved["from_settings_address"] = used_settings_address
    return resolved, ""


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
    parts: List[str] = [p for p in (geo.get("name"), geo.get("admin1"), geo.get("country")) if p]
    return ", ".join(parts)


def get_current_weather(
    location: str = "",
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    units: str = "metric",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Fetches live current weather (temperature, feels-like, humidity, wind, pressure, condition)
    client, err = _get_openmeteo_client()
    if client is None:
        return {"status": "error", "message": err}

    geo, geo_err = _resolve_location(location, latitude, longitude)
    if geo is None:
        return {"status": "error", "message": geo_err}

    unit_q, labels = _unit_params(units)
    params: Dict[str, Any] = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "timezone": "auto",
        "current": [
            "temperature_2m",
            "relative_humidity_2m",
            "apparent_temperature",
            "is_day",
            "precipitation",
            "rain",
            "weather_code",
            "cloud_cover",
            "surface_pressure",
            "wind_speed_10m",
            "wind_direction_10m",
            "wind_gusts_10m",
        ],
        **unit_q,
    }

    try:
        responses = client.weather_api(FORECAST_API_URL, params=params)
        resp = responses[0]
        cur = resp.Current()
        utc_offset: int = int(resp.UtcOffsetSeconds())

        temp = _safe_round(cur.Variables(0).Value())
        humidity = _safe_round(cur.Variables(1).Value(), 0)
        feels_like = _safe_round(cur.Variables(2).Value())
        is_day = bool(round(float(cur.Variables(3).Value())))
        precip = _safe_round(cur.Variables(4).Value(), 2)
        rain = _safe_round(cur.Variables(5).Value(), 2)
        w_code = int(round(float(cur.Variables(6).Value())))
        cloud = _safe_round(cur.Variables(7).Value(), 0)
        pressure = _safe_round(cur.Variables(8).Value(), 1)
        wind_spd = _safe_round(cur.Variables(9).Value())
        wind_dir = _safe_round(cur.Variables(10).Value(), 0)
        wind_gust = _safe_round(cur.Variables(11).Value())

        result: Dict[str, Any] = {
            "status": "success",
            "location": _location_display(geo),
            "coordinates": {"latitude": geo["latitude"], "longitude": geo["longitude"]},
            "observed_at": _format_epoch_iso(cur.Time(), utc_offset),
            "units": labels,
            "current": {
                "condition": _decode_wmo(w_code),
                "weather_code": w_code,
                "is_daytime": is_day,
                "temperature": temp,
                "feels_like": feels_like,
                "humidity_percent": humidity,
                "cloud_cover_percent": cloud,
                "wind_speed": wind_spd,
                "wind_gusts": wind_gust,
                "wind_direction_deg": wind_dir,
                "wind_cardinal": _wind_cardinal(wind_dir),
                "precipitation": precip,
                "rain": rain,
                "surface_pressure_hpa": pressure,
            },
        }
        logger.info(f"[weather] Current weather fetched for {result['location']}: {temp}{labels['temp']} ({_decode_wmo(w_code)})")
        return result
    except Exception as exc:
        logger.error(f"[weather] get_current_weather error: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed to fetch current weather: {exc}"}


def get_hourly_forecast(
    location: str = "",
    hours: int = 24,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    units: str = "metric",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Fetches hourly forecast (temperature, feels-like temp, cloud cover, wind, rain probability)
    client, err = _get_openmeteo_client()
    if client is None:
        return {"status": "error", "message": err}

    geo, geo_err = _resolve_location(location, latitude, longitude)
    if geo is None:
        return {"status": "error", "message": geo_err}

    clamped_hours: int = max(1, min(72, int(hours or 24)))
    forecast_days: int = max(1, min(4, (clamped_hours // 24) + 2))
    unit_q, labels = _unit_params(units)
    params: Dict[str, Any] = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "timezone": "auto",
        "forecast_days": forecast_days,
        "hourly": [
            "temperature_2m",
            "apparent_temperature",
            "cloud_cover",
            "wind_speed_10m",
            "wind_direction_10m",
            "precipitation_probability",
            "weather_code",
        ],
        **unit_q,
    }

    try:
        responses = client.weather_api(FORECAST_API_URL, params=params)
        resp = responses[0]
        hourly = resp.Hourly()
        utc_offset: int = int(resp.UtcOffsetSeconds())
        timestamps: List[str] = _build_series_timestamps(
            hourly.Time(), hourly.TimeEnd(), hourly.Interval(), utc_offset
        )

        temps = hourly.Variables(0).ValuesAsNumpy()
        feels = hourly.Variables(1).ValuesAsNumpy()
        clouds = hourly.Variables(2).ValuesAsNumpy()
        winds = hourly.Variables(3).ValuesAsNumpy()
        w_dirs = hourly.Variables(4).ValuesAsNumpy()
        pop = hourly.Variables(5).ValuesAsNumpy()
        codes = hourly.Variables(6).ValuesAsNumpy()

        # Start from the current local hour onward
        now_local = datetime.now(timezone(timedelta(seconds=utc_offset))).strftime("%Y-%m-%d %H:00")
        start_idx: int = 0
        for idx, ts in enumerate(timestamps):
            if ts >= now_local:
                start_idx = idx
                break

        entries: List[Dict[str, Any]] = []
        end_idx: int = min(len(timestamps), start_idx + clamped_hours)
        for i in range(start_idx, end_idx):
            entries.append({
                "time": timestamps[i],
                "temperature": _safe_round(temps[i]),
                "feels_like": _safe_round(feels[i]),
                "cloud_cover_percent": _safe_round(clouds[i], 0),
                "wind_speed": _safe_round(winds[i]),
                "wind_cardinal": _wind_cardinal(w_dirs[i]),
                "rain_probability_percent": _safe_round(pop[i], 0),
                "condition": _decode_wmo(codes[i]),
            })

        logger.info(f"[weather] Hourly forecast fetched for {_location_display(geo)} ({len(entries)} hours)")
        return {
            "status": "success",
            "location": _location_display(geo),
            "units": labels,
            "hours_returned": len(entries),
            "hourly": entries,
        }
    except Exception as exc:
        logger.error(f"[weather] get_hourly_forecast error: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed to fetch hourly forecast: {exc}"}


def get_daily_forecast(
    location: str = "",
    days: int = 7,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    units: str = "metric",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Fetches daily forecast (min/max temperatures, sunrise/sunset times, UV index max, precipitation)
    client, err = _get_openmeteo_client()
    if client is None:
        return {"status": "error", "message": err}

    geo, geo_err = _resolve_location(location, latitude, longitude)
    if geo is None:
        return {"status": "error", "message": geo_err}

    clamped_days: int = max(1, min(16, int(days or 7)))
    unit_q, labels = _unit_params(units)
    params: Dict[str, Any] = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "timezone": "auto",
        "forecast_days": clamped_days,
        "daily": [
            "weather_code",
            "temperature_2m_max",
            "temperature_2m_min",
            "sunrise",
            "sunset",
            "uv_index_max",
            "precipitation_sum",
            "precipitation_probability_max",
            "wind_speed_10m_max",
        ],
        **unit_q,
    }

    try:
        responses = client.weather_api(FORECAST_API_URL, params=params)
        resp = responses[0]
        daily = resp.Daily()
        utc_offset: int = int(resp.UtcOffsetSeconds())
        dates: List[str] = _build_series_timestamps(
            daily.Time(), daily.TimeEnd(), daily.Interval(), utc_offset
        )

        codes = daily.Variables(0).ValuesAsNumpy()
        t_max = daily.Variables(1).ValuesAsNumpy()
        t_min = daily.Variables(2).ValuesAsNumpy()
        sunrises = daily.Variables(3).ValuesInt64AsNumpy()
        sunsets = daily.Variables(4).ValuesInt64AsNumpy()
        uv_max = daily.Variables(5).ValuesAsNumpy()
        precip_sum = daily.Variables(6).ValuesAsNumpy()
        precip_prob = daily.Variables(7).ValuesAsNumpy()
        wind_max = daily.Variables(8).ValuesAsNumpy()

        entries: List[Dict[str, Any]] = []
        for i in range(min(len(dates), clamped_days)):
            entries.append({
                "date": dates[i],
                "condition": _decode_wmo(codes[i]),
                "temp_min": _safe_round(t_min[i]),
                "temp_max": _safe_round(t_max[i]),
                "sunrise": _format_epoch_iso(int(sunrises[i]), utc_offset),
                "sunset": _format_epoch_iso(int(sunsets[i]), utc_offset),
                "uv_index_max": _safe_round(uv_max[i], 1),
                "precipitation_sum": _safe_round(precip_sum[i], 2),
                "precipitation_probability_max_percent": _safe_round(precip_prob[i], 0),
                "wind_speed_max": _safe_round(wind_max[i], 1),
            })

        logger.info(f"[weather] Daily forecast fetched for {_location_display(geo)} ({len(entries)} days)")
        return {
            "status": "success",
            "location": _location_display(geo),
            "units": labels,
            "days_returned": len(entries),
            "daily": entries,
        }
    except Exception as exc:
        logger.error(f"[weather] get_daily_forecast error: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed to fetch daily forecast: {exc}"}


def get_rain_storm_tracking(
    location: str = "",
    hours: int = 24,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    units: str = "metric",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Tracks rain, showers, snowfall, precipitation probability, gusts, CAPE storm energy, and thunderstorm risk
    client, err = _get_openmeteo_client()
    if client is None:
        return {"status": "error", "message": err}

    geo, geo_err = _resolve_location(location, latitude, longitude)
    if geo is None:
        return {"status": "error", "message": geo_err}

    clamped_hours: int = max(1, min(72, int(hours or 24)))
    forecast_days: int = max(1, min(4, (clamped_hours // 24) + 2))
    unit_q, labels = _unit_params(units)
    params: Dict[str, Any] = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "timezone": "auto",
        "forecast_days": forecast_days,
        "current": ["precipitation", "rain", "showers", "weather_code", "wind_gusts_10m"],
        "hourly": [
            "precipitation_probability",
            "precipitation",
            "rain",
            "showers",
            "snowfall",
            "weather_code",
            "wind_gusts_10m",
            "cape",
        ],
        **unit_q,
    }

    try:
        responses = client.weather_api(FORECAST_API_URL, params=params)
        resp = responses[0]
        cur = resp.Current()
        hourly = resp.Hourly()
        utc_offset: int = int(resp.UtcOffsetSeconds())
        timestamps: List[str] = _build_series_timestamps(
            hourly.Time(), hourly.TimeEnd(), hourly.Interval(), utc_offset
        )

        cur_code: int = int(round(float(cur.Variables(3).Value())))
        current_rain: Dict[str, Any] = {
            "observed_at": _format_epoch_iso(cur.Time(), utc_offset),
            "condition": _decode_wmo(cur_code),
            "is_storm_active": cur_code in STORM_WMO_CODES,
            "precipitation": _safe_round(cur.Variables(0).Value(), 2),
            "rain": _safe_round(cur.Variables(1).Value(), 2),
            "showers": _safe_round(cur.Variables(2).Value(), 2),
            "wind_gusts": _safe_round(cur.Variables(4).Value(), 1),
        }

        pop = hourly.Variables(0).ValuesAsNumpy()
        precip = hourly.Variables(1).ValuesAsNumpy()
        rain = hourly.Variables(2).ValuesAsNumpy()
        showers = hourly.Variables(3).ValuesAsNumpy()
        snow = hourly.Variables(4).ValuesAsNumpy()
        codes = hourly.Variables(5).ValuesAsNumpy()
        gusts = hourly.Variables(6).ValuesAsNumpy()
        cape_vals = hourly.Variables(7).ValuesAsNumpy()

        now_local = datetime.now(timezone(timedelta(seconds=utc_offset))).strftime("%Y-%m-%d %H:00")
        start_idx: int = 0
        for idx, ts in enumerate(timestamps):
            if ts >= now_local:
                start_idx = idx
                break

        timeline: List[Dict[str, Any]] = []
        storm_alerts: List[Dict[str, Any]] = []
        peak_prob: float = 0.0
        total_precip: float = 0.0
        end_idx: int = min(len(timestamps), start_idx + clamped_hours)

        for i in range(start_idx, end_idx):
            w_code = int(round(float(codes[i])))
            p_prob = _safe_round(pop[i], 0) or 0.0
            p_amt = _safe_round(precip[i], 2) or 0.0
            cape_num = _safe_round(cape_vals[i], 0) or 0.0
            gust_num = _safe_round(gusts[i], 1) or 0.0
            peak_prob = max(peak_prob, p_prob)
            total_precip += p_amt

            is_storm = (w_code in STORM_WMO_CODES) or (cape_num >= 1000.0 and p_prob >= 40.0)
            row: Dict[str, Any] = {
                "time": timestamps[i],
                "condition": _decode_wmo(w_code),
                "rain_probability_percent": p_prob,
                "precipitation": p_amt,
                "rain": _safe_round(rain[i], 2),
                "showers": _safe_round(showers[i], 2),
                "snowfall_cm": _safe_round(snow[i], 2),
                "wind_gusts": gust_num,
                "cape_j_kg": cape_num,
                "storm_risk": is_storm,
            }
            timeline.append(row)
            if is_storm:
                storm_alerts.append({
                    "time": timestamps[i],
                    "condition": _decode_wmo(w_code),
                    "rain_probability_percent": p_prob,
                    "wind_gusts": gust_num,
                    "cape_j_kg": cape_num,
                })

        logger.info(
            f"[weather] Rain & storm tracking fetched for {_location_display(geo)}: "
            f"peak_prob={peak_prob}%, total_precip={total_precip:.2f}{labels['precip']}, alerts={len(storm_alerts)}"
        )
        return {
            "status": "success",
            "location": _location_display(geo),
            "units": labels,
            "current_rain_storm": current_rain,
            "summary": {
                "window_hours": len(timeline),
                "peak_rain_probability_percent": peak_prob,
                "total_expected_precipitation": round(total_precip, 2),
                "storm_alert_hours": len(storm_alerts),
            },
            "storm_alerts": storm_alerts,
            "hourly_tracking": timeline,
        }
    except Exception as exc:
        logger.error(f"[weather] get_rain_storm_tracking error: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed to fetch rain and storm tracking: {exc}"}


def get_air_quality(
    location: str = "",
    hours: int = 12,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    # Fetches Air Quality & Haze metrics (US AQI, European AQI, PM2.5, PM10, dust, CO, NO2, SO2, O3)
    client, err = _get_openmeteo_client()
    if client is None:
        return {"status": "error", "message": err}

    geo, geo_err = _resolve_location(location, latitude, longitude)
    if geo is None:
        return {"status": "error", "message": geo_err}

    clamped_hours: int = max(1, min(48, int(hours or 12)))
    params: Dict[str, Any] = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "timezone": "auto",
        "current": [
            "us_aqi",
            "european_aqi",
            "pm10",
            "pm2_5",
            "carbon_monoxide",
            "nitrogen_dioxide",
            "sulphur_dioxide",
            "ozone",
            "dust",
        ],
        "hourly": [
            "us_aqi",
            "pm2_5",
            "pm10",
            "dust",
        ],
    }

    try:
        responses = client.weather_api(AIR_QUALITY_API_URL, params=params)
        resp = responses[0]
        cur = resp.Current()
        hourly = resp.Hourly()
        utc_offset: int = int(resp.UtcOffsetSeconds())

        us_aqi = _safe_round(cur.Variables(0).Value(), 0)
        eu_aqi = _safe_round(cur.Variables(1).Value(), 0)
        pm10 = _safe_round(cur.Variables(2).Value(), 1)
        pm25 = _safe_round(cur.Variables(3).Value(), 1)
        co = _safe_round(cur.Variables(4).Value(), 1)
        no2 = _safe_round(cur.Variables(5).Value(), 1)
        so2 = _safe_round(cur.Variables(6).Value(), 1)
        o3 = _safe_round(cur.Variables(7).Value(), 1)
        dust = _safe_round(cur.Variables(8).Value(), 1)
        category, advisory = _classify_us_aqi(us_aqi)

        timestamps: List[str] = _build_series_timestamps(
            hourly.Time(), hourly.TimeEnd(), hourly.Interval(), utc_offset
        )
        h_aqi = hourly.Variables(0).ValuesAsNumpy()
        h_pm25 = hourly.Variables(1).ValuesAsNumpy()
        h_pm10 = hourly.Variables(2).ValuesAsNumpy()
        h_dust = hourly.Variables(3).ValuesAsNumpy()

        now_local = datetime.now(timezone(timedelta(seconds=utc_offset))).strftime("%Y-%m-%d %H:00")
        start_idx: int = 0
        for idx, ts in enumerate(timestamps):
            if ts >= now_local:
                start_idx = idx
                break

        hourly_aqi: List[Dict[str, Any]] = []
        for i in range(start_idx, min(len(timestamps), start_idx + clamped_hours)):
            hourly_aqi.append({
                "time": timestamps[i],
                "us_aqi": _safe_round(h_aqi[i], 0),
                "pm2_5_ug_m3": _safe_round(h_pm25[i], 1),
                "pm10_ug_m3": _safe_round(h_pm10[i], 1),
                "dust_ug_m3": _safe_round(h_dust[i], 1),
            })

        logger.info(
            f"[weather] Air quality fetched for {_location_display(geo)}: "
            f"US AQI={us_aqi} ({category}), PM2.5={pm25}"
        )
        return {
            "status": "success",
            "location": _location_display(geo),
            "observed_at": _format_epoch_iso(cur.Time(), utc_offset),
            "current_air_quality": {
                "us_aqi": us_aqi,
                "european_aqi": eu_aqi,
                "category": category,
                "haze_advisory": advisory,
                "pm2_5_ug_m3": pm25,
                "pm10_ug_m3": pm10,
                "dust_ug_m3": dust,
                "ozone_ug_m3": o3,
                "nitrogen_dioxide_ug_m3": no2,
                "sulphur_dioxide_ug_m3": so2,
                "carbon_monoxide_ug_m3": co,
            },
            "hourly_air_quality": hourly_aqi,
        }
    except Exception as exc:
        logger.error(f"[weather] get_air_quality error: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed to fetch air quality data: {exc}"}


def get_historical_weather(
    location: str = "",
    start_date: str = "",
    end_date: str = "",
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    units: str = "metric",
    **kwargs: Any,
) -> Dict[str, Any]:
    # Fetches historical archive daily weather data for a YYYY-MM-DD date range
    client, err = _get_openmeteo_client()
    if client is None:
        return {"status": "error", "message": err}

    geo, geo_err = _resolve_location(location, latitude, longitude)
    if geo is None:
        return {"status": "error", "message": geo_err}

    clean_start: str = str(start_date or "").strip()
    clean_end: str = str(end_date or clean_start).strip()
    if not clean_start:
        return {"status": "error", "message": "start_date (YYYY-MM-DD) is required for historical weather."}

    try:
        dt_s = datetime.strptime(clean_start, "%Y-%m-%d")
        dt_e = datetime.strptime(clean_end, "%Y-%m-%d")
        if dt_e < dt_s:
            clean_start, clean_end = clean_end, clean_start
    except ValueError:
        return {"status": "error", "message": "Dates must be formatted as YYYY-MM-DD."}

    unit_q, labels = _unit_params(units)
    params: Dict[str, Any] = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "start_date": clean_start,
        "end_date": clean_end,
        "timezone": "auto",
        "daily": [
            "weather_code",
            "temperature_2m_max",
            "temperature_2m_min",
            "temperature_2m_mean",
            "precipitation_sum",
            "rain_sum",
            "wind_speed_10m_max",
            "sunrise",
            "sunset",
        ],
        **unit_q,
    }

    try:
        responses = client.weather_api(ARCHIVE_API_URL, params=params)
        resp = responses[0]
        daily = resp.Daily()
        utc_offset: int = int(resp.UtcOffsetSeconds())
        dates: List[str] = _build_series_timestamps(
            daily.Time(), daily.TimeEnd(), daily.Interval(), utc_offset
        )

        codes = daily.Variables(0).ValuesAsNumpy()
        t_max = daily.Variables(1).ValuesAsNumpy()
        t_min = daily.Variables(2).ValuesAsNumpy()
        t_mean = daily.Variables(3).ValuesAsNumpy()
        precip = daily.Variables(4).ValuesAsNumpy()
        rain = daily.Variables(5).ValuesAsNumpy()
        wind_max = daily.Variables(6).ValuesAsNumpy()
        sunrises = daily.Variables(7).ValuesInt64AsNumpy()
        sunsets = daily.Variables(8).ValuesInt64AsNumpy()

        records: List[Dict[str, Any]] = []
        for i in range(len(dates)):
            records.append({
                "date": dates[i],
                "condition": _decode_wmo(codes[i]),
                "temp_min": _safe_round(t_min[i]),
                "temp_max": _safe_round(t_max[i]),
                "temp_mean": _safe_round(t_mean[i]),
                "precipitation_sum": _safe_round(precip[i], 2),
                "rain_sum": _safe_round(rain[i], 2),
                "wind_speed_max": _safe_round(wind_max[i], 1),
                "sunrise": _format_epoch_iso(int(sunrises[i]), utc_offset),
                "sunset": _format_epoch_iso(int(sunsets[i]), utc_offset),
            })

        logger.info(
            f"[weather] Historical weather fetched for {_location_display(geo)} "
            f"({clean_start} to {clean_end}, {len(records)} day(s))"
        )
        return {
            "status": "success",
            "location": _location_display(geo),
            "date_range": {"start_date": clean_start, "end_date": clean_end},
            "units": labels,
            "days_returned": len(records),
            "historical_daily": records,
        }
    except Exception as exc:
        logger.error(f"[weather] get_historical_weather error: {exc}", exc_info=True)
        return {"status": "error", "message": f"Failed to fetch historical weather: {exc}"}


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
