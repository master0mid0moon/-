"""Named, reproducible sensitivity profiles for the sunset suitability score.

The five percentages are relative multiplicative importance, not additive score
points or calibrated probability contributions. Each exponent equals4.5*w/100.
The canonical recommended profile retains the original arithmetic exactly.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
import unicodedata
from pathlib import Path

from history_store import default_history_path

SCHEMA_VERSION = 1
FACTOR_KEYS = ("canvas", "corridor", "view", "rain", "transparency")
COMPONENT_KEYS = {"canvas": "canvas", "corridor": "light_corridor", "view": "local_view", "rain": "precipitation_factor", "transparency": "transparency"}
FACTOR_LABELS = {"canvas": "可着色云层", "corridor": "夕阳入射通道", "view": "本地低云遮挡", "rain": "降水", "transparency": "空气透明度"}
DEFAULT_EXPONENTS = {"canvas": 0.70, "corridor": 0.80, "view": 1.0, "rain": 1.0, "transparency": 1.0}
EXPONENT_TOTAL = 4.5
DEFAULT_WEIGHTS = {key: DEFAULT_EXPONENTS[key] / EXPONENT_TOTAL * 100 for key in FACTOR_KEYS}
DEFAULT_PROFILE_NAME = "推荐默认"
MIN_SHARE, MAX_SHARE = 5.0, 50.0
FORMULA_SEMANTICS = "relative_multiplicative_exponents_not_additive_points"
_OBSERVATION_KEYS = {"observation_label", "observation_labels", "observation", "feedback", "feedback_history", "latest_quality", "quality_label", "positive_label", "hit_at_45"}


def _canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def _name(value):
    if not isinstance(value, str):
        raise ValueError("方案名称必须为文本。")
    value = unicodedata.normalize("NFC", value.strip())
    if not value or len(value) > 80 or any(ord(char) < 32 for char in value):
        raise ValueError("方案名称须为1–80个不含控制字符的文字。")
    return value


def _profile_id(name):
    return "profile_" + hashlib.sha256(name.casefold().encode("utf-8")).hexdigest()[:16]


def _weights(weights, normalize):
    if not isinstance(weights, dict) or set(weights) != set(FACTOR_KEYS):
        raise ValueError("权重必须且只能包含canvas、corridor、view、rain、transparency五项。")
    values = {}
    for key in FACTOR_KEYS:
        value = weights[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{FACTOR_LABELS[key]}权重必须为大于0的有限数值。")
        values[key] = float(value)
    try:
        total = math.fsum(values.values())
    except OverflowError as exc:
        raise ValueError("权重总和过大。") from exc
    if not math.isfinite(total):
        raise ValueError("权重总和必须为有限数值。")
    if not normalize and not math.isclose(total, 100.0, rel_tol=0, abs_tol=1e-7):
        raise ValueError("占比总和必须为100%；可先进行归一化。")
    # A saved canonical vector must round-trip byte-for-byte; re-normalizing
    # an already-normalized vector can introduce floating-point checksum drift.
    shares = {key: values[key] / total * 100 for key in FACTOR_KEYS} if normalize else values
    if any(value < MIN_SHARE - 1e-9 or value > MAX_SHARE + 1e-9 for value in shares.values()):
        raise ValueError("归一化后，每项占比须在5%至50%之间；不能关闭某项或让单项主导全部评分。")
    same_as_default = all(math.isclose(shares[key], DEFAULT_WEIGHTS[key], rel_tol=0, abs_tol=1e-9) for key in FACTOR_KEYS)
    if same_as_default:
        return dict(DEFAULT_WEIGHTS), dict(DEFAULT_EXPONENTS), True
    # Keep sufficient precision for deterministic JSON round-trips. Residual
    # floating error is harmless; all exponents use these saved exact shares.
    exponents = {key: EXPONENT_TOTAL * shares[key] / 100 for key in FACTOR_KEYS}
    return shares, exponents, False


def _build(name, weights, *, normalize, builtin=False):
    shares, exponents, recommended = _weights(weights, normalize)
    parameters = {"schema_version": SCHEMA_VERSION, "weights_pct": shares, "exponents": exponents, "formula_semantics": FORMULA_SEMANTICS}
    return {**parameters, "id": "default" if builtin else _profile_id(name), "name": name,
            "profile_sha256": _canonical_hash(parameters), "is_default": builtin,
            "uses_default_formula": recommended}


def default_profile():
    """Return a fresh canonical default; callers cannot mutate global defaults."""
    return _build(DEFAULT_PROFILE_NAME, DEFAULT_WEIGHTS, normalize=False, builtin=True)


def make_profile(name, weights, normalize=True):
    name = _name(name)
    if name.casefold() == "default" or name == DEFAULT_PROFILE_NAME:
        raise ValueError("推荐默认方案为只读，请给DIY方案使用其他名称。")
    return _build(name, weights, normalize=normalize)


def validate_profile(profile):
    """Canonicalize a complete/minimal JSON profile and reject stale hashes.

    Minimal custom input may contain just name and weights_pct. Complete saved
    profiles additionally have their supplied identity, exponents and checksum
    checked. The builtin default cannot be renamed or given different shares.
    """
    if not isinstance(profile, dict):
        raise ValueError("评分方案必须为JSON对象。")
    if profile.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ValueError("不支持该评分方案版本。")
    name = _name(profile.get("name", DEFAULT_PROFILE_NAME if profile.get("id") == "default" else ""))
    builtin = profile.get("id") == "default"
    if builtin:
        if name != DEFAULT_PROFILE_NAME:
            raise ValueError("推荐默认方案不可重命名。")
        canonical = _build(name, profile.get("weights_pct", DEFAULT_WEIGHTS), normalize=False, builtin=True)
        if not canonical["uses_default_formula"]:
            raise ValueError("推荐默认方案不可修改权重，请另存DIY方案。")
    else:
        canonical = make_profile(name, profile.get("weights_pct"), normalize=False)
    if "id" in profile and profile["id"] != canonical["id"]:
        raise ValueError("评分方案ID与名称不匹配。")
    if "formula_semantics" in profile and profile["formula_semantics"] != FORMULA_SEMANTICS:
        raise ValueError("评分方案的公式语义不受支持。")
    if "is_default" in profile and profile["is_default"] is not canonical["is_default"]:
        raise ValueError("评分方案默认标记无效。")
    if "uses_default_formula" in profile and profile["uses_default_formula"] is not canonical["uses_default_formula"]:
        raise ValueError("评分方案公式标记与占比不匹配。")
    if "exponents" in profile:
        supplied = profile["exponents"]
        if not isinstance(supplied, dict) or set(supplied) != set(FACTOR_KEYS):
            raise ValueError("评分方案指数参数不完整。")
        for key in FACTOR_KEYS:
            value = supplied[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not math.isclose(value, canonical["exponents"][key], rel_tol=0, abs_tol=1e-10):
                raise ValueError("评分方案指数与占比不匹配。")
    if "profile_sha256" in profile and profile["profile_sha256"] != canonical["profile_sha256"]:
        raise ValueError("评分方案校验值不匹配；请通过程序重新保存修改后的方案。")
    return canonical


def resolve_profile(profile=None, profile_file=None):
    if profile is not None and profile_file is not None:
        raise ValueError("profile和profile_file不能同时指定。")
    return load_profile_file(profile_file) if profile_file is not None else validate_profile(profile) if profile is not None else default_profile()


def effective_formula_sha256(base_formula_sha256, profile=None):
    profile = resolve_profile(profile)
    return base_formula_sha256 if profile["uses_default_formula"] else _canonical_hash({"base_formula_sha256": base_formula_sha256, "profile_sha256": profile["profile_sha256"], "formula_semantics": FORMULA_SEMANTICS})


def profile_metadata(base_formula_sha256, profile=None):
    profile = resolve_profile(profile)
    return {"scoring_profile": copy.deepcopy(profile), "scoring_profile_sha256": profile["profile_sha256"],
            "base_formula_sha256": base_formula_sha256, "formula_sha256": effective_formula_sha256(base_formula_sha256, profile)}


def compute_score(components, profile=None):
    """Compute the unrounded multiplicative score using saved factor values.

    Accepts the original core component names, plus corridor/view/rain aliases.
    Missing/nonfinite/out-of-range factors raise; DIY never fills missing data.
    """
    profile = resolve_profile(profile)
    if not isinstance(components, dict):
        raise ValueError("评分因子必须为字典。")
    values = {}
    for key in FACTOR_KEYS:
        value = components.get(COMPONENT_KEYS[key], components.get(key))
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"{FACTOR_LABELS[key]}系数必须为0–1有限数值；缺失资料不能通过调权重补齐。")
        values[key] = value
    canvas, corridor, view, rain, transparency = (values[key] for key in FACTOR_KEYS)
    if profile["uses_default_formula"]:
        # Preserve the frozen v2.0 operation order and exact default results.
        return 100 * canvas ** 0.70 * corridor ** 0.80 * view * rain * transparency
    exp = profile["exponents"]
    return (100 * canvas ** exp["canvas"] * corridor ** exp["corridor"]
            * view ** exp["view"] * rain ** exp["rain"] * transparency ** exp["transparency"])


def _atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".profile-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return path


def save_profile_file(path, profile):
    """Atomically export a complete validated profile (including default)."""
    return _atomic_json(path, validate_profile(profile))


def load_profile_file(path):
    try:
        profile = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("评分方案文件不是有效UTF-8 JSON。") from exc
    return validate_profile(profile)


class ProfileStore:
    """Per-user named profiles; default and malformed files are never replaced."""
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else default_history_path().parent / "profiles"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.active_path = self.directory / "active.json"
        self.warnings = []

    def _find(self, name_or_id):
        if not isinstance(name_or_id, str):
            raise ValueError("请使用方案名称或ID。")
        if name_or_id in ("default", DEFAULT_PROFILE_NAME):
            return None
        if name_or_id.startswith("profile_") and len(name_or_id) == 24 and all(char in "0123456789abcdef" for char in name_or_id[8:]):
            return self.directory / (name_or_id + ".json")
        return self.directory / (_profile_id(_name(name_or_id)) + ".json")

    def get_profile_path(self, name_or_id):
        return self._find(name_or_id)

    def load(self, name_or_id):
        path = self._find(name_or_id)
        return default_profile() if path is None else load_profile_file(path)

    def save(self, profile):
        profile = validate_profile(profile)
        if profile["is_default"]:
            raise ValueError("推荐默认方案为只读，请另存DIY方案。")
        return save_profile_file(self.directory / (profile["id"] + ".json"), profile)

    def delete(self, name_or_id):
        path = self._find(name_or_id)
        if path is None:
            raise ValueError("推荐默认方案不能删除。")
        active = self.load_active()
        if active["id"] == path.stem:
            raise ValueError("请先切换到其他方案，再删除当前启用方案。")
        path.unlink()

    def list_profiles(self):
        profiles, self.warnings = [default_profile()], []
        for path in sorted(self.directory.glob("profile_*.json")):
            try:
                profile = load_profile_file(path)
                if path.stem != profile["id"] or profile["is_default"]:
                    raise ValueError("文件名与方案ID不匹配。")
                profiles.append(profile)
            except (ValueError, OSError) as exc:
                self.warnings.append(f"{path.name}: {exc}")
        return [profiles[0]] + sorted(profiles[1:], key=lambda item: item["name"].casefold())

    def set_active(self, name_or_id):
        profile = self.load(name_or_id)
        _atomic_json(self.active_path, profile)
        return copy.deepcopy(profile)

    def load_active(self):
        if not self.active_path.exists():
            return default_profile()
        # Corruption is surfaced to the GUI; the bad file remains untouched.
        return load_profile_file(self.active_path)


def _without_observations(value):
    if isinstance(value, dict):
        return {key: _without_observations(item) for key, item in value.items() if key not in _OBSERVATION_KEYS}
    if isinstance(value, list):
        return [_without_observations(item) for item in value]
    return copy.deepcopy(value)


def reweight_result(result, profile):
    """Preview new weights on saved factors without creating an issued forecast.

    Reuses every available saved timeline factor, the original median, and the
    same spatial/time completeness cap. Saved factors are rounded to5 decimals;
    previews of a different profile therefore have that explicit approximation.
    A model without a valid original score/timeline cannot acquire a new score.
    """
    import statistics
    from basel_sunset import FORMULA_SHA256, score_label

    if not isinstance(result, dict):
        raise ValueError("预览需要单日结果字典。")
    profile = resolve_profile(profile)
    preview = _without_observations(result)
    original_profile = result.get("scoring_profile")
    original_default = original_profile is None or resolve_profile(original_profile)["uses_default_formula"]
    original_hash = result.get("scoring_profile_sha256") or (default_profile()["profile_sha256"] if original_profile is None else resolve_profile(original_profile)["profile_sha256"])
    same_profile = original_hash == profile["profile_sha256"]
    metadata = profile_metadata(result.get("base_formula_sha256", FORMULA_SHA256), profile)
    rounded_preview_used = False
    for model in preview.get("models", []):
        saved_model_profile = model.get("scoring_profile", original_profile)
        saved_model_hash = model.get("scoring_profile_sha256") or (resolve_profile(saved_model_profile)["profile_sha256"] if saved_model_profile is not None else default_profile()["profile_sha256"])
        model_same_profile = saved_model_hash == profile["profile_sha256"]
        model.update(copy.deepcopy(metadata))
        if model.get("score") is None:
            continue
        timeline = model.get("timeline")
        if not isinstance(timeline, list) or len(timeline) < 5:
            model.update({"score": None, "status": "error", "label": score_label(None), "error": "已保存的有效时间序列不足，不能可靠预览新权重。"})
            continue
        try:
            partial = model.get("status") == "partial" or len(timeline) < 7
            for item in timeline:
                coverage = item.get("spatial_coverage", {})
                canvas_n, corridor_n = coverage.get("canvas"), coverage.get("corridor")
                ray_counts = coverage.get("ray_counts")
                if not isinstance(canvas_n, int) or not isinstance(corridor_n, int) or canvas_n < 3 or corridor_n < 6 or not isinstance(ray_counts, list) or len(ray_counts) != 3 or any(not isinstance(n, int) or n < 2 for n in ray_counts):
                    raise ValueError("保存的空间覆盖资料不足，不能通过DIY绕过。")
                partial = partial or canvas_n < 5 or corridor_n < 9
                if not model_same_profile:
                    item["score"] = round(compute_score(item["components"], profile), 3)
                item.update(copy.deepcopy(metadata))
            value = statistics.median(item["score"] for item in timeline)
            if partial:
                value = min(value, 60)
            peak = max(timeline, key=lambda item: item["score"])
            # Identical-profile previews retain the already-rounded daily score.
            value = model["score"] if model_same_profile and not partial else round(value, 1)
            model.update({"score": value, "label": score_label(value), "status": "partial" if partial else "ok", "peak_score": peak["score"], "peak_time_local": peak.get("time_local")})
            rounded_preview_used = rounded_preview_used or not model_same_profile
        except (ValueError, KeyError, TypeError) as exc:
            model.update({"score": None, "status": "error", "label": score_label(None), "error": str(exc)})
    scored = [model["score"] for model in preview.get("models", []) if model.get("score") is not None]
    value = round(statistics.median(scored), 1) if scored else None
    preview.update(metadata)
    preview.update({"score": value, "label": score_label(value), "model_min": min(scored) if scored else None,
                    "model_max": max(scored) if scored else None, "models_successful": len(scored),
                    "status": "ok" if scored and all(model.get("status") == "ok" for model in preview.get("models", [])) else "partial" if scored else "error",
                    "source": "reweight_preview", "forecast_timing": "derived_preview_not_issued",
                    "forecast_role": "reweight_preview",
                    "derived_from": {"kind": "saved_factor_reweight_preview", "original_source": result.get("source"),
                                     "original_formula_sha256": result.get("formula_sha256", FORMULA_SHA256),
                                     "original_profile_sha256": original_hash, "original_was_default": original_default,
                                     "uses_rounded_saved_factors": rounded_preview_used, "original_result_sha256": _canonical_hash(_without_observations(result))}})
    preview.setdefault("warnings", []).append("DIY占比为乘法指数的相对重要性，不是加分占比或概率；本结果为已保存天气因子的重算预览，并非重新发布的天气预报。")
    if rounded_preview_used:
        preview["warnings"].append("预览使用已保存的五位小数因子；与用未舍入原始天气重新完整计算相比可能有微小差异。")
    return preview
