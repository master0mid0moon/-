"""Offline integration checks for seven-day ECMWF trend forecasts.

Synthetic run_date responses verify scheduling and preservation, not weather skill.
"""
import csv
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import weekly_forecast as w
from history_store import HistoryStore

UTC = timezone.utc


def record(day, score=65.0):
    zone = ZoneInfo('Europe/Zurich')
    sunset = datetime.combine(day, datetime.min.time().replace(hour=18), tzinfo=zone)
    return {
        'date': day.isoformat(), 'source': 'forecast', 'status': 'ok', 'score': score,
        'score_kind': 'heuristic_suitability_not_probability', 'algorithm_version': 'synthetic-week-test',
        'formula_sha256': 'synthetic-unmodified-score-rule', 'label': 'Synthetic condition index',
        'sunset_local': sunset.isoformat(),
        'suggested_observation_start_local': (sunset-timedelta(minutes=30)).isoformat(),
        'suggested_observation_end_local': (sunset+timedelta(minutes=30)).isoformat(),
        'model_min': score, 'model_max': score, 'models_successful': 1, 'models_requested': 1,
        'models': [{'model': 'ecmwf_ifs', 'score': score, 'status': 'ok'}], 'warnings': [],
    }


class WeeklyForecastTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = datetime(2026, 10, 22, 10, tzinfo=UTC)
        self.client = Mock()

    def execute_week(self, **kwargs):
        return w.run_week(client=self.client, now=self.now, **kwargs)

    def test_default_seven_days_are_tomorrow_through_day_seven(self):
        with patch.object(w, 'run_date', side_effect=lambda day, **kw: record(day)) as fetch:
            summary = self.execute_week()
        days = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(days, [date(2026, 10, 23)+timedelta(days=i) for i in range(7)])
        self.assertEqual(len(summary['results']), 7)
        self.assertEqual([row['lead_days'] for row in summary['results']], list(range(1, 8)))
        self.assertEqual(summary['forecast_role'], 'weekly_trend')

    def test_default_dates_use_zurich_day_and_remain_correct_across_dst(self):
        self.now = datetime(2026, 10, 22, 23, 30, tzinfo=UTC)  # Oct23 locally
        with patch.object(w, 'run_date', side_effect=lambda day, **kw: record(day)) as fetch:
            summary = self.execute_week()
        days = [call.args[0] for call in fetch.call_args_list]
        self.assertEqual(days[0], date(2026, 10, 24))
        self.assertEqual(days[-1], date(2026, 10, 30))
        offsets = [datetime.fromisoformat(row['sunset_local']).utcoffset() for row in summary['results']]
        self.assertEqual(offsets[0], timedelta(hours=2))
        self.assertTrue(all(offset == timedelta(hours=1) for offset in offsets[1:]))
        self.assertEqual([row['lead_days'] for row in summary['results']], list(range(1, 8)))

    def test_week_requests_ecmwf_only_and_does_not_extend_short_model_horizons(self):
        with patch.object(w, 'run_date', side_effect=lambda day, **kw: record(day)) as fetch:
            self.execute_week()
        self.assertEqual(fetch.call_count, 7)
        for call in fetch.call_args_list:
            self.assertEqual(call.kwargs['source'], 'forecast')
            self.assertEqual(list(call.kwargs['models']), ['ecmwf_ifs'])
            self.assertIs(call.kwargs['client'], self.client)

    def test_week_preserves_original_scores_and_formula_without_lead_time_shrink(self):
        scores = [0.0, 15.0, 40.0, 45.0, 65.0, 80.0, 99.9]
        originals = []
        def fetch(day, **kwargs):
            result = record(day, scores[len(originals)])
            originals.append(result)
            return result
        with patch.object(w, 'run_date', side_effect=fetch):
            summary = self.execute_week()
        self.assertEqual([row['score'] for row in summary['results']], scores)
        self.assertTrue(all(row['formula_sha256'] == 'synthetic-unmodified-score-rule' for row in summary['results']))
        self.assertTrue(all(row['score_kind'] == 'heuristic_suitability_not_probability' for row in summary['results']))
        self.assertTrue(all('probability' not in row for row in summary['results']))
        self.assertIsNotNone(summary['results'][0]['score'])  # 0 is not missing

    def test_custom_start_lead_days_are_relative_to_issuance_day(self):
        with patch.object(w, 'run_date', side_effect=lambda day, **kw: record(day)):
            summary = self.execute_week(start_date=date(2026, 10, 25), days=3)
        self.assertEqual([row['lead_days'] for row in summary['results']], [3, 4, 5])
        self.assertTrue(all(row['issued_at_utc'] == summary['issued_at_utc'] for row in summary['results']))

    def test_one_failure_is_na_with_other_days_preserved_and_progress_continues(self):
        calls = []
        def fetch(day, **kwargs):
            if day == date(2026, 10, 25):
                raise OSError('Network unavailable for this date')
            return record(day, 70)
        callback = lambda result, index, total: calls.append((result['date'], result['score'], index, total))
        with patch.object(w, 'run_date', side_effect=fetch):
            summary = self.execute_week(on_result=callback)
        self.assertEqual(summary['status'], 'partial')
        self.assertEqual(len(summary['results']), 7)
        failed = summary['results'][2]
        self.assertIsNone(failed['score'])
        self.assertEqual(failed['date'], '2026-10-25')
        self.assertEqual([row['score'] for row in summary['results'] if row['score'] is not None], [70]*6)
        self.assertEqual([item[2] for item in calls], list(range(1, 8)))
        self.assertTrue(all(item[3] == 7 for item in calls))
        self.assertIsNone(calls[2][1])

    def test_all_failed_days_remain_explicit_and_do_not_fabricate_weather(self):
        with patch.object(w, 'run_date', side_effect=ValueError('Unavailable forecast horizon')):
            summary = self.execute_week()
        self.assertEqual(summary['status'], 'error')
        self.assertEqual(len(summary['results']), 7)
        self.assertTrue(all(row['score'] is None for row in summary['results']))

    def test_checkpoint_and_final_summary_keep_all_completed_days(self):
        output = Path(self.temp.name) / 'weekly_results'
        counts = []
        def callback(result, index, total):
            snapshot = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
            counts.append(len(snapshot['results']))
        with patch.object(w, 'run_date', side_effect=lambda day, **kw: record(day)):
            summary = self.execute_week(output=output, on_result=callback)
        self.assertEqual(counts, list(range(1, 8)))
        saved = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['forecast_role'], 'weekly_trend')
        self.assertEqual([row['date'] for row in saved['results']], [row['date'] for row in summary['results']])
        self.assertTrue(all((output / (row['date']+'.json')).exists() for row in summary['results']))

    def test_each_weekly_snapshot_can_be_saved_and_later_feedback_links_one(self):
        store = HistoryStore(Path(self.temp.name) / 'history.sqlite3')
        self.addCleanup(store.close)
        ids = []
        self.now = datetime(2026, 10, 14, 10, tzinfo=UTC)  # All synthetic valid days now in the past.
        def callback(result, index, total):
            ids.append(store.save_forecast(result, issued_at_utc=result['issued_at_utc']))
        with patch.object(w, 'run_date', side_effect=lambda day, **kw: record(day, 70)):
            summary = self.execute_week(on_result=callback)
        self.assertEqual(len(ids), 7)
        self.assertEqual(len(set(ids)), 7)
        self.assertEqual(len(store.list_predictions()), 7)
        self.assertTrue(all(store.get_prediction(prediction_id)['score'] == 70 for prediction_id in ids))
        self.assertTrue(all('ecmwf_ifs' in store.get_prediction(prediction_id)['model_scores'] for prediction_id in ids))
        self.assertTrue(all(store.get_prediction(prediction_id)['forecast_role'] == 'weekly_trend' for prediction_id in ids))
        self.assertEqual([store.get_prediction(prediction_id)['lead_days'] for prediction_id in ids], list(range(1, 8)))
        exported = store.export_csv(Path(self.temp.name) / 'weekly_history.csv')
        with Path(exported).open(encoding='utf-8-sig', newline='') as stream:
            export_rows = list(csv.DictReader(stream))
        self.assertEqual(sorted(int(row['lead_days']) for row in export_rows), list(range(1, 8)))
        self.assertTrue(all(row['forecast_role'] == 'weekly_trend' for row in export_rows))
        self.assertTrue(all(float(row['model_score_ecmwf_ifs']) == 70 for row in export_rows))
        self.assertEqual(store.list_feedback(), [])
        selected = ids[3]
        selected_day = summary['results'][3]['date']
        store.save_feedback(prediction_id=selected, date=selected_day, quality=2, observed=True,
                            observed_at_local=selected_day+'T19:00:00+02:00')
        self.assertEqual(len(store.list_feedback(prediction_id=selected)), 1)
        self.assertTrue(all(store.list_feedback(prediction_id=prediction_id) == [] for prediction_id in ids if prediction_id != selected))
        reopened = HistoryStore(Path(self.temp.name) / 'history.sqlite3')
        try:
            self.assertEqual(len(reopened.list_predictions()), 7)
            self.assertEqual(len(reopened.list_feedback(prediction_id=selected)), 1)
        finally:
            reopened.close()
        self.assertEqual([row['lead_days'] for row in summary['results']], list(range(1, 8)))

    def test_invalid_week_inputs_reject_before_any_weather_requests(self):
        invalid = [dict(days=0), dict(days=8), dict(start_date=date(2026, 10, 21))]
        for kwargs in invalid:
            with self.subTest(kwargs=kwargs), patch.object(w, 'run_date') as fetch:
                with self.assertRaises(ValueError):
                    self.execute_week(**kwargs)
                fetch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
