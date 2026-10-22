#!/usr/bin/env python3
"""Basel sunset cloud-colour suitability, v2.0.

Python 3.10+, standard library only (Windows may require ``pip install tzdata``).
Scores are uncalibrated engineering heuristics, never event probabilities.
See MODEL_SPEC below for the frozen, deliberately simple initial model.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scoring_profiles import compute_score, default_profile, profile_metadata, resolve_profile

ALGORITHM_VERSION = "2.0.0-frozen"
PROFILE_ALGORITHM_VERSION = "2.3.0-diy-profile-v1"
UTC = timezone.utc
BASEL_LAT, BASEL_LON = 47.5596, 7.5886
REQUIRED = ("cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "precipitation")
OPTIONAL = ("relative_humidity_2m", "visibility")
ENDPOINTS = {
    "forecast": "https://api.open-meteo.com/v1/forecast",
    "single-run": "https://single-runs-api.open-meteo.com/v1/forecast",
    "reconstruction": "https://archive-api.open-meteo.com/v1/archive",
}
DEFAULT_MODELS = ("icon_d2", "icon_eu", "meteoswiss_icon_ch2")
MODEL_SPEC = {
    "version": ALGORITHM_VERSION,
    "provenance": "Declared before evaluating the four user-nominated cases; no fit to those labels.",
    "score_kind": "heuristic_suitability_not_probability",
    "canvas": "Mean of center and 25 km toward/away/across solar azimuth; combined=1-(1-mid/100)*(1-high/100). Strength=min(1,combined/0.35)*(1-0.18*max(0,(combined-0.8)/0.2)); scattered low-cloud-only contribution at most 0.18.",
    "corridor": "Three rays sunset azimuth +/-15 degrees at40/100/180km. Point transmission=max(0.08,1-0.78*(low/100)^1.5-0.15*(mid/100)^1.5). Each ray geometric mean; average rays. Not radiative transfer or cloud optical depth.",
    "score": "100*canvas^0.70*corridor^0.80*(1-0.88*(local_low/100)^1.7)*exp(-0.7*precip_mm_per_hour)*transparency.",
    "transparency": "Visibility available:0.2+0.8*clip((visibility_m-1000)/19000)^0.35. Else RH proxy:0.92-0.25*clip((RH-90)/10)*clip((low-50)/50). Else0.90. Missing visibility is explicitly warned, not set to clear air.",
    "temporal": "Hourly fields linearly interpolated at sunset -30,-20,-10,0,+10,+20,+30 min; daily model score is median. Peak is descriptive only; interpolation adds no temporal information.",
    "minimum_coverage": "Center complete; >=3/5 canvas points; >=6/9 corridor points and >=2 points per ray; >=5/7 times. Partial usable spatial/temporal coverage caps daily score at60.",
    "ensemble": "Median of available model scores, with min/max and model count; neither model agreement nor scores are calibrated confidence/probability.",
    "thresholds": {"high_interest": 65, "possible": 45, "limited": 25, "case_hit": 45},
    "limitations": "No cloud optical depth, aerosol profile, satellite nowcast, terrain DEM or true photon ray tracing. Cloud-height categories are model-dependent. Sunset geometry assumes standard refraction and configurable flat horizon.",
}
FORMULA_SHA256 = hashlib.sha256(json.dumps(MODEL_SPEC, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


class DataError(Exception):
    """A model cannot support a reliable score with available fields."""


def local_zone():
    try:
        return ZoneInfo("Europe/Zurich")
    except ZoneInfoNotFoundError as exc:
        raise DataError("缺少时区资料；请运行 python -m pip install tzdata，然后重试。") from exc


def clip(value, lower=0.0, upper=1.0):
    return max(lower, min(upper, value))


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def solar_position(moment: datetime, latitude: float, longitude: float):
    """NOAA-style geometric solar elevation and north-clockwise azimuth (degrees).

    Uses Julian-century solar ephemeris, no atmospheric refraction in elevation.
    Standard sunrise/sunset refraction+disc radius is handled by sunset_time.
    """
    if moment.tzinfo is None:
        raise ValueError("solar_position requires an aware datetime")
    moment = moment.astimezone(UTC)
    jd = moment.timestamp() / 86400.0 + 2440587.5
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    m = math.radians(357.52911 + t * (35999.05029 - 0.0001537 * t))
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    c = ((1.914602 - t * (0.004817 + 0.000014 * t)) * math.sin(m)
         + (0.019993 - 0.000101 * t) * math.sin(2 * m) + 0.000289 * math.sin(3 * m))
    omega = math.radians(125.04 - 1934.136 * t)
    lam = math.radians(l0 + c - 0.00569 - 0.00478 * math.sin(omega))
    epsilon = math.radians(23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - 0.001813 * t))) / 60) / 60 + 0.00256 * math.cos(omega))
    decl = math.asin(math.sin(epsilon) * math.sin(lam))
    y = math.tan(epsilon / 2) ** 2
    lr = math.radians(l0)
    eq = 4 * math.degrees(y * math.sin(2 * lr) - 2 * e * math.sin(m)
                           + 4 * e * y * math.sin(m) * math.cos(2 * lr)
                           - 0.5 * y * y * math.sin(4 * lr) - 1.25 * e * e * math.sin(2 * m))
    minutes = moment.hour * 60 + moment.minute + moment.second / 60 + moment.microsecond / 60000000
    ha = math.radians(((minutes + eq + 4 * longitude) % 1440) / 4 - 180)
    lat = math.radians(latitude)
    elevation = math.degrees(math.asin(clip(math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(ha), -1, 1)))
    azimuth = (math.degrees(math.atan2(math.sin(ha), math.cos(ha) * math.sin(lat) - math.tan(decl) * math.cos(lat))) + 180) % 360
    return elevation, azimuth


def sunset_time(day: date, latitude=BASEL_LAT, longitude=BASEL_LON, horizon_deg=0.0):
    """Find descending crossing of sun-centre elevation horizon-0.833 degrees."""
    tz = local_zone()
    start = datetime.combine(day, dtime(12), tzinfo=tz).astimezone(UTC)
    target = horizon_deg - 0.833
    previous = start
    prev_elev = solar_position(previous, latitude, longitude)[0]
    for hour in range(1, 19):
        current = start + timedelta(hours=hour)
        elev = solar_position(current, latitude, longitude)[0]
        if prev_elev > target >= elev:
            left, right = previous, current
            for _ in range(30):
                mid = left + (right - left) / 2
                if solar_position(mid, latitude, longitude)[0] > target:
                    left = mid
                else:
                    right = mid
            return (left + (right - left) / 2).astimezone(tz)
        previous, prev_elev = current, elev
    raise DataError("该地点/日期没有可用的傍晚日落时刻。")


def destination(latitude, longitude, bearing_deg, distance_km):
    """Spherical great-circle destination."""
    lat, lon, bearing = map(math.radians, (latitude, longitude, bearing_deg))
    angle = distance_km / 6371.0088
    lat2 = math.asin(math.sin(lat) * math.cos(angle) + math.cos(lat) * math.sin(angle) * math.cos(bearing))
    lon2 = lon + math.atan2(math.sin(bearing) * math.sin(angle) * math.cos(lat), math.cos(angle) - math.sin(lat) * math.sin(lat2))
    return round(math.degrees(lat2), 5), round((math.degrees(lon2) + 540) % 360 - 180, 5)


def sample_points(latitude, longitude, azimuth):
    points = [{"name": "center", "role": "canvas", "latitude": latitude, "longitude": longitude, "distance_km": 0}]
    for name, offset in (("sunward25", 0), ("antisun25", 180), ("cross_left25", -90), ("cross_right25", 90)):
        lat, lon = destination(latitude, longitude, azimuth + offset, 25)
        points.append({"name": name, "role": "canvas", "latitude": lat, "longitude": lon, "distance_km": 25})
    for ray, offset in enumerate((-15, 0, 15)):
        for distance in (40, 100, 180):
            lat, lon = destination(latitude, longitude, azimuth + offset, distance)
            points.append({"name": f"ray{ray}_{distance}", "role": "corridor", "ray": ray, "latitude": lat, "longitude": lon, "distance_km": distance, "bearing_deg": round((azimuth + offset) % 360, 3)})
    return points


class WeatherClient:
    """Small audited JSON cache. Offline mode never substitutes synthetic data."""
    def __init__(self, cache_dir, offline=False, refresh=False, timeout=30):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.offline, self.refresh, self.timeout = offline, refresh, timeout

    def get(self, endpoint, params):
        url = endpoint + "?" + urllib.parse.urlencode(sorted(params.items()))
        digest = hashlib.sha256(url.encode()).hexdigest()
        path = self.cache_dir / (digest + ".json")
        if path.exists() and not self.refresh:
            cached = json.loads(path.read_text(encoding="utf-8"))
            cache_age = max(0, (datetime.now(UTC) - parse_utc(cached["retrieved_at_utc"])).total_seconds())
            stale_live_cache = endpoint == ENDPOINTS["forecast"] and cache_age > 3600
            if not stale_live_cache or self.offline:
                return cached["payload"], {"url": url, "cache_file": str(path), "retrieved_at_utc": cached["retrieved_at_utc"], "from_cache": True, "stale_live_cache": stale_live_cache, "cache_age_seconds": round(cache_age)}
        if self.offline:
            raise DataError(f"离线缓存缺失：{digest[:12]}（请先联网运行同一命令）")
        last_error = None
        for attempt in range(3):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "BaselSunset/2.0 (personal non-commercial weather research)", "Accept": "application/json"})
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.load(response)
                if isinstance(payload, dict) and payload.get("error"):
                    raise DataError(str(payload.get("reason", payload)))
                stamp = datetime.now(UTC).isoformat()
                cache = {"url": url, "retrieved_at_utc": stamp, "payload": payload}
                temporary = path.with_suffix(".tmp")
                temporary.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                temporary.replace(path)
                return payload, {"url": url, "cache_file": str(path), "retrieved_at_utc": stamp, "from_cache": False, "stale_live_cache": False, "cache_age_seconds": 0}
            except urllib.error.HTTPError as exc:
                body = exc.read(1200).decode("utf-8", errors="replace")
                last_error = DataError(f"HTTP {exc.code}: {body}")
                if exc.code not in (429, 500, 502, 503, 504):
                    raise last_error from exc
            except (OSError, ValueError) as exc:
                last_error = DataError(f"{type(exc).__name__}: {exc}")
            if attempt < 2:
                time.sleep(3 + attempt * 4)
        raise last_error or DataError("无法获取天气数据。")


def parse_utc(value):
    if finite(value):
        return datetime.fromtimestamp(value, UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def interpolate_hourly(location, moment):
    """Only interpolate between adjacent available hourly values, never extrapolate."""
    hourly = location.get("hourly") or {}
    if not isinstance(hourly, dict):
        return None
    times = [parse_utc(t) for t in (hourly.get("time") or [])]
    moment = moment.astimezone(UTC)
    if not times or moment < times[0] or moment > times[-1]:
        return None
    upper = next((i for i, t in enumerate(times) if t >= moment), len(times) - 1)
    lower = upper if times[upper] == moment else upper - 1
    gap = (times[upper] - times[lower]).total_seconds()
    if gap > 3700:
        return None
    fraction = (moment - times[lower]).total_seconds() / gap if gap else 0
    result = {}
    for key in REQUIRED + OPTIONAL:
        values = hourly.get(key) or []
        if len(values) <= upper or not finite(values[lower]) or not finite(values[upper]):
            result[key] = None
            continue
        value = values[lower] + fraction * (values[upper] - values[lower])
        if key.startswith("cloud_cover") or key == "relative_humidity_2m":
            result[key] = value if 0 <= value <= 100 else None
        else:
            result[key] = value if value >= 0 else None
    if any(result[key] is None for key in REQUIRED):
        return None
    return result


def point_transmission(row):
    return max(0.08, 1 - 0.78 * (row["cloud_cover_low"] / 100) ** 1.5 - 0.15 * (row["cloud_cover_mid"] / 100) ** 1.5)


def canvas_strength(row):
    combined = 1 - (1 - row["cloud_cover_mid"] / 100) * (1 - row["cloud_cover_high"] / 100)
    strength = min(1, combined / 0.35) * (1 - 0.18 * max(0, (combined - 0.8) / 0.2))
    # Low clouds sometimes colour, but a low-only sky does not imply ideal conditions.
    low = row["cloud_cover_low"] / 100
    return max(strength, 0.72 * low * (1 - low))


def score_snapshot(points, locations, moment, profile=None):
    profile = resolve_profile(profile)
    rows = [interpolate_hourly(location, moment) for location in locations]
    if rows[0] is None:
        raise DataError("中心点在日落窗口缺少必要云层/降水资料。")
    canvas_rows = [row for point, row in zip(points, rows) if point["role"] == "canvas" and row is not None]
    ray_rows = [[row for point, row in zip(points, rows) if point.get("ray") == ray and row is not None] for ray in range(3)]
    corridor_count = sum(map(len, ray_rows))
    if len(canvas_rows) < 3 or corridor_count < 6 or any(len(ray) < 2 for ray in ray_rows):
        raise DataError(f"空间资料不足：canvas={len(canvas_rows)}/5, corridor={corridor_count}/9。")
    canvas = statistics.mean(canvas_strength(row) for row in canvas_rows)
    rays = [math.exp(statistics.mean(math.log(point_transmission(row)) for row in ray)) for ray in ray_rows]
    corridor = statistics.mean(rays)
    center = rows[0]
    view = 1 - 0.88 * (center["cloud_cover_low"] / 100) ** 1.7
    rain = math.exp(-0.7 * center["precipitation"])
    if center["visibility"] is not None:
        transparency = 0.2 + 0.8 * clip((center["visibility"] - 1000) / 19000) ** 0.35
        transparency_source = "visibility"
    elif center["relative_humidity_2m"] is not None:
        transparency = 0.92 - 0.25 * clip((center["relative_humidity_2m"] - 90) / 10) * clip((center["cloud_cover_low"] - 50) / 50)
        transparency_source = "humidity_lowcloud_proxy_missing_visibility"
    else:
        transparency, transparency_source = 0.90, "unknown_neutral_discount"
    score = compute_score({"canvas": canvas, "light_corridor": corridor, "local_view": view, "precipitation_factor": rain, "transparency": transparency}, profile)
    return {
        **profile_metadata(FORMULA_SHA256, profile),
        "time_utc": moment.astimezone(UTC).isoformat(),
        "time_local": moment.astimezone(local_zone()).isoformat(),
        "score": round(clip(score, 0, 100), 3),
        "components": {"canvas": round(canvas, 5), "light_corridor": round(corridor, 5), "local_view": round(view, 5), "precipitation_factor": round(rain, 5), "transparency": round(transparency, 5), "transparency_source": transparency_source},
        "center_weather": {key: round(value, 3) if value is not None else None for key, value in center.items()},
        "spatial_coverage": {"canvas": len(canvas_rows), "corridor": corridor_count, "ray_counts": list(map(len, ray_rows))},
        "spatial_weather": [{"point": point["name"], "weather": ({key: round(value, 3) if value is not None else None for key, value in row.items()} if row is not None else None)} for point, row in zip(points, rows)],
    }


def score_label(score):
    if score is None:
        return "资料不足"
    return "值得重点关注" if score >= 65 else "有机会，临近日落复查" if score >= 45 else "条件有限" if score >= 25 else "条件较弱"


def _attach_twilight_analysis(result, day, latitude, longitude, horizon_deg, points, locations, profile, sunset):
    """An independent diagnostic must never erase a valid baseline score."""
    try:
        from twilight_timing import build_twilight_analysis
        analysis = build_twilight_analysis(day, latitude, longitude, horizon_deg=horizon_deg,
                                           points=points, locations=locations, profile=profile, sunset=sunset)
        analysis["source_metadata"] = {
            "source": result.get("source"), "model": result.get("model"),
            "run_initialization_utc": result.get("run_initialization_utc"),
            "estimated_available_utc": result.get("estimated_available_utc"),
            "decision_local": result.get("decision_local"),
            "weather_retrieved_at_utc": (result.get("provenance") or {}).get("retrieved_at_utc"),
            "weather_provenance": dict(result.get("provenance") or {}),
            "analysis_generated_at_utc": datetime.now(UTC).isoformat(),
            "note": "天气取回、模式初始化与本分析生成时刻各自保留，不能互相替代为真实预报发布时间。",
        }
        result["twilight_analysis"] = analysis
    except Exception as exc:
        result["twilight_analysis"] = {
            "schema_version": 1, "analysis_version": "2.4.0-conditional-geometry-v1",
            "analysis_kind": "conditional_solar_geometry_not_color_prediction",
            "date": day.isoformat(), "status": "analysis_error",
            "baseline_score_preserved": True, "error": f"{type(exc).__name__}: {exc}",
            "warnings": ["独立时段分析失败；已有天气评分及原始七个采样时刻均保留。"],
        }
    return result


def run_model(day, model, source, sunset, points, client, run_hour=0, run_day_offset=0, decision_hour=12, profile=None, horizon_deg=0):
    profile = resolve_profile(profile)
    result = {"model": model, "source": source, "status": "error", "score": None, "warnings": [], **profile_metadata(FORMULA_SHA256, profile)}
    locations = None
    latitude, longitude = points[0]["latitude"], points[0]["longitude"]
    params = {
        "latitude": ",".join(str(point["latitude"]) for point in points),
        "longitude": ",".join(str(point["longitude"]) for point in points),
        "hourly": ",".join(REQUIRED + (("relative_humidity_2m",) if source == "reconstruction" else OPTIONAL)), "models": model, "timezone": "UTC",
        "start_date": day.isoformat(), "end_date": day.isoformat(),
    }
    if source == "single-run":
        # The live Single Runs service rejects start_date/end_date despite the
        # broad shared-parameter wording in its documentation. Request enough
        # of the run horizon, then select the target sunset locally.
        params.pop("start_date")
        params.pop("end_date")
        params["forecast_days"] = max(2, 2 - run_day_offset)
        init = datetime.combine(day + timedelta(days=run_day_offset), dtime(run_hour), tzinfo=UTC)
        estimated_available = init + timedelta(hours=6)
        decision = datetime.combine(day, dtime(decision_hour), tzinfo=local_zone())
        result.update({"run_initialization_utc": init.isoformat(), "availability_assumption_hours": 6, "estimated_available_utc": estimated_available.isoformat(), "decision_local": decision.isoformat(), "lead_hours_at_sunset": round((sunset.astimezone(UTC) - init).total_seconds() / 3600, 3)})
        if estimated_available > decision.astimezone(UTC):
            result["error"] = "所选 run 按保守6小时发布延迟，在模拟决策时刻尚不可用。"
            return _attach_twilight_analysis(result, day, latitude, longitude, horizon_deg, points, locations, profile, sunset)
        if decision >= sunset:
            result["error"] = "模拟决策时刻必须早于日落。"
            return _attach_twilight_analysis(result, day, latitude, longitude, horizon_deg, points, locations, profile, sunset)
        params["run"] = init.strftime("%Y-%m-%dT%H:%M")
    try:
        payload, provenance = client.get(ENDPOINTS[source], params)
        locations = payload if isinstance(payload, list) else [payload]
        if len(locations) != len(points):
            raise DataError(f"空间返回数量不符：{len(locations)}，预期{len(points)}。")
        if any(not isinstance(location, dict) or location.get("error") for location in locations):
            raise DataError("部分空间地点返回 API 错误。")
        result["provenance"] = provenance
        if provenance.get("stale_live_cache"):
            result["warnings"].append("离线使用了超过1小时的实时预报缓存；此结果不代表最新预报。")
        result["grid_points"] = [{**point, "grid_latitude": location.get("latitude"), "grid_longitude": location.get("longitude"), "grid_elevation_m": location.get("elevation")} for point, location in zip(points, locations)]
        timeline, failed_times = [], []
        for minute in range(-30, 31, 10):
            moment = sunset + timedelta(minutes=minute)
            try:
                timeline.append(score_snapshot(points, locations, moment, profile=profile))
            except DataError as exc:
                failed_times.append({"time_local": moment.isoformat(), "error": str(exc)})
        if len(timeline) < 5:
            raise DataError(f"日落窗口只有{len(timeline)}/7个有效时刻，至少需要5个。 {failed_times[:1]}")
        daily_score = statistics.median(item["score"] for item in timeline)
        partial = len(timeline) < 7 or any(item["spatial_coverage"]["canvas"] < 5 or item["spatial_coverage"]["corridor"] < 9 for item in timeline)
        if partial:
            daily_score = min(daily_score, 60)
            result["warnings"].append("部分空间/时间资料缺失，已将该模型指数上限设为60。")
        if any(item["components"]["transparency_source"] != "visibility" for item in timeline):
            result["warnings"].append("能见度缺失：使用湿度与低云代理或未知折扣；透明度未被直接验证。")
        peak = max(timeline, key=lambda item: item["score"])
        component_keys = ("canvas", "light_corridor", "local_view", "precipitation_factor", "transparency")
        result.update({"status": "partial" if partial else "ok", "score": round(daily_score, 1), "label": score_label(daily_score), "peak_score": peak["score"], "peak_time_local": peak["time_local"], "components": {key: round(statistics.median(item["components"][key] for item in timeline), 5) for key in component_keys}, "timeline": timeline, "failed_times": failed_times})
    except (DataError, ValueError, KeyError, TypeError) as exc:
        result["error"] = str(exc)
    return _attach_twilight_analysis(result, day, latitude, longitude, horizon_deg, points, locations, profile, sunset)


def run_date(day, *, source="forecast", models=None, latitude=BASEL_LAT, longitude=BASEL_LON, horizon_deg=0, client=None, cache_dir="weather_cache", offline=False, refresh=False, run_hour=0, run_day_offset=0, decision_hour=12, profile=None, profile_file=None):
    profile = resolve_profile(profile, profile_file)
    client = client or WeatherClient(cache_dir, offline, refresh)
    models = list(models or (("ecmwf_ifs",) if source == "reconstruction" else DEFAULT_MODELS))
    sunset = sunset_time(day, latitude, longitude, horizon_deg)
    azimuth = solar_position(sunset, latitude, longitude)[1]
    points = sample_points(latitude, longitude, azimuth)
    # Open-Meteo archive concurrency limits are strict. Fetch models in order;
    # callers should likewise avoid launching multiple dates simultaneously.
    with ThreadPoolExecutor(max_workers=1) as executor:
        futures = [executor.submit(run_model, day, model, source, sunset, points, client, run_hour, run_day_offset, decision_hour, profile, horizon_deg) for model in models]
        model_results = [future.result() for future in futures]
    successful = [item for item in model_results if item["score"] is not None]
    scores = [item["score"] for item in successful]
    score = round(statistics.median(scores), 1) if scores else None
    now_local = datetime.now(local_zone())
    forecast_timing = ("not_applicable" if source != "forecast" else "prospective" if now_local < sunset - timedelta(minutes=30) else "observation_window_in_progress" if now_local <= sunset + timedelta(minutes=30) else "window_ended_latest_model_retrospective")
    warnings = ["0–100为未校准的观赏条件指数，不是晚霞概率。", "小时资料的10分钟插值不等于10分钟预报。", "未计算云光学厚度、卫星实况与真实地形遮光；请在日落前查看西侧天空。"]
    if not profile["uses_default_formula"]:
        warnings.append("当前为DIY评分方案：占比表示乘法指数的相对重要性，不是加分占比或晚霞概率；没有重新验证或校准。")
    if forecast_timing == "window_ended_latest_model_retrospective":
        warnings.append("日落观察窗口已经结束：当前模型结果只供回顾，不能记为事前预报。")
    elif forecast_timing == "observation_window_in_progress":
        warnings.append("已进入日落观察窗口：此结果属于临近日落实时判断。")
    if source == "single-run":
        warnings.append("固定初始化时刻的历史预报回测；6小时发布时间延迟为保守假设，非已核实的逐次发布时间。")
    elif source == "reconstruction":
        warnings.append("再分析/分析天气重建，不能当作当时提前发布的预测。")
    if len(successful) < len(models):
        warnings.append(f"只有{len(successful)}/{len(models)}个模型成功；缺失模型未被补成晴天或低分。")
    if len(successful) == 1:
        warnings.append("仅一个有效模型，无法评估跨模型分歧。")
    if len(scores) > 1 and max(scores) - min(scores) >= 20:
        warnings.append("模型分歧较大，建议临近日落复查。")
    warnings.extend(dict.fromkeys(warning for item in successful for warning in item.get("warnings", [])))
    result = {"date": day.isoformat(), "source": source, "forecast_timing": forecast_timing, "algorithm_version": ALGORITHM_VERSION if profile["uses_default_formula"] else PROFILE_ALGORITHM_VERSION, "base_algorithm_version": ALGORITHM_VERSION, **profile_metadata(FORMULA_SHA256, profile), "score_kind": "heuristic_suitability_not_probability", "status": "ok" if successful and len(successful) == len(models) and all(item["status"] == "ok" for item in successful) else "partial" if successful else "error", "latitude": latitude, "longitude": longitude, "horizon_deg": horizon_deg, "sunset_local": sunset.isoformat(), "sunset_azimuth_deg": round(azimuth, 2), "suggested_observation_start_local": (sunset - timedelta(minutes=30)).isoformat(), "suggested_observation_end_local": (sunset + timedelta(minutes=30)).isoformat(), "score": score, "label": score_label(score), "model_min": min(scores) if scores else None, "model_max": max(scores) if scores else None, "models_successful": len(successful), "models_requested": len(models), "models": model_results, "warnings": warnings}
    _attach_twilight_analysis(result, day, latitude, longitude, horizon_deg, points, None, profile, sunset)
    result["twilight_analysis"]["model_weather_curve_models"] = [model["model"] for model in model_results if (model.get("twilight_analysis") or {}).get("weather_data", {}).get("available")]
    result["twilight_analysis"]["model_weather_curves_location"] = "models[].twilight_analysis.timeline"
    return result


def read_labels(path):
    if not path:
        return {}
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        records = list(csv.DictReader(stream))
    labels = {}
    for row in records:
        day = date.fromisoformat(row["date"]).isoformat()
        quality = row.get("quality", "").strip()
        positive = row.get("positive", "").strip()
        if quality:
            value = int(quality)
            if value not in (0, 1, 2, 3):
                raise ValueError(f"quality必须为0–3：{day}")
            positive_value = value > 0
        elif positive in ("0", "1"):
            value, positive_value = None, positive == "1"
        else:
            value, positive_value = None, None
        labels[day] = {"quality": value, "positive": positive_value, "source": row.get("source", ""), "notes": row.get("notes", "")}
    return labels


def evaluate(results, labels, threshold=45):
    evaluated, unavailable = [], []
    for result in results:
        label = labels.get(result["date"])
        if label is None or label["positive"] is None:
            continue
        if result["score"] is None:
            unavailable.append(result["date"])
            continue
        predicted = result["score"] >= threshold
        evaluated.append({"date": result["date"], "positive": label["positive"], "quality": label["quality"], "score": result["score"], "predicted_positive": predicted, "source": label["source"]})
    positives = [row for row in evaluated if row["positive"]]
    negatives = [row for row in evaluated if not row["positive"]]
    tp = sum(row["predicted_positive"] for row in positives)
    fp = sum(row["predicted_positive"] for row in negatives)
    return {"threshold": threshold, "labeled_evaluated": len(evaluated), "labeled_unavailable": unavailable, "positive_cases": len(positives), "positive_cases_flagged": tp, "negative_cases": len(negatives), "false_positives": fp if negatives else None, "accuracy": ((tp + len(negatives) - fp) / len(evaluated)) if positives and negatives else None, "note": "仅正例只能报告案例捕捉数，不能估计总体准确率/误报率。未标注日期不当作负例。此初始模型无独立校准；挑选的四天为开发案例。", "cases": evaluated}


def write_outputs(results, output, labels=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    labels = labels or {}
    for result in results:
        if result["date"] in labels:
            result["observation_label"] = labels[result["date"]]
        (output / (result["date"] + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    profiles = list({resolve_profile(result.get("scoring_profile"))["profile_sha256"]: resolve_profile(result.get("scoring_profile")) for result in results}.values()) or [default_profile()]
    hashes = list(dict.fromkeys(result.get("formula_sha256", FORMULA_SHA256) for result in results)) or [FORMULA_SHA256]
    customized = any(not profile["uses_default_formula"] for profile in profiles)
    effective_spec = MODEL_SPEC if not customized else {"base_default_model_spec_ref": "base_default_model_spec", "base_formula_sha256": FORMULA_SHA256, "score": "100 * product(factor_i ** exponent_i); exponent_i=4.5*weight_pct_i/100", "scoring_profiles": profiles, "quality_gates": "Original required-data gates, spatial/time completeness checks and partial-data score cap60 remain unchanged."}
    summary = {"schema_version": 1, "algorithm_version": ALGORITHM_VERSION if not customized else PROFILE_ALGORITHM_VERSION, "base_algorithm_version": ALGORITHM_VERSION, "formula_sha256": hashes[0] if len(hashes) == 1 else None, "formula_sha256s": hashes, "base_formula_sha256": FORMULA_SHA256, "scoring_profile": profiles[0] if len(profiles) == 1 else None, "scoring_profiles": profiles, "score_kind": "heuristic_suitability_not_probability", "generated_at_utc": datetime.now(UTC).isoformat(), "model_spec": effective_spec, "base_default_model_spec": MODEL_SPEC, "results": results, "evaluation": evaluate(results, labels)}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    columns = ("date", "source", "status", "score", "label", "model_min", "model_max", "models_successful", "sunset_local", "sunset_azimuth_deg", "positive_label", "quality_label", "hit_at_45", "warnings")
    with (output / "summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for result in results:
            row = {key: result.get(key, "") for key in columns}
            observation = labels.get(result["date"], {})
            row.update({"positive_label": observation.get("positive", ""), "quality_label": observation.get("quality", ""), "hit_at_45": (result["score"] >= 45) if result["score"] is not None and observation.get("positive") is True else "", "warnings": " | ".join(result["warnings"])})
            writer.writerow(row)
    return summary


def make_parser():
    parser = argparse.ArgumentParser(description="巴塞尔晚霞观赏条件指数（不是概率）；预测和固定run历史回测。")
    sub = parser.add_subparsers(dest="command")
    for command in ("predict", "backtest"):
        p = sub.add_parser(command)
        p.add_argument("--date", type=date.fromisoformat, help="单日YYYY-MM-DD；predict默认苏黎世今天")
        p.add_argument("--dates", help="逗号分隔YYYY-MM-DD")
        p.add_argument("--start", type=date.fromisoformat)
        p.add_argument("--end", type=date.fromisoformat)
        p.add_argument("--models", help="逗号分隔Open-Meteo模型名；重建默认ecmwf_ifs")
        p.add_argument("--source", choices=tuple(ENDPOINTS), default="forecast" if command == "predict" else "single-run")
        p.add_argument("--run-hour", type=int, choices=range(24), default=0, help="UTC初始化小时")
        p.add_argument("--run-day-offset", type=int, default=0, help="相对于日落日的初始化日期偏移；前一天=-1")
        p.add_argument("--decision-hour", type=int, choices=range(24), default=12, help="模拟决策小时（Europe/Zurich）")
        p.add_argument("--latitude", type=float, default=BASEL_LAT)
        p.add_argument("--longitude", type=float, default=BASEL_LON)
        p.add_argument("--horizon-deg", type=float, default=0, help="可见地平线仰角敏感性，不替代DEM遮光计算")
        p.add_argument("--labels", help="人工观察CSV：date,quality或positive,source,notes")
        p.add_argument("--profile-file", help="已保存的评分方案JSON；默认使用原始推荐公式。")
        p.add_argument("--output", default="results")
        p.add_argument("--cache-dir", default="weather_cache")
        p.add_argument("--offline", action="store_true")
        p.add_argument("--refresh", action="store_true")
        p.add_argument("--timeout", type=float, default=30)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["predict"]
    parser = make_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        if args.offline and args.refresh:
            raise ValueError("--offline与--refresh不能同时使用。")
        if not -89 < args.latitude < 89 or not -180 <= args.longitude <= 180:
            raise ValueError("经纬度超出支持范围。")
        if not -5 <= args.horizon_deg <= 20:
            raise ValueError("--horizon-deg请在-5至20之间。")
        if args.timeout <= 0:
            raise ValueError("--timeout必须大于0。")
        if args.dates:
            days = [date.fromisoformat(value.strip()) for value in args.dates.split(",") if value.strip()]
        elif args.start or args.end:
            if args.start is None or args.end is None or args.end < args.start:
                raise ValueError("日期范围需要有效的--start和--end。")
            if (args.end - args.start).days > 366:
                raise ValueError("单次最多367天，请分批运行以尊重免费API额度。")
            days = [args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1)]
        elif args.date:
            days = [args.date]
        elif args.command == "predict":
            days = [datetime.now(local_zone()).date()]
        else:
            raise ValueError("backtest需要--dates、--date或--start/--end。")
        if not days:
            raise ValueError("没有选择日期。")
        days = list(dict.fromkeys(days))
        if args.source == "forecast" and any(day < datetime.now(local_zone()).date() for day in days):
            raise ValueError("过去日期请使用backtest --source single-run或reconstruction；不混用实时预报与历史资料。")
        model_names = list(dict.fromkeys(value.strip() for value in args.models.split(",") if value.strip())) if args.models else None
        if model_names == []:
            raise ValueError("--models不能为空。")
        if args.source == "reconstruction" and model_names and any(model not in ("era5", "era5_land", "era5_seamless", "ecmwf_ifs") for model in model_names):
            raise ValueError("reconstruction使用Archive API；请选择ecmwf_ifs或era5（部分产品没有全部云层，届时会放弃评分）。")
        profile = resolve_profile(profile_file=args.profile_file)
        labels = read_labels(args.labels)
        client = WeatherClient(args.cache_dir, args.offline, args.refresh, args.timeout)
        results = []
        print(f"Basel Sunset {ALGORITHM_VERSION} | 指数≠概率 | {args.source} | 评分方案：{profile['name']}", flush=True)
        for day in days:
            print(f"正在读取 {day} …", flush=True)
            result = run_date(day, source=args.source, models=model_names, latitude=args.latitude, longitude=args.longitude, horizon_deg=args.horizon_deg, client=client, run_hour=args.run_hour, run_day_offset=args.run_day_offset, decision_hour=args.decision_hour, profile=profile)
            results.append(result)
            print(f"{day}: {result['score'] if result['score'] is not None else 'NA'}/100 | {result['label']} | 日落 {result['sunset_local']} | 模型{result['models_successful']}/{result['models_requested']}", flush=True)
            for model in result["models"]:
                if model["score"] is None:
                    print(f"  {model['model']}: 无可用评分：{model.get('error','未知错误')}", flush=True)
                else:
                    print(f"  {model['model']}: {model['score']:.1f}/100", flush=True)
            for warning in result["warnings"]:
                if any(word in warning for word in ("模型分歧", "只有", "仅一个", "缺失", "缓存", "已结束", "进行中")):
                    print(f"  提示：{warning}", flush=True)
            # Keep completed dates recoverable if later network requests are interrupted.
            write_outputs(results, args.output, labels)
        summary = write_outputs(results, args.output, labels)
        if labels:
            evaluation = summary["evaluation"]
            print(f"已标注正例捕捉：{evaluation['positive_cases_flagged']}/{evaluation['positive_cases']}（阈值45）；负例数：{evaluation['negative_cases']}。", flush=True)
            print(evaluation["note"], flush=True)
        print(f"结果：{Path(args.output).resolve() / 'summary.json'}", flush=True)
        return 0 if any(result["score"] is not None for result in results) else 2
    except (ValueError, OSError, DataError) as exc:
        print(f"错误：{exc}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
