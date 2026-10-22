"""Chinese explanations of saved weather-model inputs, without changing scores.

This module is deliberately independent of the forecasting core and uses only
the standard library.  All numerical explanations come from the supplied saved
result.  A missing weather field is never replaced by an assumed observation.
"""
from __future__ import annotations

import math
import statistics
from datetime import datetime, timezone
from collections.abc import Mapping


REVIEWED_DATE = "2026-10-22"
MODEL_CATALOG = {
    "meteoswiss_icon_ch1": {
        "name": "MeteoSwiss ICON-CH1", "provider": "瑞士联邦气象局 MeteoSwiss", "family": "ICON",
        "nominal_resolution": "约1公里", "horizon": "约33小时，每3小时更新；目标日落是否覆盖需看实际返回",
        "geographical_focus": "瑞士及周边中欧",
        "benefits": ["新增的近期精细输入，可与原三模型比较局地云区；也可查看独立集合诊断页。"],
        "limitations": ["云层原生输出仍为小时数据，15分钟请求可能是插值。", "分辨率更细尚不能证明巴塞尔晚霞更准；历史四个正例只作开发案例比较。", "控制预报与集合成员分布是不同产品，不能把两者混为同一条预测。"],
        "source_urls": ["https://open-meteo.com/en/docs/meteoswiss-api"], "reviewed_date": REVIEWED_DATE,
    },
    "icon_d2": {
        "name": "ICON-D2",
        "provider": "德国气象局 DWD",
        "family": "ICON",
        "nominal_resolution": "约 2 公里",
        "horizon": "约 2 天；具体日期能否使用取决于该次预报覆盖时间",
        "geographical_focus": "德国及周边中欧地区，覆盖巴塞尔",
        "benefits": [
            "较细网格适合查看巴塞尔附近云区与局地天气的空间变化。",
            "约每 3 小时更新，可用于临近日落时复查。",
        ],
        "limitations": [
            "细网格也可能把云区的位置或到达时间预测错；分辨率更高不自动代表更准确。",
            "预报时效较短；较远日期可能没有足够资料计算指数。",
            "与 ICON-EU 同属 DWD 的 ICON 模型体系，两者并非独立证据。",
        ],
        "source_urls": ["https://open-meteo.com/en/docs/dwd-api"],
        "reviewed_date": REVIEWED_DATE,
    },
    "icon_eu": {
        "name": "ICON-EU",
        "provider": "德国气象局 DWD",
        "family": "ICON",
        "nominal_resolution": "约 7 公里",
        "horizon": "约 5 天；78 小时之后部分资料由 3 小时数据插值",
        "geographical_focus": "欧洲区域，覆盖巴塞尔及西侧较远的云区",
        "benefits": [
            "欧洲区域覆盖较广，适合同时检查本地与日落方向远处的云区。",
            "预报时效比 ICON-D2 长，可供数日内的初步计划参考。",
        ],
        "limitations": [
            "较粗网格会平滑局地云缝和云区边缘；也不能据此认定它一定较差。",
            "较长提前量和时间插值增加了局地云层位置、时刻的不确定性。",
            "与 ICON-D2 同属 DWD 的 ICON 模型体系，两者并非独立证据。",
        ],
        "source_urls": ["https://open-meteo.com/en/docs/dwd-api"],
        "reviewed_date": REVIEWED_DATE,
    },
    "meteoswiss_icon_ch2": {
        "name": "MeteoSwiss ICON-CH2",
        "provider": "瑞士联邦气象局 MeteoSwiss",
        "family": "ICON",
        "nominal_resolution": "约 2 公里",
        "horizon": "约 120 小时（5 天）；约每 6 小时更新",
        "geographical_focus": "以瑞士及周边中欧为重点，覆盖巴塞尔",
        "benefits": [
            "在瑞士及周边使用较细网格，提供分层云量、降水等天气输入。",
            "可提供与 DWD 两个模型不同的预报输入，帮助发现模型分歧。",
        ],
        "limitations": [
            "较细网格不能保证云缝位置和出现时间准确，也不代表巴塞尔晚霞已经验证更准。",
            "当前本程序取得的 CH2 资料可能缺少能见度，需查看本次结果是否使用湿度代理。",
            "同样基于 ICON 模型体系，多模型之间仍有相关性。",
        ],
        "source_urls": ["https://open-meteo.com/en/docs/meteoswiss-api"],
        "reviewed_date": REVIEWED_DATE,
    },
    "ecmwf_ifs": {
        "name": "ECMWF IFS HRES",
        "provider": "欧洲中期天气预报中心 ECMWF",
        "family": "IFS",
        "nominal_resolution": "约 9 公里",
        "horizon": "最长约 15 天；本程序的一周趋势可使用其中 7 天",
        "geographical_focus": "全球；可同时查看巴塞尔及西侧较大范围天气形势",
        "benefits": [
            "较长预报时效适合提前一周比较候选日期的天气趋势。",
            "属于 IFS 体系，可在原有 ICON 模型之外提供另一套天气输入。",
        ],
        "limitations": [
            "约 9 公里的网格不能准确定位每条局地云缝；第 4–7 天的云区边缘与彩霞时刻尤其需要临近复查。",
            "原始预报前 90 小时约逐小时，之后约每 3 小时，144 小时后约每 6 小时；接口中的逐小时值可能来自插值。",
            "程序再以 10 分钟间隔展示这些输入，也不会增加真实时间分辨率或变成实际的 10 分钟天气预报。",
            "预报时效较长不代表已经验证晚霞预测更准确，指数也不是校准后的概率。",
        ],
        "source_urls": ["https://open-meteo.com/en/docs/ecmwf-api"],
        "reviewed_date": REVIEWED_DATE,
    },
}

