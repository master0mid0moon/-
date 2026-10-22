#!/usr/bin/env python3
"""Member-by-member sunset suitability diagnostics from real ensembles.

This is a distribution of an existing engineering index under weather-model
scenarios, not a calibrated distribution of observed sunset beauty. It reuses
the same fourteen spatial points, seven valid times and frozen/DIY scorer.
It does not add a new probability model or automatically write forecast history.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from basel_sunset import (
    ALGORITHM_VERSION, PROFILE_ALGORITHM_VERSION, BASEL_LAT, BASEL_LON, FORMULA_SHA256, OPTIONAL, REQUIRED,
    DataError, WeatherClient, finite, local_zone, parse_utc, sample_points,
    score_label, score_snapshot, solar_position, sunset_time,
)
from scoring_profiles import load_profile_file, profile_metadata, resolve_profile

UTC = timezone.utc
ENSEMBLE_ENDPOINT = "https://ensemble-api.open-meteo.com/v1/ensemble"
DIAGNOSTIC_VERSION = "2.4.0-member-diagnostic-v1"
LIVE_CACHE_MAX_AGE_SECONDS = 3600
MIN_VALID_MEMBERS = 5
MIN_VALID_MEMBER_FRACTION = 0.70
SUPPORTED_MODELS = {
    "meteoswiss_icon_ch1": {"name": "MeteoSwiss ICON-CH1-EPS", "expected_members": 11,
                            "nominal_resolution_km": 1, "native_interval_hours": 1,
                            "nominal_horizon_hours": 33},
    "meteoswiss_icon_ch2": {"name": "MeteoSwiss ICON-CH2-EPS", "expected_members": 21,
                            "nominal_resolution_km": 2.1, "native_interval_hours": 1,
                            "nominal_horizon_hours": 120},
    "ecmwf_ifs025": {"name": "ECMWF IFS 0.25° ensemble", "expected_members": 51,
                     "nominal_resolution_km": 25, "native_interval_hours": 3,
                     "nominal_horizon_hours": 360},
    "ecmwf_aifs025": {"name": "ECMWF AIFS 0.25° ensemble", "expected_members": 51,
                      "nominal_resolution_km": 25, "native_interval_hours": 6,
                      "nominal_horizon_hours": 360},
}
_VARIABLES = REQUIRED + OPTIONAL
_MEMBER_PATTERN = re.compile(r"^(" + "|".join(re.escape(key) for key in _VARIABLES) + r")(?:_member(\d+))?$")
_COMPONENT_KEYS = ("canvas", "light_corridor", "local_view", "precipitation_factor", "transparency")


class EnsembleWeatherClient(WeatherClient):
    """Use the audited core cache, with a live TTL for this additional host.

    The core client applies live expiry only to its deterministic endpoint.
    Ensemble requests must expire independently rather than persisting forever.
    Explicit offline use can retain old data, clearly labelled as stale.
    """
    def get(self, endpoint, params):
        payload, provenance = super().get(endpoint, params)
        provenance = dict(provenance)
        age = _provenance_age(provenance)
        stale = age is not None and age > LIVE_CACHE_MAX_AGE_SECONDS
        if endpoint == ENSEMBLE_ENDPOINT and stale and not self.offline:
            refreshed = WeatherClient(self.cache_dir, offline=False, refresh=True, timeout=self.timeout)
            payload, provenance = refreshed.get(endpoint, params)
            provenance = dict(provenance)
            age = _provenance_age(provenance)
            stale = age is not None and age > LIVE_CACHE_MAX_AGE_SECONDS
        if endpoint == ENSEMBLE_ENDPOINT:
            provenance["stale_live_cache"] = bool(stale)
            provenance["live_cache_max_age_seconds"] = LIVE_CACHE_MAX_AGE_SECONDS
            if age is not None:
                provenance["cache_age_seconds"] = round(age)
        return payload, provenance


def _provenance_age(provenance):
    if finite(provenance.get("cache_age_seconds")):
        return max(0, provenance["cache_age_seconds"])
    if provenance.get("retrieved_at_utc"):
        try:
            return max(0, (datetime.now(UTC) - parse_utc(provenance["retrieved_at_utc"])).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return None


def _target_day(value):
    if isinstance(value, datetime):
        raise ValueError("day 请提供 YYYY-MM-DD 日期，不要提供 datetime。")
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _clock(now):
    moment = datetime.now(UTC) if now is None else now
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("now 必须为带时区的 datetime。")
    return moment.astimezone(UTC)


def percentile(values, percentage):
    """Linear sample percentile (type 7), without probabilistic interpretation."""
    if not finite(percentage) or not 0 <= percentage <= 100:
        raise ValueError("百分位位置必须为 0–100 的有限数值。")
    if not values or any(not finite(value) for value in values):
        raise ValueError("百分位需要非空、有限的有效成员指数。")
    ordered = sorted(values)
    rank = (len(ordered) - 1) * percentage / 100
    lower, upper = math.floor(rank), math.ceil(rank)
    return ordered[lower] + (rank - lower) * (ordered[upper] - ordered[lower])


def _locations_and_members(payload, points, expected_members):
    locations = payload if isinstance(payload, list) else [payload]
    if len(locations) != len(points):
        raise DataError(f"集合空间返回数量不符：{len(locations)}，预期 {len(points)}。")
    if any(not isinstance(location, dict) or location.get("error") for location in locations):
        raise DataError("部分集合空间点返回错误，无法核对完整响应。")
    detected = set()
    for location in locations:
        hourly = location.get("hourly")
        if not isinstance(hourly, dict):
            continue
        for key in hourly:
            match = _MEMBER_PATTERN.fullmatch(key)
            if match:
                # Unsuffixed fields belong to the unperturbed control member.
                detected.add(int(match.group(2)) if match.group(2) is not None else 0)
    if not detected:
        raise DataError("响应没有可识别的集合成员字段。")
    unexpected = detected - set(range(expected_members))
    if unexpected:
        raise DataError(f"集合成员编号发生未支持的变化：{sorted(unexpected)}；未重新编号或猜测配对。")
    return locations, detected


def _member_location(location, member_id):
    """Keep one member's trajectory, using the same ID at every spatial point."""
    source = location.get("hourly")
    source = source if isinstance(source, dict) else {}
    hourly = {"time": source.get("time") or []}
    for variable in _VARIABLES:
        # Member 0 is unsuffixed in the tested service. Explicit member00 is
        # accepted only as a fallback; perturbed members never borrow control.
        candidates = [variable, variable + "_member00"] if member_id == 0 else [variable + f"_member{member_id:02d}", variable + f"_member{member_id}"]
        key = next((key for key in candidates if key in source), None)
        values = source.get(key) if key else None
        hourly[variable] = values if isinstance(values, list) else []
    return {"latitude": location.get("latitude"), "longitude": location.get("longitude"),
            "elevation": location.get("elevation"), "hourly": hourly}


