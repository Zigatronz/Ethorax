from __future__ import annotations
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.logger import logger
from extensions.weather.internal.client import _get_openmeteo_client
from extensions.weather.internal.constants import (
    AIR_QUALITY_API_URL,
    ARCHIVE_API_URL,
    _build_series_timestamps,
    _classify_us_aqi,
    _decode_wmo,
    _format_epoch_iso,
    _location_display,
    _safe_round,
    _unit_params,
)
from extensions.weather.internal.geocoding import _resolve_location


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