_COMPONENTS = (
    ("canvas", "可着色云层系数", 0.70,
     "根据本地及周围约 25 公里的中高云量构造；较少的可着色云会限制云彩晚霞指数。少量低云也可贡献。"),
    ("light_corridor", "夕阳入射通道系数", 0.80,
     "根据日落方向约 40、100、180 公里采样处的低中云构造；较低表示程序认为光线更可能受到遮挡。"),
    ("local_view", "本地低云遮挡系数", 1.0,
     "根据观察点低云量构造；较低表示低云遮挡更强，接近 1 表示这一项衰减较小。"),
    ("precipitation_factor", "降水衰减系数", 1.0,
     "根据本地每小时降水量输入构造；降水越多，这个乘数越低；1 表示本项没有施加衰减。"),
    ("transparency", "空气透明度系数", 1.0,
     "优先使用模型能见度，缺失时使用湿度与低云代理或未知资料折扣；接近 1 不等于实测空气完全透明。"),
)
_WEATHER_KEYS = ("cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high",
                 "precipitation", "relative_humidity_2m", "visibility")
_PROFILE_KEYS = {"canvas": "canvas", "light_corridor": "corridor", "local_view": "view",
                 "precipitation_factor": "rain", "transparency": "transparency"}


def _profile_metadata(model, result=None):
    """Read the exact saved profile; only metadata-free legacy rows use v2 defaults.

    A partially saved profile is not silently completed with today's defaults.
    This preserves the distinction between a known legacy formula and damaged
    or incomplete user-configured metadata.
    """
    saved, origin = None, "legacy_default_interpretation"
    for container, source in ((_mapping(model), "model_snapshot"),
                              (_mapping(result), "result_snapshot")):
        candidate = container.get("scoring_profile")
        if isinstance(candidate, Mapping) and candidate:
            saved, origin = dict(candidate), source
            break
    if saved is None:
        return {"snapshot": None, "name": "默认(旧记录)", "id": None, "hash": None,
                "saved": False, "origin": origin,
                "exponents": {key: exponent for key, _, exponent, _ in _COMPONENTS},
                "weights_pct": {key: None for key, _, _, _ in _COMPONENTS}}
    saved_exponents = _mapping(saved.get("exponents"))
    saved_weights = _mapping(saved.get("weights_pct"))
    def pick(values, component):
        value = values.get(_PROFILE_KEYS[component], values.get(component))
        return value if _finite(value) and value >= 0 else None
    return {"snapshot": saved, "name": str(saved.get("name") or "未命名评分方案"),
            "id": saved.get("id"), "hash": saved.get("profile_sha256"),
            "saved": True, "origin": origin,
            "exponents": {key: pick(saved_exponents, key) for key, _, _, _ in _COMPONENTS},
            "weights_pct": {key: pick(saved_weights, key) for key, _, _, _ in _COMPONENTS}}


