"""Persistent, auditable local sunset forecasts and observations.

No data is imported automatically. Pass an explicit SQLite path in tests; the
default is a per-user application-data directory, independent of this program's
installation/extraction folder. Forecast and feedback records are immutable.

The stored suitability score is not a calibrated probability. A forecast saved
before its observation window is distinguished from backtests and manually
imported files. Imports are always marked ``imported_unverified``.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sqlite3
import sys
import threading
import uuid
from datetime import date as Date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
SCHEMA_VERSION = 2
EXCLUDED_OBSERVATION_KEYS = frozenset({
    "observation_label", "observation_labels", "observation", "labels",
    "feedback", "feedback_history", "latest_quality", "quality_label",
    "positive_label", "hit_at_45",
})


def default_history_path() -> Path:
    """Return an OS-appropriate per-user path, without creating anything."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "BaselSunset" / "history.sqlite3"


def _zurich():
    try:
        return ZoneInfo("Europe/Zurich")
    except ZoneInfoNotFoundError as exc:
        raise ValueError("缺少Europe/Zurich时区资料；请运行 python -m pip install tzdata。") from exc


def _day(value):
    if isinstance(value, datetime):
        raise ValueError("date请提供YYYY-MM-DD日期，不要提供datetime。")
    if isinstance(value, Date):
        return value.isoformat()
    return Date.fromisoformat(str(value)).isoformat()


