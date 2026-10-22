"""Offline checks for immutable forecast history and explicitly observed feedback.

Tests use synthetic program records to verify persistence; they are not weather
observations and never enter the user's production history database.
"""
import copy
import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from history_store import HistoryStore

DAY = '2026-10-15'
ISSUED = '2026-10-15T10:00:00+00:00'


def forecast(score=19.4, source='forecast'):
    model_values = [17.2, 19.4, 74.1] if score == 19.4 else [max(0, score-3), score, min(100, score+3)]
    return {
        'date': DAY, 'source': source, 'score': score,
        'score_kind': 'heuristic_suitability_not_probability',
        'algorithm_version': 'synthetic-test-version',
        'formula_sha256': 'synthetic-test-formula',
        'forecast_timing': 'prospective', 'status': 'ok',
        'sunset_local': DAY + 'T18:42:00+02:00',
        'suggested_observation_start_local': DAY + 'T18:12:00+02:00',
        'suggested_observation_end_local': DAY + 'T19:12:00+02:00',
        'model_min': min(model_values), 'model_max': max(model_values),
        'models_successful': 3, 'models_requested': 3,
        'models': [
            {'model': model, 'score': value, 'status': 'ok',
             'provenance': {'retrieved_at_utc': ISSUED, 'url': 'https://example.test/forecast'},
             'components': {'canvas': 0.4, 'light_corridor': 0.5, 'local_view': 0.8,
                            'precipitation_factor': 1.0, 'transparency': 0.92}}
            for model, value in zip(('icon_d2', 'icon_eu', 'meteoswiss_icon_ch2'), model_values)
        ],
        'warnings': ['Synthetic test fixture; not measured weather.'],
    }


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'history.sqlite3'
        self.store = HistoryStore(self.path)

    def tearDown(self):
        close = getattr(self.store, 'close', None)
        if close:
            close()

    def save(self, record=None, issued=ISSUED):
        return self.store.save_forecast(record or forecast(), issued_at_utc=issued)

    def test_forecast_and_feedback_survive_reopening(self):
        prediction_id = self.save()
        feedback_id = self.store.save_feedback(prediction_id=prediction_id, date=DAY,
            quality=2, observed=True, observed_at_local=DAY + 'T19:00:00+02:00', notes='Useful view.')
        other = HistoryStore(self.path)
        try:
            saved = other.get_prediction(prediction_id)
            self.assertEqual(saved['score'], 19.4)
            feedback = other.list_feedback(prediction_id=prediction_id)
            self.assertEqual(len(feedback), 1)
            self.assertEqual(feedback[0]['feedback_id'], feedback_id)
            self.assertEqual(feedback[0]['quality'], 2)
        finally:
            if getattr(other, 'close', None):
                other.close()

    def test_new_forecast_cannot_overwrite_earlier_score(self):
        first = self.save(forecast(19.4))
        second = self.save(forecast(70.0), issued='2026-10-15T12:00:00+00:00')
        self.assertNotEqual(first, second)
        self.assertEqual(self.store.get_prediction(first)['score'], 19.4)
        self.assertEqual(self.store.get_prediction(second)['score'], 70.0)
        self.assertEqual(len(self.store.list_predictions(date=DAY)), 2)

    def test_stored_snapshot_is_not_a_mutable_view_of_callers_data(self):
        record = forecast()
        prediction_id = self.save(record)
        record['score'] = 99
        record['models'][0]['score'] = 99
        fetched = self.store.get_prediction(prediction_id)
        fetched['snapshot']['score'] = 88
        fresh = self.store.get_prediction(prediction_id)
        self.assertEqual(fresh['score'], 19.4)
        self.assertEqual(fresh['snapshot']['score'], 19.4)
        self.assertEqual(fresh['snapshot']['models'][0]['score'], 17.2)

    def test_repeat_same_summary_deduplicates_saved_forecasts(self):
        summary = {'generated_at_utc': ISSUED, 'results': [forecast()]}
        self.store.import_summary(summary)
        self.store.import_summary(copy.deepcopy(summary))
        self.assertEqual(len(self.store.list_predictions(date=DAY)), 1)

    def test_imported_summary_is_not_promoted_to_verified_prospective_forecast(self):
        self.store.import_summary({'generated_at_utc': ISSUED, 'results': [forecast()]})
        row = self.store.list_predictions(date=DAY)[0]
        self.assertEqual(row['timing_classification'], 'imported_unverified')
        self.assertFalse(row['is_prospective'])
        self.assertEqual(row['derived_timing_classification'], 'prospective')
        self.assertIsNone(row['observation'])

    def test_during_observation_window_is_distinct_from_advance_prediction(self):
        prediction_id = self.save(issued=DAY + 'T16:30:00+00:00')
        self.assertEqual(self.store.get_prediction(prediction_id)['timing_classification'], 'during_window')
        self.assertFalse(self.store.get_prediction(prediction_id)['is_prospective'])

    def test_feedback_timestamp_must_match_selected_local_date(self):
        prediction_id = self.save()
        with self.assertRaises(ValueError):
            self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=2, observed=True,
                                     observed_at_local='2026-10-14T19:00:00+02:00')
        self.assertEqual(self.store.list_feedback(), [])

    def test_nonexistent_dst_wall_clock_observation_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.save_feedback(date='2026-03-29', quality=2, observed=True,
                                     observed_at_local='2026-03-29T02:30:00')

    def test_observation_labels_do_not_replace_immutable_forecast(self):
        first = self.save()
        with_label = forecast()
        with_label['observation_label'] = {'quality': 3, 'positive': True}
        second = self.save(with_label)
        self.assertEqual(first, second)
        self.assertEqual(self.store.get_prediction(first)['score'], 19.4)

    def test_feedback_is_linked_to_selected_snapshot(self):
        first = self.save(forecast(19.4))
        second = self.save(forecast(70.0))
        self.store.save_feedback(prediction_id=first, date=DAY, quality=3, observed=True,
                                 observed_at_local=DAY + 'T19:00:00+02:00')
        self.assertEqual(len(self.store.list_feedback(prediction_id=first)), 1)
        self.assertEqual(self.store.list_feedback(prediction_id=second), [])
        self.assertEqual(self.store.get_prediction(first)['score'], 19.4)

    def test_unobserved_day_remains_unknown_not_negative(self):
        prediction_id = self.save()
        self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=None, observed=False,
                                 notes='Did not go outside.')
        row = self.store.list_feedback(prediction_id=prediction_id)[0]
        self.assertIsNone(row['quality'])
        self.assertFalse(row['observed'])
        with self.assertRaises(ValueError):
            self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=0, observed=False)

    def test_observed_no_coloured_cloud_is_explicit_negative(self):
        prediction_id = self.save()
        self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=0, observed=True,
                                 observed_at_local=DAY + 'T19:00:00+02:00')
        row = self.store.list_feedback(prediction_id=prediction_id)[0]
        self.assertEqual(row['quality'], 0)
        self.assertTrue(row['observed'])

    def test_invalid_snapshot_and_cross_date_links_are_rejected(self):
        prediction_id = self.save()
        with self.assertRaises(ValueError):
            self.store.save_feedback(prediction_id='nonexistent', date=DAY, quality=2, observed=True)
        with self.assertRaises(ValueError):
            self.store.save_feedback(prediction_id=prediction_id, date='2026-10-14', quality=2, observed=True)
        self.assertEqual(self.store.list_feedback(), [])

    def test_unlinked_observation_does_not_attach_to_arbitrary_forecast(self):
        prediction_id = self.save()
        self.store.save_feedback(date=DAY, quality=2, observed=True,
                                 observed_at_local=DAY + 'T19:00:00+02:00')
        self.assertEqual(self.store.list_feedback(prediction_id=prediction_id), [])
        self.assertEqual(len(self.store.list_feedback(date=DAY)), 1)

    def test_feedback_corrections_preserve_audit_history(self):
        prediction_id = self.save()
        first = self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=1, observed=True,
                                         observed_at_local=DAY + 'T19:00:00+02:00')
        second = self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=2, observed=True,
            observed_at_local=DAY + 'T19:10:00+02:00', supersedes_id=first, notes='Corrected rating.')
        rows = self.store.list_feedback(prediction_id=prediction_id)
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['feedback_id'] for row in rows}, {first, second})
        self.assertEqual(self.store.get_prediction(prediction_id)['score'], 19.4)

    def test_source_and_issue_time_keep_reconstruction_out_of_live_forecasts(self):
        prospective = self.save(forecast())
        retrospective = self.save(forecast(source='single-run'))
        reconstruction = self.save(forecast(source='reconstruction'))
        late_record = forecast(19.5)
        late = self.save(late_record, issued=DAY + 'T20:00:00+00:00')
        self.assertEqual(self.store.get_prediction(prospective)['timing_classification'], 'prospective')
        for prediction_id in (retrospective, reconstruction, late):
            self.assertEqual(self.store.get_prediction(prediction_id)['timing_classification'], 'retrospective')

    def test_future_observation_is_not_saved_as_an_event_that_already_happened(self):
        future = (datetime.now(ZoneInfo('Europe/Zurich')).date() + timedelta(days=5)).isoformat()
        with self.assertRaises(ValueError):
            self.store.save_feedback(date=future, quality=3, observed=True)
        self.assertEqual(self.store.list_feedback(), [])

    def test_csv_export_keeps_scores_numeric_and_neutralizes_notes_formulas(self):
        prediction_id = self.save()
        unsafe = '=HYPERLINK("https://example.test","open")'
        self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=2, observed=True,
            observed_at_local=DAY + 'T19:00:00+02:00', location='+Basel', view_direction='@west', notes=unsafe)
        path = self.store.export_csv(Path(self.temp.name) / 'history.csv')
        with Path(path).open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        self.assertTrue(rows)
        matches = [row for row in rows if row.get('prediction_id') == prediction_id]
        self.assertTrue(matches)
        for row in matches:
            if row.get('notes'):
                self.assertTrue(row['notes'].startswith("'="))
                self.assertEqual(float(row['score']), 19.4)
                self.assertTrue(row['location'].startswith("'+"))
                self.assertTrue(row['view_direction'].startswith("'@"))


    def test_optional_fourth_model_is_preserved_in_history_and_dynamic_csv_column(self):
        record = forecast()
        record['models'].append({'model': 'ecmwf_ifs', 'score': 19.4, 'status': 'ok'})
        record['models_requested'] = record['models_successful'] = 4
        prediction_id = self.save(record)
        saved = self.store.get_prediction(prediction_id)
        self.assertEqual(saved['model_scores']['ecmwf_ifs'], 19.4)
        self.assertEqual(saved['score'], 19.4)
        path = self.store.export_csv(Path(self.temp.name) / 'four_models.csv')
        with Path(path).open(encoding='utf-8-sig', newline='') as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual(float(row['model_score_ecmwf_ifs']), 19.4)
        self.assertEqual(float(row['score']), 19.4)

    def test_csv_preserves_all_feedback_revisions_and_unknown_status(self):
        prediction_id = self.save()
        first = self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=None,
                                         observed=False, notes='No observation.')
        second = self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=0,
            observed=True, observed_at_local=DAY + 'T19:00:00+02:00', supersedes_id=first)
        path = self.store.export_csv(Path(self.temp.name) / 'revisions.csv')
        with Path(path).open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        by_id = {row['feedback_id']: row for row in rows}
        self.assertEqual(set(by_id), {first, second})
        self.assertEqual(by_id[first]['quality'], '')
        self.assertEqual(by_id[first]['observed'], '0')
        self.assertEqual(by_id[second]['quality'], '0')
        self.assertEqual(by_id[second]['observed'], '1')
        self.assertEqual(by_id[first]['is_latest_feedback'], '0')
        self.assertEqual(by_id[second]['is_latest_feedback'], '1')

    def test_csv_escapes_formula_text_even_after_whitespace(self):
        prediction_id = self.save()
        unsafe_values = ['=1+1', '+1+1', '-1+1', '@SUM(1)', '\t=1+1', '\r=1+1', '   =1+1']
        for text in unsafe_values:
            self.store.save_feedback(prediction_id=prediction_id, date=DAY, quality=None,
                                     observed=False, notes=text)
        path = self.store.export_csv(Path(self.temp.name) / 'formulas.csv')
        with Path(path).open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), len(unsafe_values))
        for row in rows:
            self.assertTrue(row['notes'].startswith("'"), row['notes'])


if __name__ == '__main__':
    unittest.main()
