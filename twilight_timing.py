"""Independent solar-phase and conditional cloud-illumination diagnostics.

This module does not change the frozen sunset suitability index. Its viewing
bands are editorial descriptions, not measured colour-change boundaries. Cloud
heights are explicit sensitivity scenarios, not heights inferred from low/mid/
high cloud-cover percentages. No colour, beauty peak or probability is predicted.
"""
from __future__ import annotations

import math
import statistics
from datetime import date, datetime, time, timedelta, timezone

ANALYSIS_VERSION = "2.4.0-conditional-geometry-v1"
EARTH_RADIUS_KM = 6371.0088
HEIGHT_SCENARIOS_KM = (1.0, 2.0, 5.0, 10.0, 13.0)
SOLAR_CROSSINGS = (("+6", 6.0), ("+3", 3.0), ("0", 0.0), ("-0.833", -0.833),
                   ("-2", -2.0), ("-4", -4.0), ("-6", -6.0), ("-12", -12.0))
UTC = timezone.utc

_PHASES = (
    {"id": "low_sun_before_horizon", "label": "低角度阳光阶段", "upper": 6.0, "lower": 0.0,
     "context": "若云层得到直射且空气与遮挡条件合适，可见暖黄、橙或红色；也可能仍是白云或灰云。"},
    {"id": "near_horizon", "label": "太阳接近或刚落到地平线下", "upper": 0.0, "lower": -2.0,
     "context": "较高或向日落方向延伸的云仍可能受到低角度光照；橙红、粉色均为有条件的可能，不能由此保证。"},
    {"id": "early_twilight", "label": "早期暮光观察阶段", "upper": -2.0, "lower": -4.0,
     "context": "不同高度、位置的云逐渐进入地影；若仍被照亮，可能呈红粉色。部分区域可能已经暗下去。"},
    {"id": "later_civil_twilight", "label": "较晚民用暮光阶段", "upper": -4.0, "lower": -6.0,
     "context": "直射云光机会随高度和位置变化；粉紫或余晖若出现，可涉及散射光。本几何诊断不计算这些多次散射。"},
    {"id": "after_civil_twilight", "label": "民用暮光结束后的阶段", "upper": -6.0, "lower": -12.0,
     "context": "环境通常更暗，可作蓝调或城市灯光观察；不能断言天空只会是蓝色，也不预测强度或颜色峰值。"},
)


def _finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(label + "必须为有限数值。")
    return float(value)


def _geometry_inputs(solar_elevation_deg, height_km=0.0, earth_radius_km=EARTH_RADIUS_KM):
    elevation = _finite(solar_elevation_deg, "太阳高度角")
    height = _finite(height_km, "云高")
    radius = _finite(earth_radius_km, "地球半径")
    if not -90 <= elevation <= 90 or height < 0 or radius <= 0:
        raise ValueError("太阳高度须在−90°至90°，云高须非负，地球半径须大于0。")
    return elevation, height, radius


def cloud_sunlit(solar_elevation_deg, height_km, earth_radius_km=EARTH_RADIUS_KM):
    """Point-Sun ray clears a spherical Earth at the cloud's own coordinates.

    The cutoff is -acos(R/(R+h)). The0.833° sunrise/sunset convention is NOT
    added: this routine has no refraction or finite solar-disc calculation.
    """
    elevation, height, radius = _geometry_inputs(solar_elevation_deg, height_km, earth_radius_km)
    cutoff = -math.degrees(math.acos(radius / (radius + height)))
    return elevation >= cutoff - 1e-10


def earth_shadow_height_km(solar_elevation_deg, earth_radius_km=EARTH_RADIUS_KM):
    """Geometric shadow boundary R*(sec(|e|)-1) above the reference sphere."""
    elevation, _, radius = _geometry_inputs(solar_elevation_deg, 0.0, earth_radius_km)
    if elevation >= 0:
        return 0.0
    if elevation <= -90:
        return math.inf
    return radius * (1 / math.cos(math.radians(-elevation)) - 1)


