"""Actual observation timing is optional evidence, never predicted ground truth.

All records use temporary SQLite files. These tests validate persistence and
time semantics; synthetic values are not sunset observations or model labels.
"""
import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import history_store as h


def prediction(score=70):
    return {'date': '2025-09-03', 'source': 'forecast', 'score': score,
            'sunset_local': '2025-09-03T20:06:00+02:00',
            'models': [{'model': 'icon_eu', 'score': score}]}


class ObservationTimingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'history.sqlite3'
        self.store = h.HistoryStore(self.path)
        self.addCleanup(self.store.close)

    def test_normalized_times_and_colors_survive_reopen(self):
        details = {'onset_local': '2025-09-03T18:35:00Z',
                   'peak_local': '2025-09-03T20:45:00+02:00',
                   'end_local': '2025-09-03T20:55:00',
                   'colors': '金黄、橙红', 'sky_type': 'clouds'}
        fid = self.store.save_feedback(date='2025-09-03', quality=3, timing_details=details)
        with h.HistoryStore(self.path) as reopened:
            saved = reopened.list_feedback()[0]
            self.assertEqual(saved['feedback_id'], fid)
            self.assertEqual(saved['timing_details']['onset_local'], '2025-09-03T20:35:00+02:00')
            self.assertEqual(saved['timing_details']['end_local'], '2025-09-03T20:55:00+02:00')
            self.assertEqual(saved['timing_details']['colors'], '金黄、橙红')
            self.assertEqual(saved['timing_details']['sky_type'], 'clouds')

    def test_empty_default_controls_are_unknown_even_when_unobserved(self):
        self.store.save_feedback(date='2025-09-03', observed=False,
                                 timing_details={'onset_local': '', 'peak_local': None,
                                                 'end_local': '', 'colors': '  ', 'sky_type': 'unknown'})
        record = self.store.list_feedback()[0]
        self.assertFalse(record['observed'])
        self.assertIsNone(record['quality'])
        self.assertEqual(record['timing_details'], {})

    def test_unobserved_cannot_have_actual_timing_color_or_known_sky_type(self):
        for details in ({'onset_local': '2025-09-03T20:30:00'},
                        {'colors': '橙'}, {'sky_type': 'clear_gradient'}):
            with self.subTest(details=details), self.assertRaises(ValueError):
                self.store.save_feedback(date='2025-09-03', observed=False, timing_details=details)
        self.assertEqual(self.store.list_feedback(), [])

    def test_partial_times_are_not_inferred_from_forecast_or_observation_stamp(self):
        pid = self.store.save_forecast(prediction(), issued_at_utc='2025-09-03T10:00:00Z')
        self.store.save_feedback(pid, '2025-09-03', quality=2,
                                 observed_at_local='2025-09-03T20:55:00',
                                 timing_details={'peak_local': '2025-09-03T20:40:00'})
        saved = self.store.get_prediction(pid)
        self.assertEqual(set(saved['timing_details']), {'peak_local', 'sky_type'})
        self.assertEqual(saved['timing_details']['sky_type'], 'unknown')
        self.assertNotIn('timing_details', saved['snapshot'])
        self.assertEqual(saved['snapshot']['score'], 70)

    def test_all_known_time_pairs_must_be_chronological(self):
        for earlier, later in (('onset_local', 'peak_local'), ('onset_local', 'end_local'),
                               ('peak_local', 'end_local')):
            with self.subTest(pair=(earlier, later)), self.assertRaises(ValueError):
                self.store.save_feedback(date='2025-09-03', timing_details={
                    earlier: '2025-09-03T20:50:00', later: '2025-09-03T20:40:00'})
        self.store.save_feedback(date='2025-09-03', timing_details={
            'onset_local': '2025-09-03T20:40:00', 'peak_local': '2025-09-03T20:40:00',
            'end_local': '2025-09-03T20:40:00'})
        self.assertEqual(len(self.store.list_feedback()), 1)

    def test_dst_gap_and_ambiguous_wall_times_are_rejected(self):
        for day, time in (('2026-03-29', '2026-03-29T02:30:00'),
                          ('2025-10-26', '2025-10-26T02:30:00')):
            with self.subTest(time=time), self.assertRaises(ValueError):
                self.store.save_feedback(date=day, timing_details={'peak_local': time})

    def test_dst_order_is_in_utc_not_wall_clock_text(self):
        self.store.save_feedback(date='2025-10-26', timing_details={
            'onset_local': '2025-10-26T02:50:00+02:00',
            'peak_local': '2025-10-26T02:10:00+01:00',
            'end_local': '2025-10-26T02:20:00+01:00'})
        with self.assertRaises(ValueError):
            self.store.save_feedback(date='2025-10-26', timing_details={
                'onset_local': '2025-10-26T02:10:00+01:00',
                'end_local': '2025-10-26T02:50:00+02:00'})

    def test_each_timestamp_must_match_record_local_date(self):
        for key in ('onset_local', 'peak_local', 'end_local'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.store.save_feedback(date='2025-09-03', timing_details={key: '2025-09-04T00:05:00+02:00'})

    def test_future_time_on_current_day_is_not_observed_evidence(self):
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                stamp = cls(2026, 10, 22, 12, tzinfo=timezone.utc)
                return stamp.astimezone(tz) if tz else stamp.replace(tzinfo=None)
        with patch.object(h, 'datetime', FrozenDateTime), self.assertRaises(ValueError):
            self.store.save_feedback(date='2026-10-22', timing_details={'peak_local': '2026-10-22T15:00:00+02:00'})

    def test_invalid_fields_cannot_be_silently_discarded(self):
        invalid = [[], {'colors': 'x' * 101}, {'colors': None}, {'sky_type': 'rainbow'},
                   {'sky_type': True}, {'peak_local': 1}, {'photo_time': '20:30'}]
        for details in invalid:
            with self.subTest(details=details), self.assertRaises(ValueError):
                self.store.save_feedback(date='2025-09-03', timing_details=details)

    def test_feedback_revisions_preserve_exact_snapshot_and_original_details(self):
        pid = self.store.save_forecast(prediction(), issued_at_utc='2025-09-03T10:00:00Z')
        other = self.store.save_forecast(prediction(85), issued_at_utc='2025-09-03T11:00:00Z')
        details = {'peak_local': '2025-09-03T20:35:00', 'colors': '橙'}
        first = self.store.save_feedback(pid, '2025-09-03', quality=2, timing_details=details)
        details['colors'] = 'caller mutation'
        self.store.save_feedback(pid, '2025-09-03', quality=3, supersedes_id=first,
                                 timing_details={'peak_local': '2025-09-03T20:40:00', 'colors': '红'})
        revisions = self.store.list_feedback(prediction_id=pid)
        self.assertEqual(revisions[1]['timing_details']['colors'], '橙')
        self.assertEqual(revisions[0]['timing_details']['colors'], '红')
        self.assertEqual(self.store.get_prediction(pid)['timing_details']['colors'], '红')
        self.assertEqual(self.store.get_prediction(other)['timing_details'], {})
        self.assertEqual(self.store.get_prediction(pid)['snapshot']['score'], 70)

    def test_csv_has_structured_fields_all_revisions_and_safe_colors(self):
        first = self.store.save_feedback(date='2025-09-03', quality=0)
        self.store.save_feedback(date='2025-09-03', quality=0, supersedes_id=first,
                                 timing_details={'colors': '  =HYPERLINK("x")', 'sky_type': 'clear_gradient'})
        output = self.store.export_csv(Path(self.temporary.name) / 'history.csv')
        with output.open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]['colors'].startswith("'  ="))
        self.assertEqual(rows[0]['quality'], '0')
        self.assertEqual(rows[0]['sky_type'], 'clear_gradient')
        self.assertEqual(rows[0]['onset_local'], '')
        self.assertEqual(json.loads(rows[0]['timing_details_json'])['colors'], '  =HYPERLINK("x")')
        self.assertEqual(rows[1]['timing_details_json'], '{}')
        self.assertEqual(self.store.list_history()[0]['timing_details']['sky_type'], 'clear_gradient')


