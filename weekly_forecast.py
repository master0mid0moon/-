#!/usr/bin/env python3
"""Seven-day Basel sunset *trend* from the explicit ECMWF IFS HRES model.

This runner reuses the frozen spatial/temporal suitability calculation without
changing or attenuating scores. Longer forecast lead times are explained as a
limitation, never converted into invented probabilities or confidence values.
Requests are sequential; each completed day is checkpointed when output is set.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import model_explanations
from basel_sunset import (
    ALGORITHM_VERSION, PROFILE_ALGORITHM_VERSION, BASEL_LAT, BASEL_LON, FORMULA_SHA256, DataError,
    WeatherClient, local_zone, run_date, score_label, sunset_time, write_outputs,
)
from scoring_profiles import profile_metadata, resolve_profile

UTC = timezone.utc
WEEKLY_MODEL = "ecmwf_ifs"
FORECAST_ROLE = "weekly_trend"


def _start_date(value):
    if isinstance(value, datetime):
        raise ValueError("start_date请提供YYYY-MM-DD日期，不要提供datetime。")
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _clock(now=None):
    moment = datetime.now(UTC) if now is None else now
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("now必须为带时区的datetime。")
    return moment.astimezone(UTC)


def _status(results, complete=True):
    if not complete:
        return "in_progress"
    usable = [result for result in results if result.get("score") is not None]
    if not usable:
        return "error"
    return "ok" if len(usable) == len(results) and all(result.get("status") == "ok" for result in results) else "partial"


def _error_result(day, exc, profile=None):
    """Keep a failed date visible rather than filling or dropping its score."""
    try:
        sunset = sunset_time(day, BASEL_LAT, BASEL_LON)
    except (DataError, ValueError, OSError):
        sunset = None
    message = f"{type(exc).__name__}: {exc}"
    profile = resolve_profile(profile)
    metadata = profile_metadata(FORMULA_SHA256, profile)
    return {
        "date": day.isoformat(), "source": "forecast", "status": "error",
        "algorithm_version": ALGORITHM_VERSION if profile["uses_default_formula"] else PROFILE_ALGORITHM_VERSION,
        "base_algorithm_version": ALGORITHM_VERSION, **metadata,
        "score_kind": "heuristic_suitability_not_probability", "score": None,
        "label": score_label(None), "model_min": None, "model_max": None,
        "models_successful": 0, "models_requested": 1,
        "sunset_local": sunset.isoformat() if sunset else None,
        "suggested_observation_start_local": (sunset - timedelta(minutes=30)).isoformat() if sunset else None,
        "suggested_observation_end_local": (sunset + timedelta(minutes=30)).isoformat() if sunset else None,
        "sunset_azimuth_deg": None, "latitude": BASEL_LAT, "longitude": BASEL_LON,
        "models": [{"model": WEEKLY_MODEL, "source": "forecast", "status": "error", "score": None, "error": message, "warnings": [], **copy.deepcopy(metadata)}],
        "warnings": ["该日资料读取或计算失败；指数保留为空，未用其他日期补齐。"], "error": message,
    }


def _summary(results, *, start, days, issued, completed, output=None, profile=None):
    profile = resolve_profile(profile)
    if output is not None:
        summary = write_outputs(results, output)
    else:
        summary = {
            "schema_version": 1, "algorithm_version": ALGORITHM_VERSION if profile["uses_default_formula"] else PROFILE_ALGORITHM_VERSION,
            "base_algorithm_version": ALGORITHM_VERSION, **profile_metadata(FORMULA_SHA256, profile),
            "score_kind": "heuristic_suitability_not_probability",
            "generated_at_utc": datetime.now(UTC).isoformat(), "results": results,
        }
    summary.update({
        "forecast_role": FORECAST_ROLE, "long_range_model": WEEKLY_MODEL,
        "issued_at_utc": issued.isoformat(), "batch_started_at_utc": issued.isoformat(),
        "start_date": start.isoformat(), "days": days, "completed_days": len(results),
        "status": _status(results, complete=completed),
        "weekly_note": "未来一周的单模型趋势供安排时间参考；越远日期的云区位置和出现时刻越不确定。指数按已保存的评分参数方案计算，不代表晚霞概率。临近日落时请切换到近期多模型预测复查。",
        "evaluation": {"labeled_evaluated": 0, "accuracy": None, "note": "未来预测尚未匹配实际观察；不计算准确率或晚霞概率。"},
    })
    if output is not None:
        output = Path(output)
        temporary = output / "summary.weekly.tmp"
        temporary.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(output / "summary.json")
        columns = ("date", "lead_days", "status", "score", "label", "long_range_model", "issued_at_utc", "produced_at_utc", "sunset_local", "horizon_note")
        with (output / "weekly_summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            writer.writerows({key: result.get(key, "") for key in columns} for result in results)
    return summary


def run_week(start_date=None, days=7, *, client=None, cache_dir="weather_cache",
             offline=False, refresh=False, timeout=30, output=None,
             on_result=None, now=None, profile=None, profile_file=None):
    """Return an ECMWF weekly-trend summary, preserving each original score.

    Default dates are tomorrow through seven calendar days after today in
    Europe/Zurich. An explicit start may be today or any future calendar date;
    unavailable model horizons remain explicit failures. ``now`` is an aware
    datetime clock override for deterministic tests, not an API-weather override.

    ``on_result(result, completed_count, total_days)`` runs after the date is
    checkpointed. It can save each snapshot to HistoryStore. Callback errors
    propagate rather than silently skipping persistence; completed files remain.
    Callbacks are never invoked concurrently, and requests are sequential.
    """
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 7:
        raise ValueError("days必须为1至7的整数。")
    if offline and refresh:
        raise ValueError("--offline与--refresh不能同时使用。")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout必须为大于0的有限数值。")
    profile = resolve_profile(profile, profile_file)
    issued = _clock(now)
    today = issued.astimezone(local_zone()).date()
    start = today + timedelta(days=1) if start_date is None else _start_date(start_date)
    if start < today:
        raise ValueError("未来一周趋势只能从今天或未来日期开始；历史日期请使用回测命令。")
    weather_client = client if client is not None else WeatherClient(cache_dir, offline, refresh, timeout)
    results = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        try:
            result = copy.deepcopy(run_date(day, source="forecast", models=[WEEKLY_MODEL], client=weather_client, profile=profile))
            if not isinstance(result, dict) or result.get("date") != day.isoformat():
                raise DataError("模型返回日期与所请求日期不符。")
        except Exception as exc:
            # Keep individual provider/shape/calculation failures visible and
            # continue the remaining dates. KeyboardInterrupt is not swallowed.
            result = _error_result(day, exc, profile)
        produced = _clock(now)
        lead_days = (day - issued.astimezone(local_zone()).date()).days
        note = model_explanations.forecast_horizon_note(lead_days)
        result.update({
            "forecast_role": FORECAST_ROLE, "long_range_model": WEEKLY_MODEL,
            "lead_days": lead_days, "issued_at_utc": issued.isoformat(),
            "batch_started_at_utc": issued.isoformat(), "produced_at_utc": produced.isoformat(),
            "horizon_note": note, "forecast_horizon_note": note,
        })
        result.setdefault("warnings", [])
        if note not in result["warnings"]:
            result["warnings"].append(note)
        results.append(result)
        summary = _summary(results, start=start, days=days, issued=issued, completed=len(results) == days, output=output, profile=profile)
        if on_result is not None:
            on_result(copy.deepcopy(result), len(results), days)
    return summary


def make_parser():
    parser = argparse.ArgumentParser(description="巴塞尔未来一周晚霞趋势：ECMWF IFS HRES；指数不是概率。")
    parser.add_argument("--start-date", type=date.fromisoformat, help="YYYY-MM-DD；默认苏黎世明天，只允许今天或未来日期。")
    parser.add_argument("--days", type=int, default=7, help="连续日数1–7；默认明天至未来第7天。")
    parser.add_argument("--output", default="weekly_results")
    parser.add_argument("--cache-dir", default="weather_cache")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--profile-file", help="已保存的评分方案JSON；默认使用原始推荐公式。")
    return parser


def main(argv=None):
    args = make_parser().parse_args(argv)
    print("未来一周趋势 | ECMWF IFS HRES 9 km | 观赏条件指数，不是概率", flush=True)

    def progress(result, completed, total):
        value = result.get("score")
        shown = f"{value}/100" if value is not None else "NA（资料不足）"
        print(f"[{completed}/{total}] {result['date']} (+{result['lead_days']}天): {shown} | {result.get('label','')}", flush=True)
        print("  " + result["horizon_note"], flush=True)
        for model in result.get("models", []):
            if model.get("score") is None and model.get("error"):
                print("  读取失败：" + str(model["error"]), flush=True)

    try:
        profile = resolve_profile(profile_file=args.profile_file)
        print("评分方案：" + profile["name"], flush=True)
        summary = run_week(args.start_date, args.days, cache_dir=args.cache_dir,
                           offline=args.offline, refresh=args.refresh, timeout=args.timeout,
                           output=args.output, on_result=progress, profile=profile)
        print(summary["weekly_note"], flush=True)
        print(f"结果：{Path(args.output).resolve() / 'summary.json'}", flush=True)
        return 2 if summary["status"] == "error" else 0
    except (ValueError, OSError, DataError) as exc:
        print(f"错误：{exc}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