def _utc_time(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("时间必须为带时区的ISO8601文本或datetime。")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("UTC时间必须包含Z或明确时区偏移。")
    return parsed.astimezone(UTC)


def _local_observation_time(value, expected_day):
    """Validate wall-clock time, including DST gaps/ambiguities, then normalize."""
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    zone = _zurich()
    if parsed.tzinfo is None:
        first = parsed.replace(tzinfo=zone, fold=0)
        second = parsed.replace(tzinfo=zone, fold=1)
        restored = first.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
        if restored != parsed:
            raise ValueError("该本地时间因夏令时切换而不存在。")
        if first.utcoffset() != second.utcoffset():
            raise ValueError("该本地时间在夏令时切换时出现两次，请提供+01:00或+02:00。")
        parsed = first
    parsed = parsed.astimezone(zone)
    if parsed.date().isoformat() != expected_day:
        raise ValueError("观察时间在Europe/Zurich时区的日期必须与记录日期一致。")
    if parsed.astimezone(UTC) > datetime.now(UTC) + timedelta(minutes=5):
        raise ValueError("实际观察时间不能在未来。")
    return parsed.isoformat()


def _observation_timing_details(value, expected_day, observed):
    """Normalize optional recorded timing; missing fields remain unknown.

    These are actual observations, not inferred from a saved forecast. An
    untouched form (empty text and ``sky_type='unknown'``) contains no evidence
    and is stored as an empty object, including for an unobserved day.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("timing_details必须为字典或None。")
    time_keys = ("onset_local", "peak_local", "end_local")
    allowed = set(time_keys) | {"colors", "sky_type"}
    if any(key not in allowed for key in value):
        raise ValueError("timing_details包含未知字段。")
    details = {}
    for key in time_keys:
        raw = value.get(key)
        if raw is None or raw == "":
            continue
        if not isinstance(raw, (str, datetime)):
            raise ValueError(f"{key}必须为本地ISO8601时间文本或datetime。")
        if isinstance(raw, str) and len(raw) > 80:
            raise ValueError(f"{key}时间文本过长。")
        details[key] = _local_observation_time(raw, expected_day)
    colors = value.get("colors", "")
    if not isinstance(colors, str) or len(colors) > 100:
        raise ValueError("colors必须为不超过100字符的文本。")
    if colors.strip():
        details["colors"] = colors
    sky_type = value.get("sky_type", "unknown")
    if not isinstance(sky_type, str):
        raise ValueError("sky_type必须为文本。")
    sky_type = sky_type.strip() or "unknown"
    if sky_type not in {"clouds", "clear_gradient", "both", "unknown"}:
        raise ValueError("sky_type必须为clouds、clear_gradient、both或unknown。")
    if sky_type != "unknown" or details:
        details["sky_type"] = sky_type
    if details and not observed:
        raise ValueError("未观察记录不应包含实际晚霞时刻、颜色或天空类型。")
    known_times = [(key, _utc_time(details[key])) for key in time_keys if key in details]
    for (earlier_key, earlier), (later_key, later) in zip(known_times, known_times[1:]):
        if earlier > later:
            raise ValueError(f"实际时刻必须按onset_local≤peak_local≤end_local排列（{earlier_key}>{later_key}）。")
    return details


def _clean_snapshot(value):
    if isinstance(value, dict):
        return {str(key): _clean_snapshot(item) for key, item in value.items() if str(key) not in EXCLUDED_OBSERVATION_KEYS}
    if isinstance(value, list):
        return [_clean_snapshot(item) for item in value]
    if isinstance(value, tuple):
        return [_clean_snapshot(item) for item in value]
    return value


def _score(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError("观赏条件指数必须为0–100的有限数值，或None。")
    return value


def _timing(snapshot, issued):
    if snapshot.get("source") != "forecast":
        return "retrospective"
    if issued is None:
        return "unknown"
    try:
        start = snapshot.get("suggested_observation_start_local")
        end = snapshot.get("suggested_observation_end_local")
        sunset = snapshot.get("sunset_local")
        start = _utc_time(start) if start else _utc_time(sunset) - timedelta(minutes=30)
        end = _utc_time(end) if end else _utc_time(sunset) + timedelta(minutes=30)
        if end < start:
            return "unknown"
        return "prospective" if issued < start else "during_window" if issued <= end else "retrospective"
    except (ValueError, TypeError):
        return "unknown"


def _csv_text(value):
    """Prevent formula execution for user-editable text in Excel-like readers."""
    if value is None:
        return ""
    text = str(value)
    probe = text.lstrip(" \t\r\n\ufeff")
    if text.startswith(("\t", "\r", "\n")) or probe.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _profile_fields(snapshot):
    """Expose only profile metadata that was actually saved in this snapshot.

    Old scores remain old scores: no ID, hash, parameter percentages or full
    profile are fabricated from the current default settings. The database
    needs no schema migration because profiles live inside immutable JSON.
    """
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    model_profiles = {str(model.get("model") or model.get("model_id") or "unknown"): model["scoring_profile"]
                      for model in snapshot.get("models", []) if isinstance(model, dict)
                      and isinstance(model.get("scoring_profile"), dict) and model["scoring_profile"]}
    profile = snapshot.get("scoring_profile")
    source = "saved_snapshot"
    mixed = False
    if not isinstance(profile, dict) or not profile:
        saved = list(model_profiles.values())
        if saved and len(saved) == len(snapshot.get("models", [])) and all(item == saved[0] for item in saved):
            profile, source = saved[0], "common_model_snapshots"
        else:
            profile, source = None, "legacy_missing"
            mixed = len(saved) > 1 and any(item != saved[0] for item in saved[1:])
    return {
        "scoring_profile": profile,
        "scoring_profile_snapshot": profile,
        "scoring_profile_id": profile.get("id") if profile else None,
        "scoring_profile_name": str(profile.get("name") or "未命名评分方案") if profile else "混合评分方案" if mixed else "默认(旧记录)",
        "scoring_profile_sha256": (profile.get("profile_sha256") or snapshot.get("scoring_profile_sha256")) if profile else None,
        "scoring_profile_weights_pct": profile.get("weights_pct") if profile else None,
        "scoring_profile_exponents": profile.get("exponents") if profile else None,
        "scoring_profile_source": source,
        "model_scoring_profiles": model_profiles,
    }


class HistoryStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None and str(path) != ":memory:" else (":memory:" if str(path) == ":memory:" else default_history_path())
        if self.path != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), timeout=15, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA busy_timeout = 15000")
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            self._db.close()
            raise ValueError("历史数据库版本比当前程序新，请使用新版程序打开。")
        with self._db:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS predictions (
                    prediction_id TEXT PRIMARY KEY,
                    date TEXT NOT NULL,
                    issued_at_utc TEXT,
                    created_at_utc TEXT NOT NULL,
                    source TEXT NOT NULL,
                    score REAL,
                    label TEXT NOT NULL,
                    timing_classification TEXT NOT NULL,
                    derived_timing_classification TEXT NOT NULL,
                    import_kind TEXT,
                    snapshot_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS predictions_date_idx ON predictions(date);
                CREATE TABLE IF NOT EXISTS feedback (
                    feedback_id TEXT PRIMARY KEY,
                    prediction_id TEXT REFERENCES predictions(prediction_id),
                    date TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    observed INTEGER NOT NULL CHECK(observed IN (0,1)),
                    quality INTEGER CHECK(quality IS NULL OR quality BETWEEN 0 AND 3),
                    observed_at_local TEXT,
                    location TEXT NOT NULL,
                    view_direction TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    supersedes_id TEXT REFERENCES feedback(feedback_id),
                    details_json TEXT NOT NULL DEFAULT '{}',
                    CHECK(observed = 1 OR quality IS NULL)
                );
                CREATE INDEX IF NOT EXISTS feedback_prediction_idx ON feedback(prediction_id,created_at_utc);
                CREATE INDEX IF NOT EXISTS feedback_date_idx ON feedback(date,created_at_utc);
            """)
            # Existing v1 records have no timing observations. Migrate only
            # the schema; never infer them from forecast or creation times.
            columns = {row["name"] for row in self._db.execute("PRAGMA table_info(feedback)")}
            if "details_json" not in columns:
                self._db.execute("ALTER TABLE feedback ADD COLUMN details_json TEXT NOT NULL DEFAULT '{}'")
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self):
        with self._lock:
            self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def save_forecast(self, result, issued_at_utc=None, import_kind=None):
        """Save a full immutable snapshot and return its deterministic ID.

        Identical snapshots (including provider retrieval metadata) deduplicate
        even if reopened later. Observation labels are excluded; feedback must
        be entered explicitly. A newly fetched payload with changed retrieval
        metadata is a distinct forecast. Re-saving never edits an old record.
        """
        if not isinstance(result, dict) or "date" not in result:
            raise ValueError("result必须为包含date的单日预测字典。")
        snapshot = _clean_snapshot(result)
        day = _day(snapshot["date"])
        snapshot["date"] = day
        value = _score(snapshot.get("score"))
        for model in snapshot.get("models", []):
            if not isinstance(model, dict):
                raise ValueError("models必须为模型结果字典列表。")
            _score(model.get("score"))
        canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        prediction_id = "pred_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        archived = import_kind is not None
        issued = _utc_time(issued_at_utc) if issued_at_utc is not None else None if archived else datetime.now(UTC)
        if issued is not None and issued > datetime.now(UTC) + timedelta(minutes=5):
            raise ValueError("预测保存/生成时间不能在未来。")
        derived = _timing(snapshot, issued)
        classification = "imported_unverified" if archived else derived
        now = datetime.now(UTC).isoformat()
        with self._lock, self._db:
            self._db.execute("""INSERT OR IGNORE INTO predictions
                (prediction_id,date,issued_at_utc,created_at_utc,source,score,label,
                 timing_classification,derived_timing_classification,import_kind,snapshot_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (
                prediction_id, day, issued.isoformat() if issued else None, now,
                str(snapshot.get("source", "unknown")), value, str(snapshot.get("label", "")),
                classification, derived, str(import_kind) if import_kind is not None else None, canonical,
            ))
        return prediction_id

    def import_summary(self, summary):
        """Explicitly import one selected summary/path; never infer observations."""
        if isinstance(summary, (str, Path)):
            summary = json.loads(Path(summary).read_text(encoding="utf-8-sig"))
        if not isinstance(summary, dict):
            raise ValueError("导入文件必须是JSON对象。")
        results = summary.get("results")
        if results is None:
            results = [summary]
        if not isinstance(results, list):
            raise ValueError("summary.results必须为列表。")
        stamp = summary.get("generated_at_utc")
        # A malformed generation time is not silently replaced with an early
        # provider retrieval time, which would fabricate prospective status.
        if stamp is not None:
            _utc_time(stamp)
        return [self.save_forecast(result, issued_at_utc=stamp, import_kind="archival_import") for result in results]

    @staticmethod
    def _feedback_record(row):
        if row is None:
            return None
        record = dict(row)
        record["observed"] = bool(record["observed"])
        record["timing_details"] = json.loads(record.pop("details_json", "{}"))
        return record

    def _prediction_record(self, row):
        if row is None:
            return None
        record = dict(row)
        snapshot = json.loads(record.pop("snapshot_json"))
        models = snapshot.get("models", [])
        record.update({"snapshot": snapshot, "models": models,
                       "model_scores": {str(model.get("model", "unknown")): model.get("score") for model in models},
                       "is_prospective": record["timing_classification"] == "prospective"})
        for key in ("forecast_role", "lead_days", "long_range_model", "horizon_note"):
            record[key] = snapshot.get(key)
        record.update(_profile_fields(snapshot))
        observations = self._db.execute("SELECT * FROM feedback WHERE prediction_id=? ORDER BY created_at_utc DESC, rowid DESC", (record["prediction_id"],)).fetchall()
        observation = self._feedback_record(observations[0]) if observations else None
        record.update(self._observation_fields(observation, len(observations)))
        return record

    @staticmethod
    def _observation_fields(observation, count):
        return {"observation": observation, "latest_quality": observation["quality"] if observation else None,
                "observed": observation["observed"] if observation else None,
                "notes": observation["notes"] if observation else "",
                "location": observation["location"] if observation else "",
                "view_direction": observation["view_direction"] if observation else "",
                "timing_details": observation["timing_details"] if observation else {},
                "feedback_count": count}

    def get_prediction(self, prediction_id):
        with self._lock:
            return self._prediction_record(self._db.execute("SELECT * FROM predictions WHERE prediction_id=?", (prediction_id,)).fetchone())

    def list_predictions(self, date=None):
        with self._lock:
            if date is None:
                rows = self._db.execute("SELECT * FROM predictions ORDER BY COALESCE(issued_at_utc,created_at_utc) DESC, rowid DESC").fetchall()
            else:
                rows = self._db.execute("SELECT * FROM predictions WHERE date=? ORDER BY COALESCE(issued_at_utc,created_at_utc) DESC, rowid DESC", (_day(date),)).fetchall()
            return [self._prediction_record(row) for row in rows]

    def save_feedback(self, prediction_id=None, date=None, quality=None, observed=True,
                      observed_at_local=None, location="", view_direction="", notes="", supersedes_id=None,
                      timing_details=None):
        """Append actual feedback, optionally with independently observed times.

        ``timing_details`` accepts onset_local/peak_local/end_local ISO times,
        colors (up to100 characters), and sky_type (clouds, clear_gradient,
        both, unknown). Missing times are never copied from a forecast.
        """
        if date is None:
            raise ValueError("观察记录必须指定date。")
        day = _day(date)
        if not isinstance(observed, bool):
            raise ValueError("observed必须为True或False。")
        if quality is not None and (isinstance(quality, bool) or not isinstance(quality, int) or quality not in range(4)):
            raise ValueError("quality必须为0、1、2、3或None。")
        if not observed and quality is not None:
            raise ValueError("未观察不能标记晚霞质量；请设quality=None。")
        if observed and Date.fromisoformat(day) > datetime.now(_zurich()).date():
            raise ValueError("未来日期不能标记为已经观察。")
        observed_time = _local_observation_time(observed_at_local, day) if observed_at_local else None
        if not observed and observed_time is not None:
            raise ValueError("未观察记录不应包含实际观察时间。")
        if any(not isinstance(value, str) for value in (location, view_direction, notes)):
            raise ValueError("location、view_direction和notes必须为文本。")
        details = _observation_timing_details(timing_details, day, observed)
        feedback_id = "fb_" + uuid.uuid4().hex
        with self._lock, self._db:
            if prediction_id is not None:
                prediction = self._db.execute("SELECT date FROM predictions WHERE prediction_id=?", (prediction_id,)).fetchone()
                if prediction is None:
                    raise ValueError("没有找到所选预测快照。")
                if prediction["date"] != day:
                    raise ValueError("观察日期必须与所选预测快照日期一致。")
            if supersedes_id is not None:
                previous = self._db.execute("SELECT prediction_id,date FROM feedback WHERE feedback_id=?", (supersedes_id,)).fetchone()
                if previous is None or previous["prediction_id"] != prediction_id or previous["date"] != day:
                    raise ValueError("被修订观察必须属于相同预测快照和日期。")
            self._db.execute("""INSERT INTO feedback
                (feedback_id,prediction_id,date,created_at_utc,observed,quality,observed_at_local,
                 location,view_direction,notes,supersedes_id,details_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (
                feedback_id, prediction_id, day, datetime.now(UTC).isoformat(), int(observed), quality,
                observed_time, location, view_direction, notes, supersedes_id,
                json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            ))
        return feedback_id

    def list_feedback(self, prediction_id=None, date=None):
        query = "SELECT * FROM feedback"
        clauses, params = [], []
        if prediction_id is not None:
            clauses.append("prediction_id=?")
            params.append(prediction_id)
        if date is not None:
            clauses.append("date=?")
            params.append(_day(date))
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY created_at_utc DESC,rowid DESC"
        with self._lock:
            return [self._feedback_record(row) for row in self._db.execute(query, params).fetchall()]

    def list_history(self):
        """Forecast snapshots with their latest linked observation; no inferred link.

        Date-only observations appear as separate rows with prediction_id=None.
        They are never silently attached to one of several forecasts that day.
        """
        with self._lock:
            records = self.list_predictions()
            rows = self._db.execute("SELECT * FROM feedback WHERE prediction_id IS NULL ORDER BY created_at_utc DESC,rowid DESC").fetchall()
            by_day = {}
            for row in rows:
                by_day.setdefault(row["date"], []).append(row)
            for day, observations in by_day.items():
                latest = self._feedback_record(observations[0])
                record = {"prediction_id": None, "date": day, "issued_at_utc": None,
                          "created_at_utc": latest["created_at_utc"], "source": "observation_only",
                          "score": None, "label": "", "models": [], "model_scores": {},
                          "timing_classification": "not_a_prediction", "derived_timing_classification": "not_a_prediction",
                          "is_prospective": False, "import_kind": None, "snapshot": None}
                record.update({key: None for key in ("forecast_role", "lead_days", "long_range_model", "horizon_note")})
                record.update({"scoring_profile": None, "scoring_profile_snapshot": None,
                               "scoring_profile_id": None, "scoring_profile_name": "无预测方案",
                               "scoring_profile_sha256": None, "scoring_profile_weights_pct": None,
                               "scoring_profile_exponents": None, "scoring_profile_source": "not_a_prediction",
                               "model_scoring_profiles": {}})
                record.update(self._observation_fields(latest, len(observations)))
                records.append(record)
            return sorted(records, key=lambda item: (item["date"], item.get("issued_at_utc") or item["created_at_utc"]), reverse=True)

    def export_csv(self, path):
        """Export full forecast/feedback revision history as UTF-8 BOM wide CSV.

        Every feedback revision gets a row. A forecast without feedback also
        gets a row. Date-only observations stay explicitly unlinked. Per-model
        scores remain numeric; user text is escaped against spreadsheet formulas.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            predictions = self.list_predictions()
            prediction_map = {record["prediction_id"]: record for record in predictions}
            feedbacks = self.list_feedback()
        model_names = sorted({name for prediction in predictions for name in prediction["model_scores"]})
        model_columns = ["model_score_" + name for name in model_names]
        profile_columns = ["scoring_profile_id", "scoring_profile_name", "scoring_profile_sha256",
                           "scoring_profile_weights_pct_json", "scoring_profile_exponents_json",
                           "scoring_profile_snapshot_json", "scoring_profile_source"]
        detail_columns = ["onset_local", "peak_local", "end_local", "colors", "sky_type", "timing_details_json"]
        columns = ["prediction_id", "date", "issued_at_utc", "source", "forecast_role", "lead_days", "long_range_model", "horizon_note", "timing_classification", "derived_timing_classification", "import_kind", "score", "label"] + profile_columns + model_columns + ["feedback_id", "feedback_created_at_utc", "observed", "quality", "observed_at_local"] + detail_columns + ["location", "view_direction", "notes", "supersedes_id", "is_latest_feedback"]
        latest = {}
        for feedback in feedbacks:
            latest.setdefault((feedback["prediction_id"], feedback["date"]), feedback["feedback_id"])
        paired = [(prediction_map.get(feedback["prediction_id"]), feedback) for feedback in feedbacks]
        with_feedback = {feedback["prediction_id"] for feedback in feedbacks if feedback["prediction_id"] is not None}
        paired.extend((prediction, None) for prediction in predictions if prediction["prediction_id"] not in with_feedback)
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns)
            writer.writeheader()
            for prediction, feedback in paired:
                row = {key: _csv_text(prediction.get(key)) if prediction else "" for key in columns}
                if prediction:
                    row["score"] = prediction["score"]
                    row["lead_days"] = prediction.get("lead_days")
                    for column, key in (("scoring_profile_weights_pct_json", "scoring_profile_weights_pct"),
                                        ("scoring_profile_exponents_json", "scoring_profile_exponents"),
                                        ("scoring_profile_snapshot_json", "scoring_profile_snapshot")):
                        value = prediction.get(key)
                        row[column] = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) if value is not None else ""
                    for name in model_names:
                        row["model_score_" + name] = prediction["model_scores"].get(name)
                if feedback:
                    details = feedback["timing_details"]
                    row.update({"date": feedback["date"], "feedback_id": feedback["feedback_id"],
                                "feedback_created_at_utc": feedback["created_at_utc"], "observed": int(feedback["observed"]),
                                "quality": feedback["quality"], "observed_at_local": feedback["observed_at_local"] or "",
                                "location": _csv_text(feedback["location"]), "view_direction": _csv_text(feedback["view_direction"]),
                                "notes": _csv_text(feedback["notes"]), "supersedes_id": feedback["supersedes_id"] or "",
                                "is_latest_feedback": int(latest[(feedback["prediction_id"], feedback["date"])] == feedback["feedback_id"])})
                    row.update({key: _csv_text(details.get(key, "")) for key in detail_columns if key != "timing_details_json"})
                    row["timing_details_json"] = json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    if prediction is None:
                        row["source"], row["timing_classification"] = "observation_only", "not_a_prediction"
                        row["scoring_profile_name"], row["scoring_profile_source"] = "无预测方案", "not_a_prediction"
                writer.writerow(row)
        return path