def _day(value):
    if isinstance(value, datetime):
        raise ValueError("day请提供YYYY-MM-DD日期，不要提供datetime。")
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _stamp(moment):
    return moment.isoformat(timespec="seconds") if moment is not None else None


def _descending_crossing(day, latitude, longitude, target, solar_position, zone):
    """Find the evening descending crossing; return None for no crossing."""
    start = datetime.combine(day, time(12), tzinfo=zone).astimezone(UTC)
    previous = start
    previous_elevation = solar_position(previous, latitude, longitude)[0]
    for step in range(1, 73):
        current = start + timedelta(minutes=15 * step)
        elevation = solar_position(current, latitude, longitude)[0]
        if previous_elevation > target >= elevation:
            left, right = previous, current
            for _ in range(35):
                midpoint = left + (right - left) / 2
                if solar_position(midpoint, latitude, longitude)[0] > target:
                    left = midpoint
                else:
                    right = midpoint
            return (left + (right - left) / 2).astimezone(zone)
        previous, previous_elevation = current, elevation
    return None


def _phase_id(elevation):
    for phase in _PHASES:
        if phase["lower"] <= elevation < phase["upper"]:
            return phase["id"]
    return "sun_above_viewing_bands" if elevation >= 6 else "outside_viewing_bands"


def _api_interval_minutes(locations, parse_utc):
    intervals = []
    for location in locations or []:
        times = (location.get("hourly") or {}).get("time") or []
        for before, after in zip(times, times[1:]):
            try:
                difference = (parse_utc(after) - parse_utc(before)).total_seconds() / 60
            except (ValueError, TypeError, AttributeError, OverflowError):
                continue
            if difference > 0:
                intervals.append(difference)
    return round(statistics.median(intervals), 3) if intervals else None