def _score_member(member_id, locations, points, sunset, profile, detected=True):
    member = {"member_id": member_id, "member_name": f"member{member_id:02d}",
              "member_role": "control" if member_id == 0 else "perturbed",
              "status": "error", "score": None, "warnings": [],
              **profile_metadata(FORMULA_SHA256, profile)}
    if not detected:
        member["error"] = "整个响应缺少该成员，未用其他成员代替。"
        member["timeline"], member["failed_times"] = [], []
        return member
    selected = [_member_location(location, member_id) for location in locations]
    timeline, failed_times = [], []
    for minute in range(-30, 31, 10):
        moment = sunset + timedelta(minutes=minute)
        try:
            timeline.append(score_snapshot(points, selected, moment, profile=profile))
        except (DataError, ValueError, TypeError, KeyError, IndexError, OverflowError) as exc:
            failed_times.append({"time_local": moment.isoformat(), "error": str(exc)})
    member.update({"timeline": timeline, "failed_times": failed_times})
    if len(timeline) < 5:
        member["error"] = f"只有 {len(timeline)}/7 个有效时刻，至少需要 5 个；未补造分数。"
        return member
    partial = len(timeline) < 7 or any(row["spatial_coverage"]["canvas"] < 5 or row["spatial_coverage"]["corridor"] < 9 for row in timeline)
    score = statistics.median(row["score"] for row in timeline)
    if partial:
        score = min(score, 60)
        member["warnings"].append("部分空间或时间资料缺失，与原公式相同，将成员日指数上限设为 60。")
    proxy_sources = sorted({row["components"].get("transparency_source", "unknown") for row in timeline})
    if any(source != "visibility" for source in proxy_sources):
        member["warnings"].append("能见度缺失时使用湿度与低云代理或未知折扣，不能验证实际透明度。")
    member.update({"status": "partial" if partial else "ok", "score": round(score, 1),
                   "label": score_label(score), "transparency_sources": proxy_sources,
                   "components": {key: round(statistics.median(row["components"][key] for row in timeline), 5) for key in _COMPONENT_KEYS}})
    return member