class ObservationTimingMigrationTests(unittest.TestCase):
    def test_v1_database_retains_records_and_migrates_idempotently(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'v1.sqlite3'
            # sqlite3's own context manager commits/rolls back but does not
            # close the connection. Windows cannot delete the open database.
            with closing(sqlite3.connect(path)) as connection, connection:
                connection.executescript('''
                    CREATE TABLE feedback (
                        feedback_id TEXT PRIMARY KEY, prediction_id TEXT,
                        date TEXT NOT NULL, created_at_utc TEXT NOT NULL,
                        observed INTEGER NOT NULL, quality INTEGER,
                        observed_at_local TEXT, location TEXT NOT NULL,
                        view_direction TEXT NOT NULL, notes TEXT NOT NULL,
                        supersedes_id TEXT);
                    INSERT INTO feedback VALUES (
                        'fb_old',NULL,'2025-09-03','2025-09-03T20:00:00+00:00',
                        0,NULL,NULL,'Basel','west','did not observe',NULL);
                    PRAGMA user_version=1;
                ''')
            for _ in range(2):
                with h.HistoryStore(path) as store:
                    old = [record for record in store.list_feedback() if record['feedback_id'] == 'fb_old'][0]
                    self.assertEqual(old['timing_details'], {})
                    self.assertFalse(old['observed'])
                    self.assertIsNone(old['quality'])
                    self.assertEqual(old['notes'], 'did not observe')
                    if len(store.list_feedback()) == 1:
                        store.save_feedback(date='2025-09-03', timing_details={'colors': '金色'})
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 2)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM feedback').fetchone()[0], 2)
                self.assertEqual(connection.execute('SELECT details_json FROM feedback WHERE feedback_id=?', ('fb_old',)).fetchone()[0], '{}')


if __name__ == '__main__':
    unittest.main()