def _profile_text(profile):
    text = f"评分方案“{profile['name']}”"
    if not profile["saved"]:
        text += "，原结果未保存方案快照，按旧版默认公式解释"
    return text


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def forecast_horizon_note(lead_days):
    """Describe date lead supplied by the caller; never infer from wall-clock time.

    ``0`` means the reference local calendar date, ``1`` the next local date.
    These are qualitative usage bands, not calibrated confidence categories.
    """
    if not _finite(lead_days):
        return "未保存提前天数；请结合资料的生成时间判断预报时效，不能据此给出可信度百分比。"
    if lead_days < 0:
        return "该日期早于参考日，属于历史结果；应按保存的预报发布时间或重建来源解读。"
    if lead_days <= 2:
        return "未来 0–2 天可用于较近的观赏计划；局地云缝仍会变化，建议日落前再次更新并查看天空。"
    if lead_days <= 4:
        return "提前 3–4 天主要看趋势；云区边缘与到达时刻仍可能调整，接近目标日期时需要复查。"
    if lead_days <= 7:
        return "提前 5–7 天只适合筛选可能值得关注的日期，云量和云缝位置的不确定性较高；不能据此承诺当晚颜色或出现时刻。"
    return "超过一周的结果仅作较远期天气趋势参考，局地晚霞条件需要在临近日落时重新评估。"


def _lead_days(model, result):
    for container in (model, _mapping(result)):
        for key in ("lead_days", "forecast_lead_days"):
            if _finite(container.get(key)):
                return container[key]
    return None


def _median(values):
    available = [value for value in values if _finite(value)]
    return statistics.median(available) if available else None


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _timeline(model):
    return [entry for entry in (model.get("timeline") or []) if isinstance(entry, Mapping)]


def _weather_medians(model):
    rows = [_mapping(entry.get("center_weather")) for entry in _timeline(model)]
    return {key: _median(row.get(key) for row in rows) for key in _WEATHER_KEYS}


def _spatial_cloud_summary(model):
    """Median over times of each time's mean across available named points."""
    roles = {point.get("name"): point.get("role") for point in (model.get("grid_points") or [])
             if isinstance(point, Mapping)}
    groups = {"canvas": [], "corridor": []}
    for entry in _timeline(model):
        by_role = {"canvas": [], "corridor": []}
        for point in (entry.get("spatial_weather") or []):
            if not isinstance(point, Mapping):
                continue
            name = point.get("point")
            role = roles.get(name)
            # Saved files may omit grid metadata; names have a stable core format.
            if role is None and isinstance(name, str):
                role = "corridor" if name.startswith("ray") else "canvas" if name in (
                    "center", "sunward25", "antisun25", "cross_left25", "cross_right25") else None
            if role in by_role:
                by_role[role].append(_mapping(point.get("weather")))
        for role, rows in by_role.items():
            if rows:
                groups[role].append({key: statistics.mean(values) if values else None
                                     for key in _WEATHER_KEYS
                                     for values in [[row.get(key) for row in rows if _finite(row.get(key))]]})
    return {role: {key: _median(row.get(key) for row in rows) for key in _WEATHER_KEYS}
            for role, rows in groups.items() if rows}


def _factor_values(model):
    saved = _mapping(model.get("components"))
    entries = _timeline(model)
    return {key: saved.get(key) if _finite(saved.get(key)) else
            _median(_mapping(entry.get("components")).get(key) for entry in entries)
            for key, _, _, _ in _COMPONENTS}


def _fmt(value, decimals=1):
    return f"{value:.{decimals}f}" if _finite(value) else "缺失"


def _cloud_text(weather):
    parts = []
    for key, label in (("cloud_cover_low", "低云"), ("cloud_cover_mid", "中云"),
                       ("cloud_cover_high", "高云")):
        if _finite(weather.get(key)):
            parts.append(f"{label} {_fmt(weather[key])}%")
    return "、".join(parts)


def _transparency_sources(model):
    return {entry.get("components", {}).get("transparency_source")
            for entry in _timeline(model) if isinstance(entry.get("components"), Mapping)} - {None}


def _utc_stamp(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc).isoformat() if stamp.tzinfo is not None else None
    except ValueError:
        return None


def cloud_comparison_rows(result):
    """Observed-point window medians and comparison context from saved data.

    These are not region-wide cloud fields. ``valid_times_utc`` lists only
    actual saved timeline times, so a caller can expose unequal windows.
    """
    result = _mapping(result)
    rows = []
    for model in (result.get("models") or []):
        if not isinstance(model, Mapping):
            continue
        model_id = str(model.get("model") or model.get("model_id") or "unknown")
        times = [_utc_stamp(entry.get("time_utc") or entry.get("time_local"))
                 for entry in _timeline(model)]
        rows.append({"model_id": model_id,
                     "name": MODEL_CATALOG.get(model_id, {}).get("name", model_id),
                     **_weather_medians(model), "source": model.get("source") or result.get("source"),
                     "run_initialization_utc": _utc_stamp(model.get("run_initialization_utc")),
                     "valid_times_utc": sorted({value for value in times if value is not None}),
                     "timeline_count": len(times), "unparseable_time_count": sum(value is None for value in times)})
    return rows