def run_ensemble(day, model="meteoswiss_icon_ch2", profile=None, cache_dir="weather_cache",
                 offline=False, refresh=False, client=None, now=None,
                 latitude=BASEL_LAT, longitude=BASEL_LON, horizon_deg=0,
                 min_member_fraction=MIN_VALID_MEMBER_FRACTION, min_members=MIN_VALID_MEMBERS):
    """Score each real member; abstain from quantiles if member coverage is low.

    API/geometry failures return an explicit error diagnostic. Invalid user
    arguments raise ValueError. Old dates are rejected: this endpoint does not
    supply a verified archived ensemble backtest for the four development days.
    ``client`` may inject a test client whose get returns (payload, provenance).
    """
    day, now = _target_day(day), _clock(now)
    today = now.astimezone(local_zone()).date()
    if day < today:
        raise ValueError("集合诊断只接受今天或未来日期；不能用当前集合接口重建四个历史日期的成员预报。")
    if model not in SUPPORTED_MODELS:
        raise ValueError("未支持的分层云集合模型；请选择 " + ", ".join(SUPPORTED_MODELS) + "。D2/原生 IFS 集合缺层时不作填补。")
    if not finite(latitude) or not finite(longitude) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("经纬度超出有效范围。")
    if not finite(horizon_deg) or not -5 <= horizon_deg <= 30:
        raise ValueError("horizon_deg 请设为 -5 至 30 度之间的有限数值。")
    info = SUPPORTED_MODELS[model]
    expected = info["expected_members"]
    if not finite(min_member_fraction) or not MIN_VALID_MEMBER_FRACTION <= min_member_fraction <= 1:
        raise ValueError(f"min_member_fraction 必须为 {MIN_VALID_MEMBER_FRACTION:.0%} 至 100%，只能提高缺失资料门槛。")
    if isinstance(min_members, bool) or not isinstance(min_members, int) or not MIN_VALID_MEMBERS <= min_members <= expected:
        raise ValueError(f"min_members 必须为 {MIN_VALID_MEMBERS} 至 {expected} 之间的整数。")
    profile = resolve_profile(profile)
    minimum = max(min_members, math.ceil(expected * min_member_fraction))
    result = {"kind": "ensemble_diagnostic", "schema_version": 1,
              "diagnostic_version": DIAGNOSTIC_VERSION,
              "algorithm_version": ALGORITHM_VERSION if profile["uses_default_formula"] else PROFILE_ALGORITHM_VERSION,
              "base_algorithm_version": ALGORITHM_VERSION,
              "date": day.isoformat(), "source": "forecast", "provider_model": model,
              "provider_name": info["name"], "generated_at_utc": now.isoformat(),
              "score_kind": "member_suitability_distribution_not_probability",
              "status": "error", "member_scores": [], "quantiles": {"p10": None, "p50": None, "p90": None},
              "quantiles_available": False, "quantile_method": "linear_sample_percentile_type7",
              "range": {"min": None, "max": None}, "n_valid": 0, "n_requested": expected,
              "n_detected": 0, "n_failed": expected,
              "coverage": {"expected_members": expected, "detected_members": 0, "valid_members": 0,
                           "failed_members": expected, "valid_fraction": 0.0,
                           "min_required_members": minimum, "min_member_fraction": min_member_fraction,
                           "min_members": min_members, "gate_passed": False,
                           "spatial_points_requested": 14, "time_points_requested": 7},
              "latitude": latitude, "longitude": longitude, "horizon_deg": horizon_deg,
              "provider_metadata": dict(info), "run_initialization_utc": None,
              "provenance": None, "warnings": [],
              **profile_metadata(FORMULA_SHA256, profile)}
    notes = [
        "P10/P50/P90 是有效天气成员对应的工程观赏指数百分位，不是晚霞成功概率，也不是置信区间。",
        "成员属于同一套集合系统且彼此相关；多个成员并不等于多次独立天气观测。",
        f"至少 {minimum}/{expected} 个有效成员（最低 {min_members} 个且覆盖至少 {min_member_fraction:.0%}）才显示百分位；这是缺失资料质量门槛，未经晚霞概率校准。",
        "每个成员沿用同一组 14 个空间点与日落前后 7 个时刻，先各自评分再汇总；没有先把云量取集合平均后代入非线性公式。",
        f"本产品原生时间间隔约 {info['native_interval_hours']} 小时，API 的逐小时整理及本程序 10 分钟插值不会增加真实时间信息；较远时段可能更粗。",
        "实时接口可能拼接最新运行批次，初始化时刻未独立核实；获取时间不等于模型初始化时间。",
        "不包含云光学厚度、卫星修正或完整地形光路；指数仍为原有未校准规则。",
        "完整成员在此服务中只保留近期历史；本功能不对四个历史正例补造集合回测。",
    ]
    result["notes"] = notes
    try:
        sunset = sunset_time(day, latitude, longitude, horizon_deg)
        azimuth = solar_position(sunset, latitude, longitude)[1]
        points = sample_points(latitude, longitude, azimuth)
        result.update({"sunset_local": sunset.isoformat(), "sunset_azimuth_deg": round(azimuth, 2),
                       "suggested_observation_start_local": (sunset - timedelta(minutes=30)).isoformat(),
                       "suggested_observation_end_local": (sunset + timedelta(minutes=30)).isoformat(),
                       "valid_times_utc": [(sunset + timedelta(minutes=minute)).astimezone(UTC).isoformat() for minute in range(-30, 31, 10)]})
        timing = "prospective" if now < (sunset - timedelta(minutes=30)).astimezone(UTC) else "observation_window_in_progress" if now <= (sunset + timedelta(minutes=30)).astimezone(UTC) else "window_ended_latest_model_retrospective"
        result["forecast_timing"] = timing
        if timing == "window_ended_latest_model_retrospective":
            result["warnings"].append("今天的日落窗口已结束；当前集合资料只供回顾，不是事前预测。")
        params = {"latitude": ",".join(str(point["latitude"]) for point in points),
                  "longitude": ",".join(str(point["longitude"]) for point in points),
                  "models": model, "hourly": ",".join(_VARIABLES), "timezone": "UTC",
                  "start_date": day.isoformat(), "end_date": day.isoformat()}
        client = client or EnsembleWeatherClient(cache_dir, offline=offline, refresh=refresh)
        payload, provenance = client.get(ENSEMBLE_ENDPOINT, params)
        provenance = dict(provenance)
        age = _provenance_age(provenance)
        if provenance.get("stale_live_cache") or (age is not None and age > LIVE_CACHE_MAX_AGE_SECONDS):
            provenance["stale_live_cache"] = True
            result["warnings"].append("使用了超过 1 小时的集合缓存；这不是最新运行批次，不能当作最新预报。")
        result["provenance"] = provenance
        locations, detected = _locations_and_members(payload, points, expected)
        result["grid_points"] = [{**point, "grid_latitude": location.get("latitude"),
                                  "grid_longitude": location.get("longitude"), "grid_elevation_m": location.get("elevation")}
                                 for point, location in zip(points, locations)]
        members = [_score_member(member_id, locations, points, sunset, profile, member_id in detected) for member_id in range(expected)]
        successful = [member for member in members if finite(member.get("score"))]
        scores = [member["score"] for member in successful]
        n_valid = len(successful)
        gate = n_valid >= minimum
        failed = [member["member_id"] for member in members if member["score"] is None]
        partial = [member["member_id"] for member in members if member["status"] == "partial"]
        result.update({"member_scores": members, "n_valid": n_valid, "n_requested": expected,
                       "n_detected": len(detected), "n_failed": expected - n_valid,
                       "quantiles_available": gate,
                       "status": "ok" if gate and n_valid == expected and not partial else "partial" if gate else "insufficient_members" if n_valid else "error"})
        result["coverage"].update({"detected_members": len(detected), "valid_members": n_valid,
                                   "failed_members": expected - n_valid, "valid_fraction": round(n_valid / expected, 6),
                                   "gate_passed": gate, "failed_member_ids": failed,
                                   "partial_member_ids": partial})
        if scores:
            result["range"] = {"min": min(scores), "max": max(scores)}
        if gate:
            result["quantiles"] = {"p10": round(percentile(scores, 10), 1),
                                   "p50": round(percentile(scores, 50), 1),
                                   "p90": round(percentile(scores, 90), 1)}
        else:
            result["error"] = f"只有 {n_valid}/{expected} 个成员满足相同的云层、空间与时间要求，低于 {minimum} 个的显示门槛；未给出集合百分位。"
        if n_valid < expected:
            result["warnings"].append(f"有效成员 {n_valid}/{expected}；缺失或无效成员保留为缺失，未补成 0 分或晴天。")
        if partial:
            result["warnings"].append(f"有 {len(partial)} 个成员仅部分覆盖，沿用原有 60 分上限。")
        if any(any(source != "visibility" for source in member.get("transparency_sources", [])) for member in successful):
            result["warnings"].append("部分或全部成员缺少能见度，使用湿度与低云代理或未知折扣；实际透明度未被验证。")
        if model == "ecmwf_aifs025":
            result["warnings"].append("AIFS 是可比较的另一套天气输入，未因此宣称更准确；与 IFS 共享部分资料和初始信息。")
    except (DataError, OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["warnings"].append("集合读取或计算失败，没有生成替代天气或百分位。")
    return result


def write_ensemble_output(result, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    path = output / "ensemble_summary.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="巴塞尔晚霞：真实集合成员的工程指数分布（不是概率）")
    parser.add_argument("--date", default=None, help="瑞士当地日期 YYYY-MM-DD；默认今天")
    parser.add_argument("--model", default="meteoswiss_icon_ch2", choices=tuple(SUPPORTED_MODELS))
    parser.add_argument("--profile-file", type=Path)
    parser.add_argument("--output", type=Path, default=Path("results") / "ensemble")
    parser.add_argument("--cache-dir", type=Path, default=Path("weather_cache"))
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args(argv)
    try:
        day = _target_day(args.date) if args.date else datetime.now(local_zone()).date()
        profile = load_profile_file(args.profile_file) if args.profile_file else None
        print(f"读取 {args.model} 的集合成员：{day.isoformat()}，14 个空间点，逐成员使用相同评分公式…", flush=True)
        result = run_ensemble(day, model=args.model, profile=profile, cache_dir=args.cache_dir,
                              offline=args.offline, refresh=args.refresh)
        path = write_ensemble_output(result, args.output)
        print(f"有效成员：{result['n_valid']}/{result['n_requested']}；状态：{result['status']}", flush=True)
        if result["quantiles_available"]:
            q = result["quantiles"]
            print(f"观赏指数 P10 / P50 / P90：{q['p10']:.1f} / {q['p50']:.1f} / {q['p90']:.1f}；不是晚霞概率或置信区间。", flush=True)
        if result.get("error"):
            print(result["error"], file=sys.stderr)
        for warning in result.get("warnings", []):
            print("提示：" + warning, flush=True)
        print(f"已保存：{path}", flush=True)
        return 0 if result["quantiles_available"] else 1
    except (DataError, OSError, ValueError, TypeError) as exc:
        print(f"集合诊断失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
