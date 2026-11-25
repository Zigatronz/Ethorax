from __future__ import annotations
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.extension_manager import get_userdata_path
from core.logger import logger
from extensions.weather.internal.constants import GEOCODING_API_URL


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


def _get_geocode_memory_path() -> Path:
    # Returns persistent address -> coordinate memory file inside userdata/extensions/weather/
    return get_userdata_path("weather") / "geocode_memory.json"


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
    logger.debug(
        f"[weather] Stored coordinate memory entry for '{clean_loc}' -> ({resolved['latitude']}, {resolved['longitude']})"
    )

    resolved["from_memory"] = False
    resolved["from_settings_address"] = used_settings_address
    return resolved, ""
