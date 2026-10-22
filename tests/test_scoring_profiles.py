"""Offline checks for user scoring profiles and immutable forecast provenance.

Numerical checks compare to the previously frozen published local heuristic;
this verifies software consistency, not sunset prediction skill.
"""
import contextlib
import copy
import io
import json
import math
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import basel_sunset as b
import scoring_profiles as p
import weekly_forecast as w
from history_store import HistoryStore
from test_basel_sunset import fixture_locations
from test_weekly_forecast import record as week_record

UTC = timezone.utc
BASE_FORMULA_SHA = 'd10d648de026488e64806053afe57820da0f14c36474b52f4d3921b9223a3bc8'
A = {'canvas': 50, 'corridor': 5, 'view': 15, 'rain': 15, 'transparency': 15}
B = {'canvas': 5, 'corridor': 50, 'view': 15, 'rain': 15, 'transparency': 15}
COMPONENTS = {'canvas': 0.8, 'light_corridor': 0.3, 'local_view': 1.0,
              'precipitation_factor': 1.0, 'transparency': 1.0}


class ProfileValidationTests(unittest.TestCase):
    def test_default_exponents_and_previous_formula_are_preserved(self):
        profile = p.default_profile()
        expected = {'canvas': 0.7, 'corridor': 0.8, 'view': 1.0, 'rain': 1.0, 'transparency': 1.0}
        self.assertEqual(profile['exponents'], expected)
        self.assertTrue(profile['is_default'])
        self.assertTrue(profile['uses_default_formula'])
        self.assertEqual(profile['id'], 'default')
        self.assertAlmostEqual(p.compute_score(COMPONENTS, profile), 100 * 0.8**0.7 * 0.3**0.8, places=10)
        self.assertEqual(b.FORMULA_SHA256, BASE_FORMULA_SHA)

    def test_default_profile_returns_independent_copies(self):
        first = p.default_profile()
        first['weights_pct']['canvas'] = 99
        first['name'] = 'Mutated local object'
        fresh = p.default_profile()
        self.assertNotEqual(fresh['weights_pct']['canvas'], 99)
        self.assertNotEqual(fresh['name'], 'Mutated local object')

    def test_normalization_is_scale_invariant_and_sum_is_one_hundred(self):
        first = p.make_profile('Scaled first', {'canvas': 7, 'corridor': 8, 'view': 10, 'rain': 10, 'transparency': 10})
        second = p.make_profile('Scaled second', {'canvas': 14, 'corridor': 16, 'view': 20, 'rain': 20, 'transparency': 20})
        self.assertAlmostEqual(sum(first['weights_pct'].values()), 100, places=9)
        for key in p.FACTOR_KEYS:
            self.assertAlmostEqual(first['weights_pct'][key], second['weights_pct'][key], places=9)
            self.assertAlmostEqual(first['exponents'][key], second['exponents'][key], places=9)
        self.assertTrue(first['uses_default_formula'])
        self.assertAlmostEqual(p.compute_score(COMPONENTS, first), p.compute_score(COMPONENTS), places=10)

    def test_invalid_nonfinite_boolean_negative_or_zero_vectors_are_rejected(self):
        invalid = [dict.fromkeys(p.FACTOR_KEYS, 0), {**A, 'canvas': -1},
                   {**A, 'canvas': float('nan')}, {**A, 'canvas': float('inf')},
                   {**A, 'canvas': True}, {**A, 'canvas': None}]
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                p.make_profile('Invalid', values)

    def test_normalized_safeguard_bounds_and_missing_fields_are_enforced(self):
        invalid = [dict(canvas=51, corridor=4, view=15, rain=15, transparency=15),
                   {**A, 'canvas': 4, 'corridor': 51},
                   {'canvas': 25, 'corridor': 25, 'view': 25, 'rain': 25},
                   {**A, 'typo_factor': 1}]
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                p.make_profile('Invalid bounds', values)

    def test_without_normalization_explicit_percentages_must_sum_to_hundred(self):
        with self.assertRaises(ValueError):
            p.make_profile('Wrong sum', dict.fromkeys(p.FACTOR_KEYS, 10), normalize=False)
        valid = p.make_profile('Exact percentages', A, normalize=False)
        self.assertAlmostEqual(sum(valid['weights_pct'].values()), 100)

    def test_higher_weight_on_restrictive_corridor_reduces_score(self):
        canvas_heavy = p.make_profile('Canvas emphasis', A)
        corridor_heavy = p.make_profile('Corridor emphasis', B)
        self.assertGreater(p.compute_score(COMPONENTS, canvas_heavy), p.compute_score(COMPONENTS, corridor_heavy))
        perfect = dict.fromkeys(COMPONENTS, 1.0)
        self.assertAlmostEqual(p.compute_score(perfect, canvas_heavy), 100)
        self.assertAlmostEqual(p.compute_score(perfect, corridor_heavy), 100)
        zero = {**COMPONENTS, 'light_corridor': 0}
        self.assertEqual(p.compute_score(zero, canvas_heavy), 0)
        self.assertEqual(p.compute_score(zero, corridor_heavy), 0)


class ProfilePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name) / 'profiles'
        self.store = p.ProfileStore(self.directory)

    def test_multiple_profiles_survive_reopening_and_default_is_read_only(self):
        first = p.make_profile('Canvas focus', A)
        second = p.make_profile('Corridor focus', B)
        self.store.save(first)
        self.store.save(second)
        reopened = p.ProfileStore(self.directory)
        self.assertEqual(reopened.load(first['id'])['profile_sha256'], first['profile_sha256'])
        self.assertEqual(reopened.load(second['id'])['profile_sha256'], second['profile_sha256'])
        self.assertGreaterEqual(len(reopened.list_profiles()), 3)
        with self.assertRaises(ValueError):
            reopened.save(p.default_profile())
        with self.assertRaises(ValueError):
            reopened.delete('default')
        self.assertTrue(reopened.load('default')['is_default'])

    def test_invalid_replacement_does_not_damage_saved_file(self):
        profile = p.make_profile('Stable file', A)
        path = Path(self.temp.name) / 'chosen_profile.json'
        p.save_profile_file(path, profile)
        before = path.read_bytes()
        invalid = copy.deepcopy(profile)
        invalid['weights_pct']['canvas'] = float('nan')
        with self.assertRaises(ValueError):
            p.save_profile_file(path, invalid)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(p.load_profile_file(path)['profile_sha256'], profile['profile_sha256'])

    def test_failed_atomic_replace_leaves_previous_profile_unchanged(self):
        first = p.make_profile('Atomic first', A)
        second = p.make_profile('Atomic second', B)
        path = Path(self.temp.name) / 'atomic.json'
        p.save_profile_file(path, first)
        before = path.read_bytes()
        # The existing file must survive a failed final filesystem replacement.
        with patch('pathlib.Path.replace', side_effect=OSError('simulated replacement failure')), patch('os.replace', side_effect=OSError('simulated replacement failure')):
            with self.assertRaises(OSError):
                p.save_profile_file(path, second)
        self.assertEqual(path.read_bytes(), before)


class ProfileForecastIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.day = date(2026, 10, 15)
        self.sunset = b.sunset_time(self.day)
        self.points = b.sample_points(b.BASEL_LAT, b.BASEL_LON, b.solar_position(self.sunset, b.BASEL_LAT, b.BASEL_LON)[1])
        self.locations = fixture_locations(self.points, self.sunset)
        self.custom = p.make_profile('Custom corridor emphasis', B)

    def fake_client(self):
        client = Mock()
        client.get.return_value = (copy.deepcopy(self.locations), {'url': 'https://example.test/weather',
            'retrieved_at_utc': '2026-10-15T10:00:00+00:00', 'from_cache': True})
        return client

    def test_explicit_default_and_implicit_default_produce_same_score_and_hash(self):
        implicit = b.run_date(self.day, models=['icon_eu'], client=self.fake_client())
        explicit = b.run_date(self.day, models=['icon_eu'], client=self.fake_client(), profile=p.default_profile())
        self.assertEqual(implicit['score'], explicit['score'])
        self.assertEqual(implicit['formula_sha256'], BASE_FORMULA_SHA)
        self.assertEqual(explicit['formula_sha256'], BASE_FORMULA_SHA)
        self.assertEqual(implicit['scoring_profile_sha256'], explicit['scoring_profile_sha256'])

    def test_custom_forecast_preserves_full_profile_and_has_distinct_formula_identity(self):
        result = b.run_date(self.day, models=['icon_eu'], client=self.fake_client(), profile=self.custom)
        self.assertEqual(result['base_formula_sha256'], BASE_FORMULA_SHA)
        self.assertNotEqual(result['formula_sha256'], BASE_FORMULA_SHA)
        self.assertEqual(result['scoring_profile']['weights_pct'], self.custom['weights_pct'])
        self.assertEqual(result['scoring_profile_sha256'], self.custom['profile_sha256'])
        self.assertEqual(result['models'][0]['scoring_profile_sha256'], self.custom['profile_sha256'])

    def test_existing_saved_prediction_profile_is_not_changed_by_later_profile_edit(self):
        result = b.run_date(self.day, models=['icon_eu'], client=self.fake_client(), profile=self.custom)
        history = HistoryStore(Path(self.temp.name) / 'history.sqlite3')
        self.addCleanup(history.close)
        prediction_id = history.save_forecast(result, issued_at_utc='2026-10-15T10:00:00+00:00')
        original_score = result['score']
        original_hash = self.custom['profile_sha256']
        self.custom['weights_pct']['canvas'] = 99
        result['scoring_profile']['weights_pct']['canvas'] = 99
        saved = history.get_prediction(prediction_id)
        self.assertEqual(saved['score'], original_score)
        self.assertEqual(saved['snapshot']['scoring_profile_sha256'], original_hash)
        self.assertNotEqual(saved['snapshot']['scoring_profile']['weights_pct']['canvas'], 99)

    def test_parameter_preview_does_not_rewrite_original_prediction_or_pose_as_forecast(self):
        original = b.run_date(self.day, models=['icon_eu'], client=self.fake_client())
        before = copy.deepcopy(original)
        preview = p.reweight_result(original, self.custom)
        self.assertEqual(original, before)
        self.assertEqual(preview['source'], 'reweight_preview')
        self.assertEqual(preview['scoring_profile_sha256'], self.custom['profile_sha256'])
        self.assertNotEqual(preview['score'], original['score'])
        self.assertEqual(preview['models'][0]['timeline'][0]['components'], original['models'][0]['timeline'][0]['components'])
        history = HistoryStore(Path(self.temp.name) / 'preview.sqlite3')
        self.addCleanup(history.close)
        preview_id = history.save_forecast(preview, issued_at_utc='2026-10-15T10:00:00+00:00')
        self.assertFalse(history.get_prediction(preview_id)['is_prospective'])

    def test_preview_respects_model_level_profile_when_parent_profile_is_absent(self):
        baseline = b.run_date(self.day, models=['icon_eu'], client=self.fake_client())
        customized = p.reweight_result(baseline, self.custom)
        imported = copy.deepcopy(customized)
        imported.pop('scoring_profile', None)
        imported.pop('scoring_profile_sha256', None)
        imported['source'] = 'forecast'
        # This older/imported shape still retains an unambiguous model snapshot.
        self.assertEqual(imported['models'][0]['scoring_profile_sha256'], self.custom['profile_sha256'])
        restored = p.reweight_result(imported, p.default_profile())
        self.assertAlmostEqual(restored['score'], baseline['score'], delta=0.1)
        self.assertNotEqual(restored['score'], customized['score'])
        self.assertEqual(restored['models'][0]['scoring_profile_sha256'], p.default_profile()['profile_sha256'])

    def test_partial_data_score_cap_remains_when_reweighting(self):
        original = b.run_date(self.day, models=['icon_eu'], client=self.fake_client())
        original['status'] = original['models'][0]['status'] = 'partial'
        original['score'] = original['models'][0]['score'] = 60
        for snapshot in original['models'][0]['timeline']:
            snapshot['spatial_coverage']['canvas'] = 4
        preview = p.reweight_result(original, self.custom)
        self.assertLessEqual(preview['score'], 60)
        self.assertLessEqual(preview['models'][0]['score'], 60)

    def test_weekly_runner_passes_selected_profile_to_every_ecmwf_day(self):
        with patch.object(w, 'run_date', side_effect=lambda day, **kwargs: week_record(day, 70)) as fetch:
            summary = w.run_week(client=Mock(), now=datetime(2026, 10, 22, 10, tzinfo=UTC), profile=self.custom)
        self.assertEqual(len(summary['results']), 7)
        self.assertEqual(fetch.call_count, 7)
        for call in fetch.call_args_list:
            self.assertEqual(call.kwargs['profile']['profile_sha256'], self.custom['profile_sha256'])
            self.assertEqual(list(call.kwargs['models']), ['ecmwf_ifs'])

    def test_weekly_cli_profile_file_reaches_each_daily_model(self):
        path = Path(self.temp.name) / 'weekly_custom.json'
        p.save_profile_file(path, self.custom)
        output = Path(self.temp.name) / 'weekly_cli'
        with patch.object(w, 'run_date', side_effect=lambda day, **kwargs: week_record(day, 70)) as fetch, contextlib.redirect_stdout(io.StringIO()):
            exit_code = w.main(['--profile-file', str(path), '--output', str(output),
                                '--cache-dir', str(Path(self.temp.name) / 'cache')])
        self.assertEqual(exit_code, 0)
        self.assertEqual(fetch.call_count, 7)
        self.assertTrue(all(call.kwargs['profile']['profile_sha256'] == self.custom['profile_sha256'] for call in fetch.call_args_list))

    def test_core_cli_profile_file_is_loaded_and_passed_without_network(self):
        path = Path(self.temp.name) / 'custom.json'
        p.save_profile_file(path, self.custom)
        target = datetime.now(b.local_zone()).date()
        output = Path(self.temp.name) / 'cli'
        with patch.object(b, 'run_date', side_effect=lambda day, **kwargs: week_record(day, 70)) as fetch, contextlib.redirect_stdout(io.StringIO()):
            exit_code = b.main(['predict', '--date', target.isoformat(), '--models', 'ecmwf_ifs',
                                '--profile-file', str(path), '--output', str(output)])
        self.assertEqual(exit_code, 0)
        self.assertEqual(fetch.call_args.kwargs['profile']['profile_sha256'], self.custom['profile_sha256'])


if __name__ == '__main__':
    unittest.main()