def build_twilight_analysis(day, latitude, longitude, horizon_deg=0, points=None,
                            locations=None, profile=None, sunset=None):
    """Build astronomy plus optional hourly-weather diagnostics for one evening.

    All weather comes from the supplied raw payload; this function performs no
    network request, extrapolation, profile tuning or change to the daily score.
    Missing weather leaves the astronomical geometry usable.
    """
    # Imported at call time so basel_sunset can attach the independent analysis
    # after computing its original seven samples without an import cycle.
    from basel_sunset import (FORMULA_SHA256, local_zone, parse_utc, sample_points,
                             score_snapshot, solar_position, sunset_time)
    from scoring_profiles import profile_metadata, resolve_profile

    day = _day(day)
    latitude = _finite(latitude, "纬度")
    longitude = _finite(longitude, "经度")
    horizon_deg = _finite(horizon_deg, "地平线仰角")
    if not -89 < latitude < 89 or not -180 <= longitude <= 180:
        raise ValueError("经纬度超出支持范围。")
    if not -5 <= horizon_deg <= 20:
        raise ValueError("地平线仰角须在−5°至20°之间。")
    profile = resolve_profile(profile)
    zone = local_zone()
    if sunset is None:
        sunset = sunset_time(day, latitude, longitude, horizon_deg)
    elif not isinstance(sunset, datetime) or sunset.tzinfo is None or sunset.utcoffset() is None:
        raise ValueError("sunset必须是带时区的datetime。")
    sunset = sunset.astimezone(zone)
    if sunset.date() != day:
        raise ValueError("sunset在Europe/Zurich的日期与day不符。")
    solar_azimuth = solar_position(sunset, latitude, longitude)[1]
    all_points = list(points) if points else sample_points(latitude, longitude, solar_azimuth)
    canvas_points = [point for point in all_points if point.get("role") in (None, "canvas")]
    if not canvas_points:
        canvas_points = [{"name": "center", "latitude": latitude, "longitude": longitude, "role": "canvas"}]
    for point in canvas_points:
        lat = _finite(point.get("latitude"), "云点纬度")
        lon = _finite(point.get("longitude"), "云点经度")
        if not -89 < lat < 89 or not -180 <= lon <= 180:
            raise ValueError("云点经纬度超出支持范围。")

    crossing_times = {key: _descending_crossing(day, latitude, longitude, elevation, solar_position, zone)
                      for key, elevation in SOLAR_CROSSINGS}
    crossings = {key: {"solar_elevation_deg": elevation, "time_local": _stamp(crossing_times[key]),
                       "time_utc": _stamp(crossing_times[key].astimezone(UTC)) if crossing_times[key] else None,
                       "status": "ok" if crossing_times[key] else "no_descending_crossing"}
                 for key, elevation in SOLAR_CROSSINGS}
    phases = []
    key_for_value = {value: key for key, value in SOLAR_CROSSINGS}
    for phase in _PHASES:
        start = crossing_times[key_for_value[phase["upper"]]]
        end = crossing_times[key_for_value[phase["lower"]]]
        phases.append({"id": phase["id"], "label": phase["label"], "start_local": _stamp(start),
                       "end_local": _stamp(end), "solar_elevation_band_deg": [phase["upper"], phase["lower"]],
                       "conditional_color_context": phase["context"], "editorial_band": True,
                       "validated_color_change_points": False})

    scenarios = []
    for height in HEIGHT_SCENARIOS_KM:
        target = -math.degrees(math.acos(EARTH_RADIUS_KM / (EARTH_RADIUS_KM + height)))
        center_cutoff = _descending_crossing(day, latitude, longitude, target, solar_position, zone)
        point_cutoffs, valid_cutoffs = [], []
        for point in canvas_points:
            cutoff = _descending_crossing(day, point["latitude"], point["longitude"], target, solar_position, zone)
            if cutoff is not None:
                valid_cutoffs.append(cutoff)
            point_cutoffs.append({"point": point.get("name", "unnamed"), "latitude": point["latitude"],
                                  "longitude": point["longitude"], "cutoff_local": _stamp(cutoff),
                                  "cutoff_utc": _stamp(cutoff.astimezone(UTC)) if cutoff else None})
        scenarios.append({"height_km": height, "height_reference": "above_reference_sphere_not_observed_cloud_height",
                          "geometric_cutoff_solar_elevation_deg": round(target, 6),
                          "center_cutoff_local": _stamp(center_cutoff),
                          "center_cutoff_utc": _stamp(center_cutoff.astimezone(UTC)) if center_cutoff else None,
                          "cutoff_range_local": {"earliest": _stamp(min(valid_cutoffs)) if valid_cutoffs else None,
                                                 "latest": _stamp(max(valid_cutoffs)) if valid_cutoffs else None},
                          "point_cutoffs": point_cutoffs,
                          "interpretation": "仅为假设该云高时，太阳中心直线在光滑地球球面上仍可到达云点的几何截止；不是最美时刻，也未验证实际存在该高度云。"})

    usable_payload = isinstance(locations, list) and len(locations) == len(all_points) and all(isinstance(item, dict) for item in locations)
    interval = _api_interval_minutes(locations, parse_utc) if usable_payload else None
    timeline, weather_successes = [], 0
    for minute in range(-60, 61, 5):
        moment = sunset + timedelta(minutes=minute)
        elevation, azimuth = solar_position(moment, latitude, longitude)
        point_elevations = [(point, solar_position(moment, point["latitude"], point["longitude"])[0]) for point in canvas_points]
        illumination = []
        for height in HEIGHT_SCENARIOS_KM:
            lit = sum(cloud_sunlit(point_elevation, height) for _, point_elevation in point_elevations)
            illumination.append({"height_km": height, "sunlit_fraction": lit / len(canvas_points),
                                 "sunlit_points": lit, "total_points": len(canvas_points),
                                 "fraction_kind": "share_of_hypothetical_cloud_points_not_event_probability"})
        row = {"time_local": _stamp(moment), "time_utc": _stamp(moment.astimezone(UTC)),
               "minutes_from_sunset": minute, "solar_elevation_deg": round(elevation, 5),
               "solar_azimuth_deg": round(azimuth, 5), "phase_id": _phase_id(elevation),
               "earth_shadow_height_km_at_center": round(earth_shadow_height_km(elevation), 6),
               "weather_condition_index": None, "weather_status": "unavailable", "illumination": illumination}
        if usable_payload:
            try:
                snapshot = score_snapshot(all_points, locations, moment, profile=profile)
                row.update({"weather_condition_index": snapshot["score"], "weather_status": "ok",
                            "weather_components": snapshot["components"], "center_weather": snapshot["center_weather"],
                            "spatial_coverage": snapshot["spatial_coverage"]})
                weather_successes += 1
            except Exception as exc:
                row["weather_error"] = f"{type(exc).__name__}: {exc}"
        timeline.append(row)
    weather_status = "ok" if weather_successes == len(timeline) else "partial" if weather_successes else "unavailable"
    warnings = [
        "色彩提示是有条件的观察说明；这些太阳高度分段为编辑性观察带，不是经过验证的颜色变化阈值。",
        "太阳高度与几何截止可以计算，但实际云高、光学厚度、云间遮挡、空气状态与观察方向会改变实际颜色和亮度。",
        "天气条件指数没有太阳颜色或光谱计算，不能将其最高采样值解释为晚霞最红、最亮或最美的时刻。",
        "5分钟显示来自同一小时天气序列的线性插值；部分远期模式的原生间隔更粗，显示加密不代表天气预报分辨率提高。",
        "云高1、2、5、10、13公里是敏感性情景；不能从低、中、高云量直接认定实际云高。",
        "几何情景不包含大气折射、太阳有限圆面、真实地形、其他云的遮光和多次散射；也不能用于排除几何直射结束后的其他余晖。",
    ]
    if weather_successes == 0:
        warnings.append("没有可用的完整天气输入；仅显示天文与假设云高几何信息，未补造天气曲线。")
    elif weather_successes < len(timeline):
        warnings.append("部分扩展时刻缺少有效天气；对应指数为空，未外推或借用其他日期补齐。")
    return {
        "schema_version": 1, "analysis_version": ANALYSIS_VERSION,
        "analysis_kind": "conditional_solar_geometry_not_color_prediction", "date": day.isoformat(),
        "status": "ok" if weather_successes == len(timeline) else "partial_weather" if weather_successes else "astronomy_only",
        "latitude": latitude, "longitude": longitude, "horizon_deg": horizon_deg,
        "reference_sunset_local": _stamp(sunset), "reference_sunset_utc": _stamp(sunset.astimezone(UTC)),
        "crossings": crossings, "phases": phases, "height_scenarios": scenarios, "timeline": timeline,
        "observation_window": {"start_local": crossings["+3"]["time_local"], "end_local": crossings["-6"]["time_local"],
                               "label": "太阳高度+3°至−6°的条件性观察时段", "guaranteed": False,
                               "selection_basis": "editorial_solar_altitude_band_not_validated_colour_peak"},
        "weather_data": {"available": bool(weather_successes), "status": weather_status,
                         "valid_samples": weather_successes, "requested_samples": len(timeline),
                         "source_resolution": "API小时天气序列；显示曲线使用相邻有效小时的线性插值，不作外推。",
                         "api_interval_minutes": interval, "native_model_interval_minutes": None,
                         "display_step_minutes": 5, "interpolation": True,
                         "index_kind": "weather_condition_index_not_colour_or_beauty_prediction"},
        "assumptions": {"earth_radius_km": EARTH_RADIUS_KM, "cloud_heights_km": list(HEIGHT_SCENARIOS_KM),
                        "cloud_height_reference": "height_above_reference_sphere", "solar_source": "geometric_solar_center",
                        "refraction": False, "finite_solar_disk": False, "terrain_dem": False,
                        "intercloud_blocking": False, "multiple_scattering": False,
                        "cloud_position_count": len(canvas_points),
                        "sunset_convention": "Existing reference sunset uses horizon_deg−0.833°; the0.833° convention is NOT added to illumination geometry.",
                        "default_daily_score_and_seven_samples_changed": False},
        **profile_metadata(FORMULA_SHA256, profile), "warnings": warnings,
    }
