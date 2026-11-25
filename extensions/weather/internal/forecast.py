from __future__ import annotations
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.logger import logger
from extensions.weather.internal.client import _get_openmeteo_client
from extensions.weather.internal.constants import (
    FORECAST_API_URL,
    STORM_WMO_CODES,
    _build_series_timestamps,
    _decode_wmo,
    _format_epoch_iso,
    _location_display,
    _safe_round,
    _unit_params,
    _wind_cardinal,
)
from extensions.weather.internal.geocoding import _resolve_location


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
        logger.info(
            f"[weather] Current weather fetched for {result['location']}: {temp}{labels['temp']} ({_decode_wmo(w_code)})"
        )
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