def explain_cloud_differences(result):
    """Explain cloud columns, spatial factors and evidenced model differences.

    No forecast is designated more accurate from its cloud amount or score.
    Initialization/source/valid-time equality is checked before describing
    model differences as an equal-context comparison.
    """
    result = _mapping(result)
    rows = cloud_comparison_rows(result)
    if not rows:
        return "没有保存可比较的模型云量；缺失资料不能解释为无云。"
    detail = "；".join(f"{row['name']}：{_cloud_text(row) or '分层云量缺失'}" for row in rows)
    parts = ["云量表显示的是观察点在日落前后约 1 小时窗口内的各层云量时间中位值。" + detail + "。"]
    if len(rows) > 1:
        sources = {row["source"] for row in rows if row["source"]}
        if len(sources) == 1 and all(row["source"] for row in rows):
            parts.append("已核对：各行使用相同资料来源类型（" + str(next(iter(sources))) + "）。")
        elif len(sources) > 1:
            parts.append("资料来源类型不同，可能混有实时预报、固定批次预报或天气重建，不宜将差值直接作为相同来源的模型分歧。")
        else:
            parts.append("部分来源类型未保存，无法确认各行来源一致。")
        signatures = [tuple(row["valid_times_utc"]) for row in rows]
        if all(signatures) and len(set(signatures)) == 1 and not any(row["unparseable_time_count"] for row in rows):
            parts.append(f"已核对：各行使用相同的 {len(signatures[0])} 个有效时刻。")
        elif all(signatures) and len(set(signatures)) > 1:
            parts.append("各行保存的有效时刻或窗口不完全相同，时间取样差异也会影响云量中位值；需先对齐时刻再做严格比较。")
        else:
            parts.append("部分有效时刻未保存或无法解析，无法确认云量窗口完全一致。")
        initializations = {row["run_initialization_utc"] for row in rows if row["run_initialization_utc"]}
        if len(initializations) == 1 and all(row["run_initialization_utc"] for row in rows):
            parts.append("已核对：各行初始化时刻相同（" + next(iter(initializations)) + "）。")
        elif len(initializations) > 1:
            parts.append("各模型初始化时刻不同，更新批次也可能造成差异。")
        else:
            parts.append("初始化时刻记录不完整，尤其是实时接口可能拼接不同批次，不能确认同一 run；资料抓取时间不等于模型初始化时间。")
    zero_rows = [row for row in rows if all(_finite(row.get(key)) and row[key] < 0.05
                 for key in ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"))]
    nonzero_rows = [row for row in rows if any(_finite(row.get(key)) and row[key] >= 0.05
                    for key in ("cloud_cover_mid", "cloud_cover_high"))]
    if zero_rows and nonzero_rows:
        parts.append("本次有模型的中心三层云量都显示为 0，另有模型预报少量中云或高云。这表示保存的分层云量输入存在差别，本身不能证明哪一个更准确。")
    parts.extend([
        "显示为 0 可能是取整后的很小数值，或窗口中位值为 0；不能据此断言整段时间、整个巴塞尔及周边都没有云。",
        "评分使用中心加周边和日落方向共 14 个空间采样点，并在多个时刻计算后汇总；因此中心云量表不会单独决定可着色云层系数或综合指数。",
        "不同模型的网格位置、地形表示、云物理方案和资料同化会不同；低/中/高云的高度界限也可能因模型及数据产品而异，不能直接当作完全相同的三层实体。",
        "三层云可在垂直方向重叠，各层百分比不能直接相加成总云量，三层之和也可能超过 100%。云量是覆盖比例，不能单独代表云层光学厚度、透光性或晚霞颜色。",
        "判断哪套输入更接近实况，需要同地点同时间的天空照片、卫星或其他观测，不能以某行云量更高或晚霞指数更高为依据。",
    ])
    return "\n".join(parts)


def explain_model(model_result, result=None):
    """Explain one saved per-model result using its actual inputs only.

    ``forecast_weather_summary`` is plain Chinese text. ``components`` carries
    raw unitless factors, their exponents and display text, never cloud percent
    or event probability. Extra structured medians support richer UI views.
    """
    model = _mapping(model_result)
    model_id = str(model.get("model") or model.get("model_id") or "unknown")
    catalog = MODEL_CATALOG.get(model_id, {
        "name": model_id, "provider": "未收录的天气数据提供方",
        "nominal_resolution": "未收录", "horizon": "请查阅该模型说明",
        "geographical_focus": "未收录", "benefits": [], "limitations": [],
        "source_urls": [], "reviewed_date": REVIEWED_DATE,
    })
    name = catalog["name"]
    weather = _weather_medians(model)
    spatial = _spatial_cloud_summary(model)
    factors = _factor_values(model)
    profile = _profile_metadata(model, result)
    score = model.get("score")
    drivers, limitations, component_rows = [], [], []
    for key, label, _, meaning in _COMPONENTS:
        value = factors[key]
        exponent = profile["exponents"][key]
        weight = profile["weights_pct"][key]
        display = f"{value:.3f}" if _finite(value) else "缺失"
        component_rows.append({"key": key, "label": label, "value": value,
                               "display_value": display, "unit": "无量纲系数",
                               "exponent": exponent, "weight_pct": weight,
                               "relative_share_pct": weight,
                               "effective_multiplier": value ** exponent if _finite(value) and value >= 0 and _finite(exponent) else None,
                               "exponent_source": profile["origin"], "meaning": meaning})
        if exponent == 0:
            drivers.append(f"{label}的本次方案权重为 0，不参与评分乘积；保留该天气输入供查看。")
    active = {key: _finite(exponent) and exponent > 0 for key, exponent in profile["exponents"].items()}

    base = (f"{name} 的天气输入经本程序的{_profile_text(profile)}，得到 {_fmt(score)}/100 的观赏条件指数。"
            if _finite(score) else f"{name} 本次没有可用指数，不能解释成低分或晴天。")
    summary = base + "这不是气象机构发布的晚霞评分，也不是晚霞概率。"
    if not _finite(score):
        reason = model.get("error") or model.get("reason")
        drivers.append("数据或覆盖不足，未计算可用指数。" + (f" 原因：{reason}" if reason else ""))
    else:
        canvas = factors.get("canvas")
        if _finite(canvas) and active["canvas"]:
            if canvas < 0.35:
                drivers.append("可着色云层系数较低：本程序在本地及周边采样中识别到的云层素材偏少，是本次指数的一项明显限制。")
            elif canvas >= 0.70:
                drivers.append("可着色云层系数较高：输入中的本地及周边云层较符合程序设定的着色条件，为指数提供支持。")
            else:
                drivers.append("可着色云层系数处于中间水平，对指数形成一定限制。")
        corridor = factors.get("light_corridor")
        if _finite(corridor) and active["light_corridor"]:
            drivers.append("夕阳方向的低中云输入对应较大的入射通道衰减。" if corridor < 0.55 else
                           "夕阳方向的入射通道系数较高，这一项衰减相对较小。" if corridor >= 0.80 else
                           "夕阳方向的入射通道仍有一定衰减。")
        view = factors.get("local_view")
        if _finite(view) and active["local_view"]:
            drivers.append("本地低云较强地压低了可见性系数。" if view < 0.60 else
                           "本地低云遮挡系数接近 1，这一项对指数的压低较小。" if view >= 0.90 else
                           "本地低云带来一定遮挡衰减。")
        rain = factors.get("precipitation_factor")
        if _finite(rain) and active["precipitation_factor"]:
            drivers.append("本地降水输入使指数受到明显衰减。" if rain < 0.80 else
                           "降水衰减系数接近 1，降水不是本次明显的限制项。")

    sources = _transparency_sources(model)
    visibility = weather.get("visibility")
    if "humidity_lowcloud_proxy_missing_visibility" in sources:
        drivers.append("部分或全部时刻缺少能见度：透明度使用湿度与低云代理，并施加程序设定的折扣。")
        limitations.append("湿度与低云代理不是能见度观测，也不能验证实际空气透明度。")
    if sources.intersection({"unknown_discount", "unknown", "unknown_neutral_discount"}):
        limitations.append("部分或全部时刻连湿度代理也不足，透明度使用未知资料折扣。")
    if sources == {"visibility"}:
        drivers.append("透明度项使用该天气模型给出的能见度；它仍是预报输入，不是现场实测。")
    elif not sources and not _finite(visibility):
        limitations.append("保存结果没有能见度或透明度来源记录，无法核实这一项的具体依据。")

    cloud_text = _cloud_text(weather)
    weather_summary = ("日落前后约 1 小时窗口内，观察点预报云量中位值：" + cloud_text + "。"
                       if cloud_text else "保存结果缺少观察点的分层云量，无法说明本次具体云量。")
    if _finite(weather.get("precipitation")):
        weather_summary += f" 每小时降水量输入中位值 {_fmt(weather['precipitation'], 2)} mm。"
    if _finite(weather.get("relative_humidity_2m")):
        weather_summary += f" 近地面相对湿度中位值 {_fmt(weather['relative_humidity_2m'])}%。"
    weather_summary += (f" 能见度中位值 {_fmt(visibility / 1000)} km。" if _finite(visibility)
                        else " 能见度资料缺失。")
    if spatial.get("canvas"):
        text = _cloud_text(spatial["canvas"])
        if text:
            drivers.append("本地及周围约 25 公里采样的分层云量（各时刻空间均值的时间中位值）：" + text + "。")
    if spatial.get("corridor"):
        text = _cloud_text(spatial["corridor"])
        if text:
            drivers.append("日落方向采样的分层云量（各时刻空间均值的时间中位值）：" + text + "。")
    if model.get("status") == "partial":
        limitations.append("本次时间或空间覆盖不完整；核心程序会将可用但不完整的日指数限制在 60 以内。")
    lead_days = _lead_days(model, result)
    if model_id == "ecmwf_ifs":
        limitations.append(forecast_horizon_note(lead_days))
    if any(value is None for value in factors.values()):
        limitations.append("部分计算系数没有保存，缺失部分不能据此解释。")
    if any(value is None for value in profile["exponents"].values()):
        limitations.append("方案快照缺少部分有效指数，不能确认这些项对本次评分的影响；未用默认值补齐。")
    if not profile["saved"]:
        limitations.append("旧记录未保存评分方案元数据；这里使用旧版默认指数解释，未给旧结果补造方案ID、参数摘要或方案快照。")
    exponent_detail = "、".join(f"{label} {_fmt(profile['exponents'][key], 3)}"
                                 for key, label, _, _ in _COMPONENTS)
    limitations.extend([
        "五项系数均按本次方案的指数参与乘积：" + exponent_detail + "。系数及其相对权重不是各项加分占比或独立发生概率。",
        "表内为各项在窗口内的中位值；分别取中位值后再相乘，不一定重现逐时指数的中位值。",
        "云量不能说明云层光学厚度；程序没有完整计算气溶胶、真实地形遮光与卫星实况。",
        "这套指数侧重云彩着色；少云时指数低，也仍可能出现好看的晴空渐变色。",
    ])
    limitations.extend(catalog.get("limitations", []))
    for warning in (model.get("warnings") or []):
        if isinstance(warning, str) and warning not in limitations:
            limitations.append(warning)
    return {"model_id": model_id, "name": name, "summary": summary, "drivers": drivers,
            "limitations": limitations, "components": component_rows,
            "forecast_weather_summary": weather_summary, "weather_medians": weather,
            "spatial_cloud_summary": spatial, "catalog": catalog,
            "scoring_profile": profile["snapshot"], "scoring_profile_name": profile["name"],
            "scoring_profile_id": profile["id"], "scoring_profile_sha256": profile["hash"],
            "scoring_profile_saved": profile["saved"], "scoring_profile_origin": profile["origin"],
            "weights_pct": profile["weights_pct"], "exponents": profile["exponents"],
            "lead_days": lead_days, "horizon_note": forecast_horizon_note(lead_days)}


def explain_ensemble(result):
    """Chinese paragraph explaining the ensemble median and evidenced contrasts."""
    result = _mapping(result)
    available = [model for model in (result.get("models") or []) if isinstance(model, Mapping)
                 and _finite(model.get("score")) and model.get("status") not in ("error", "failed")]
    if not available:
        return "本次没有可用模型指数，无法计算综合结果；缺失资料不代表没有晚霞。"
    ordered = sorted(available, key=lambda model: model["score"])
    values = [model["score"] for model in ordered]
    median = statistics.median(values)
    names = [MODEL_CATALOG.get(str(model.get("model")), {}).get("name", str(model.get("model", "未知模型")))
             for model in ordered]
    detail = "、".join(f"{name} {_fmt(value)}" for name, value in zip(names, values))
    text = f"各模型指数为 {detail}；排序后的中位数为 {_fmt(median)}/100，作为综合指数。"
    profiles = [_profile_metadata(model, result) for model in ordered]
    signatures = [tuple(profile["exponents"].get(key) for key, _, _, _ in _COMPONENTS) for profile in profiles]
    same_profile = len(set(signatures)) == 1 and all(_finite(value) for value in signatures[0])
    if same_profile:
        text += "本次使用" + _profile_text(profiles[0]) + "。"
    else:
        text += "各模型保存的评分方案不同或方案元数据不完整；综合结果可能混合了天气输入与参数设置差异，不能视为同一评分公式下的纯模型比较。"
    if len(available) == 1:
        text += "目前只有 1 个可用模型，不能评估模型之间的分歧。"
    else:
        text += (f"本次范围为 {_fmt(min(values))}–{_fmt(max(values))}，只表示这些模型算出的最小值至最大值，"
                 "不是置信区间，也不是晚霞概率。")
        low, high = ordered[0], ordered[-1]
        low_ex, high_ex = explain_model(low, result), explain_model(high, result)
        low_factors, high_factors = _factor_values(low), _factor_values(high)
        canvas_diff = high_factors.get("canvas") is not None and low_factors.get("canvas") is not None and abs(high_factors["canvas"] - low_factors["canvas"]) >= 0.15
        spatial_available = bool(high_ex["spatial_cloud_summary"].get("canvas") and low_ex["spatial_cloud_summary"].get("canvas"))
        high_cloud = high_ex["spatial_cloud_summary"]["canvas"] if spatial_available else high_ex["weather_medians"]
        low_cloud = low_ex["spatial_cloud_summary"]["canvas"] if spatial_available else low_ex["weather_medians"]
        evidence = []
        if canvas_diff and _cloud_text(high_cloud) and _cloud_text(low_cloud):
            where = "本地及周边采样" if spatial_available else "观察点"
            evidence.append(f"较高指数的 {high_ex['name']} 在{where}给出 {_cloud_text(high_cloud)}；"
                            f"较低指数的 {low_ex['name']} 给出 {_cloud_text(low_cloud)}，两者的可着色云层系数也有差别")
        if evidence:
            text += "本次已保存的输入显示：" + "；".join(evidence) + "。这是可以核对的输入差别，尚不能判断哪一个更接近实况。"
        else:
            text += "现有资料不足以将指数差异可靠地归因于某个具体云层；需要结合分层云量或临近实况核对。"
    requested = result.get("models_requested")
    if _finite(requested) and requested > len(available):
        text += f"有 {int(requested) - len(available)} 个请求模型缺失，未将它们补成低分。"
    text += ("这里采用同一套本地公式处理天气模型的输入；" if same_profile else "这里分别按照保存的方案处理天气模型的输入；")
    text += "模型给的是天气预报，晚霞指数由本程序计算。"
    model_ids = {str(model.get("model") or model.get("model_id")) for model in available}
    families = {MODEL_CATALOG[model_id]["family"] for model_id in model_ids if model_id in MODEL_CATALOG}
    if families == {"ICON"} and all(model_id in MODEL_CATALOG for model_id in model_ids):
        text += "本次可用模型均属于 ICON 体系"
        if {"icon_d2", "icon_eu"}.issubset(model_ids):
            text += "，其中 ICON-D2 和 ICON-EU 来自 DWD"
        text += "；模型之间有相关性，多模型结果不等于独立验证。"
    elif families == {"IFS"} and all(model_id in MODEL_CATALOG for model_id in model_ids):
        text += "本次使用 ECMWF 的 IFS 体系输入；它可用于一周趋势，但并不是多个独立模型的交叉验证。"
    elif {"ICON", "IFS"}.issubset(families):
        text += "本次包含 ICON 与 IFS 两个体系的输入；不同体系仍可能受到共同天气误差影响，模型数量不等于独立验证次数。"
    else:
        text += "可用模型之间可能有相关性；仅凭模型数量不能判断可靠程度。"
    if _finite(_lead_days({}, result)):
        text += forecast_horizon_note(_lead_days({}, result))
    return text + "\n\n" + explain_cloud_differences(result)


def compact_model_text(model_result, result=None):
    """Short main-view explanation; numerical/profile metadata stays in detailed API.

    The saved active exponents select which observed factors matter most.  Only
    their qualitative effect is displayed, without exposing tuning or audit
    details. Missing inputs never become an assertion about actual clear skies.
    """
    model = _mapping(model_result)
    model_id = str(model.get("model") or model.get("model_id") or "未知模型")
    name = MODEL_CATALOG.get(model_id, {}).get("name", model_id)
    score = model.get("score")
    if not _finite(score) or model.get("status") in ("error", "failed"):
        return f"{name} · 资料不足\n天气数据暂不完整，暂时无法判断。"

    judgment = ("值得关注" if score >= 65 else "有机会" if score >= 45 else
                "条件有限" if score >= 25 else "条件较弱")
    lines = [f"{name} {_fmt(score)}/100 · {judgment}"]
    factors = _factor_values(model)
    profile = _profile_metadata(model, result)
    sources = _transparency_sources(model)
    weather = _weather_medians(model)
    candidates, missing_basis, low_canvas_reason = [], False, None
    for key, _, _, _ in _COMPONENTS:
        exponent = profile["exponents"].get(key)
        if not _finite(exponent):
            missing_basis = True
            continue
        if exponent <= 0:
            continue
        value = factors.get(key)
        if not _finite(value) or not 0 <= value <= 1:
            missing_basis = True
            continue
        if key == "canvas":
            reason = ("可着色的云层偏少，仍可能有晴空渐变。" if value < 0.35 else
                      "预报有适合着色的云层。" if value >= 0.70 else
                      "可着色的云层条件一般。")
            if value < 0.35:
                low_canvas_reason = reason
        elif key == "light_corridor":
            reason = ("日落方向的云层遮光较明显。" if value < 0.55 else
                      "日落方向的光照通道较通畅。" if value >= 0.80 else
                      "日落方向仍有一些云层遮光。")
        elif key == "local_view":
            reason = ("本地低云遮挡较多。" if value < 0.60 else
                      "本地低云遮挡较少。" if value >= 0.90 else
                      "本地低云带来一些遮挡。")
        elif key == "precipitation_factor":
            reason = ("降水降低了观赏条件。" if value < 0.80 else
                      "降水影响较小。" if value >= 0.98 else
                      "有少量降水影响。")
        else:
            if sources == {"visibility"} or (not sources and _finite(weather.get("visibility"))):
                reason = ("预报能见度偏低。" if value < 0.65 else
                          "预报能见度较好。" if value >= 0.90 else
                          "预报能见度带来一些限制。")
            elif value < 0.90:
                reason = "通透性的粗略估计压低了结果。"
            else:
                # A fallback near 1 is not evidence of transparent air.
                continue
        impact = -exponent * math.log(max(value, 1e-12))
        candidates.append((impact, reason))
    candidates.sort(key=lambda item: item[0], reverse=True)
    reasons = [reason for _, reason in candidates[:3]]
    if low_canvas_reason and low_canvas_reason not in reasons:
        reasons = reasons[:2] + [low_canvas_reason]
    lines.extend("• " + reason for reason in reasons)

    notices = []
    if model.get("status") == "partial":
        notices.append("部分时空资料缺失")
    if sources.intersection({"unknown_discount", "unknown", "unknown_neutral_discount"}):
        notices.append("能见度与湿度不足，通透性仅作粗略估计")
    elif "humidity_lowcloud_proxy_missing_visibility" in sources:
        notices.append("能见度缺失，通透性仅作粗略估计")
    elif not sources and not _finite(weather.get("visibility")):
        notices.append("能见度依据未保存")
    if missing_basis:
        notices.append("部分判断依据不完整")
    if notices:
        lines.append("提示：" + "；".join(notices) + "。")
    return "\n".join(lines)


def compact_ensemble_text(result):
    """At most two lines of model availability, median, range and a short caveat."""
    result = _mapping(result)
    models = [model for model in (result.get("models") or []) if isinstance(model, Mapping)]
    available = [model for model in models if _finite(model.get("score"))
                 and model.get("status") not in ("error", "failed")]
    requested = result.get("models_requested")
    requested = max(len(models), int(requested)) if _finite(requested) and requested >= 0 else len(models)
    count = len(available)
    if not count:
        count_text = f"0/{requested}" if requested else "0"
        return f"{count_text} 个模型有效 · 资料不足\n天气数据暂未齐全，请稍后重试。"
    values = [model["score"] for model in available]
    first = (f"{count}/{requested} 个模型有效 · 中位数 {_fmt(statistics.median(values))}/100"
             f" · 范围 {_fmt(min(values))}–{_fmt(max(values))}")
    notices = []
    if count == 1:
        notices.append("仅一个模型，暂不能比较分歧")
    elif max(values) - min(values) >= 20:
        notices.append("模型分歧较大，临近日落再看")
    else:
        notices.append("本次模型结果较接近")
    if count < requested or result.get("status") == "partial" or any(model.get("status") == "partial" for model in available):
        notices.append("部分资料缺失")
    return first + "\n" + "；".join(notices) + "。"

