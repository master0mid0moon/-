"""Offline ensemble diagnostics tests; synthetic skies are never event labels.

These checks exercise member/point identity, abstention, the explicit quality
gate, original scorer safeguards and reproducible operational provenance.
No request is sent and no real user history or profile directory is touched.
"""
import contextlib
import copy
import io
import json
import statistics
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import basel_sunset as b
import ensemble_forecast as e
import scoring_profiles as p

UTC = timezone.utc
DAY = date(2026, 10, 23)
NOW = datetime(2026, 10, 22, 10, tzinfo=UTC)
MODEL = 'meteoswiss_icon_ch1'


def variable_key(variable, member):
    return variable if member == 0 else f'{variable}_member{member:02d}'


def fixture_payload(members=11, *, day=DAY, member_rain=False, times=None):
    """14 locations, each with consistent member-specific hourly columns.

    The total-cloud value uniquely identifies both member and point, without
    changing the low/mid/high layers that drive the scoring formula.
    """
    sunset = b.sunset_time(day)
    azimuth = b.solar_position(sunset, b.BASEL_LAT, b.BASEL_LON)[1]
    points = b.sample_points(b.BASEL_LAT, b.BASEL_LON, azimuth)
    base = sunset.astimezone(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    times = times or [(base + timedelta(hours=i)).isoformat() for i in range(6)]
    result = []
    for index, point in enumerate(points):
        hourly = {'time': list(times)}
        for member in range(members):
            values = {'cloud_cover': 20 + member + index / 100,
                      'cloud_cover_low': 0.0, 'cloud_cover_mid': 20.0,
                      'cloud_cover_high': 60.0, 'precipitation': member * .12 if member_rain else 0.0,
                      'relative_humidity_2m': 65.0, 'visibility': 30000.0}
            for variable, value in values.items():
                hourly[variable_key(variable, member)] = [value] * len(times)
        result.append({'latitude': point['latitude'], 'longitude': point['longitude'],
                       'elevation': 250, 'hourly': hourly})
    return result


def fixture_client(payload, **provenance):
    client = Mock()
    client.get.return_value = (payload, {'url': 'https://example.test/ensemble',
                                       'from_cache': False, 'cache_age_seconds': 0,
                                       'retrieved_at_utc': NOW.isoformat(), **provenance})
    return client


def set_missing(payload, member, variable, points=None):
    for index in range(len(payload)) if points is None else points:
        key = variable_key(variable, member)
        payload[index]['hourly'].pop(key, None)


class EnsembleIdentityAndScoringTests(unittest.TestCase):
    def run_result(self, payload=None, **kwargs):
        return e.run_ensemble(DAY, model=MODEL, client=fixture_client(
            fixture_payload() if payload is None else payload), now=NOW, **kwargs)

    def test_full_member_and_point_identity_is_retained_through_scoring(self):
        payload = fixture_payload()
        original = copy.deepcopy(payload)
        client = fixture_client(payload)
        result = e.run_ensemble(DAY, model=MODEL, client=client, now=NOW)
        self.assertEqual(payload, original, 'Scoring must not mutate the cached response')
        self.assertEqual(result['kind'], 'ensemble_diagnostic')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['n_valid'], 11)
        self.assertTrue(result['quantiles_available'])
        self.assertEqual([row['member_id'] for row in result['member_scores']], list(range(11)))
        self.assertEqual(result['member_scores'][0]['member_role'], 'control')
        for member in result['member_scores']:
            self.assertEqual(len(member['timeline']), 7)
            for instant in member['timeline']:
                self.assertEqual(len(instant['spatial_weather']), 14)
                for index, row in enumerate(instant['spatial_weather']):
                    self.assertAlmostEqual(row['weather']['cloud_cover'],
                                           20 + member['member_id'] + index / 100, places=3)
        endpoint, params = client.get.call_args.args
        self.assertEqual(endpoint, e.ENSEMBLE_ENDPOINT)
        self.assertEqual(params['models'], MODEL)
        self.assertEqual(params['timezone'], 'UTC')
        self.assertEqual(len(params['latitude'].split(',')), 14)
        self.assertEqual(len(params['longitude'].split(',')), 14)
        self.assertTrue(set(b.REQUIRED).issubset(params['hourly'].split(',')))

    def test_missing_one_members_layer_never_borrows_control_or_other_member(self):
        payload = fixture_payload()
        set_missing(payload, 3, 'cloud_cover_high', [0])
        result = self.run_result(payload)
        missing = result['member_scores'][3]
        self.assertIsNone(missing['score'])
        self.assertEqual(missing['status'], 'error')
        self.assertEqual(missing['timeline'], [])
        self.assertEqual(result['n_valid'], 10)
        self.assertEqual(result['coverage']['failed_member_ids'], [3])
        self.assertTrue(result['quantiles_available'])
        self.assertGreater(result['member_scores'][0]['score'], 65)

    def test_missing_entire_ray_abstains_only_affected_member(self):
        payload = fixture_payload()
        set_missing(payload, 4, 'cloud_cover_low', [5, 6, 7])
        result = self.run_result(payload)
        self.assertIsNone(result['member_scores'][4]['score'])
        self.assertEqual(result['n_valid'], 10)
        self.assertGreater(result['member_scores'][5]['score'], 65)

    def test_usable_partial_spatial_coverage_retains_original_sixty_cap(self):
        payload = fixture_payload()
        for member in range(11):
            set_missing(payload, member, 'cloud_cover_high', [1])
        result = self.run_result(payload)
        self.assertTrue(result['quantiles_available'])
        self.assertEqual(result['status'], 'partial')
        for member in result['member_scores']:
            self.assertEqual(member['status'], 'partial')
            self.assertLessEqual(member['score'], 60)
            self.assertEqual(member['timeline'][0]['spatial_coverage']['canvas'], 4)
        self.assertLessEqual(result['quantiles']['p90'], 60)

    def test_five_of_seven_times_are_usable_but_capped_and_four_abstain(self):
        sunset = datetime(2026, 10, 23, 17, tzinfo=UTC)
        for start_minute, expected_times in ((-10, 5), (0, 4)):
            with self.subTest(valid_times=expected_times):
                first_time = sunset + timedelta(minutes=start_minute)
                times = [first_time.isoformat(), (first_time + timedelta(hours=1)).isoformat()]
                payload = fixture_payload(times=times)
                with patch.object(e, 'sunset_time', return_value=sunset):
                    result = self.run_result(payload)
                self.assertEqual(len(result['member_scores'][0]['timeline']), expected_times)
                if expected_times == 5:
                    self.assertEqual(result['n_valid'], 11)
                    self.assertLessEqual(result['member_scores'][0]['score'], 60)
                    self.assertEqual(result['member_scores'][0]['status'], 'partial')
                else:
                    self.assertEqual(result['n_valid'], 0)
                    self.assertIsNone(result['member_scores'][0]['score'])
                    self.assertFalse(result['quantiles_available'])

    def test_unknown_optional_visibility_uses_explicit_proxy_not_perfect_air(self):
        payload = fixture_payload()
        for member in range(11):
            set_missing(payload, member, 'visibility')
        result = self.run_result(payload)
        self.assertEqual(result['n_valid'], 11)
        self.assertTrue(any('能见度' in warning for warning in result['warnings']))
        for member in result['member_scores']:
            self.assertLess(member['components']['transparency'], 1)
            self.assertIn('humidity_lowcloud_proxy_missing_visibility', member['transparency_sources'])

    def test_memberwise_nonlinearity_precedes_quantiles_and_is_not_mean_weather(self):
        payload = fixture_payload(member_rain=True)
        result = self.run_result(payload)
        scores = [row['score'] for row in result['member_scores']]
        self.assertGreater(scores[0], scores[-1])
        self.assertEqual(result['quantiles']['p50'], statistics.median(scores))
        self.assertLess(result['quantiles']['p10'], result['quantiles']['p50'])
        self.assertLess(result['quantiles']['p50'], result['quantiles']['p90'])
        # With 11 members, type-7 P10 and P90 are exactly rank 1 and 9.
        ordered = sorted(scores)
        self.assertEqual(result['quantiles']['p10'], ordered[1])
        self.assertEqual(result['quantiles']['p90'], ordered[9])

    def test_custom_profile_is_applied_to_all_members_times_and_result(self):
        payload = fixture_payload(member_rain=True)
        profile = p.make_profile('Rain emphasis', {'canvas': 10, 'corridor': 10,
                                                 'view': 15, 'rain': 50, 'transparency': 15})
        baseline = self.run_result(payload)
        result = self.run_result(payload, profile=profile)
        self.assertEqual(result['scoring_profile_sha256'], profile['profile_sha256'])
        self.assertLess(result['quantiles']['p50'], baseline['quantiles']['p50'])
        self.assertNotEqual(result['formula_sha256'], b.FORMULA_SHA256)
        self.assertEqual(result['base_formula_sha256'], b.FORMULA_SHA256)
        for member in result['member_scores']:
            for row in [member, *member['timeline']]:
                self.assertEqual(row['scoring_profile_sha256'], profile['profile_sha256'])
                self.assertEqual(row['scoring_profile']['exponents'], profile['exponents'])


class EnsembleCoverageAndArgumentsTests(unittest.TestCase):
    def test_seven_of_eleven_is_below_seventy_percent_eight_passes(self):
        for valid, passes in ((7, False), (8, True)):
            with self.subTest(valid=valid):
                result = e.run_ensemble(DAY, model=MODEL,
                                        client=fixture_client(fixture_payload(valid)), now=NOW)
                self.assertEqual(result['coverage']['expected_members'], 11)
                self.assertEqual(result['coverage']['min_required_members'], 8)
                self.assertEqual(result['coverage']['valid_members'], valid)
                self.assertEqual(result['coverage']['gate_passed'], passes)
                self.assertEqual(result['quantiles_available'], passes)
                self.assertEqual(len(result['member_scores']), 11)
                self.assertEqual(result['member_scores'][-1]['score'], None)
                if not passes:
                    self.assertEqual(result['quantiles'], dict(p10=None, p50=None, p90=None))

    def test_all_supported_systems_use_expected_members_not_returned_denominator(self):
        expected = {'meteoswiss_icon_ch1': 11, 'meteoswiss_icon_ch2': 21,
                    'ecmwf_ifs025': 51, 'ecmwf_aifs025': 51}
        # One complete member must never turn a truncated response into 100% coverage.
        for model, count in expected.items():
            with self.subTest(model=model):
                result = e.run_ensemble(DAY, model=model,
                                        client=fixture_client(fixture_payload(1)), now=NOW)
                self.assertEqual(result['coverage']['expected_members'], count)
                self.assertEqual(result['n_valid'], 1)
                self.assertAlmostEqual(result['coverage']['valid_fraction'], 1/count, places=5)
                self.assertFalse(result['quantiles_available'])
                self.assertEqual(result['quantiles'], dict(p10=None, p50=None, p90=None))

    def test_quality_gate_cannot_be_lowered_below_five_or_seventy_percent(self):
        for kwargs in ({'min_members': 4}, {'min_members': True},
                       {'min_member_fraction': .69}, {'min_member_fraction': 0},
                       {'min_member_fraction': float('nan')}):
            client = Mock()
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                e.run_ensemble(DAY, model=MODEL, client=client, now=NOW, **kwargs)
            client.get.assert_not_called()

    def test_stricter_configurable_quality_gate_is_honoured(self):
        result = e.run_ensemble(DAY, model=MODEL, client=fixture_client(fixture_payload(9)),
                                now=NOW, min_member_fraction=.9, min_members=10)
        self.assertEqual(result['coverage']['min_required_members'], 10)
        self.assertFalse(result['quantiles_available'])

    def test_past_local_day_rejected_before_fetch_and_midnight_uses_zurich(self):
        client = Mock()
        # At 23:30 UTC in October, Switzerland is already on the following day.
        with self.assertRaises(ValueError):
            e.run_ensemble(date(2026, 10, 22), model=MODEL, client=client,
                           now=datetime(2026, 10, 22, 23, 30, tzinfo=UTC))
        client.get.assert_not_called()

    def test_naive_clock_or_unsupported_missing_layer_model_rejected_before_fetch(self):
        for kwargs in ({'now': datetime(2026, 10, 22, 10), 'model': MODEL},
                       {'now': NOW, 'model': 'icon_d2'}):
            client = Mock()
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                e.run_ensemble(DAY, client=client, **kwargs)
            client.get.assert_not_called()

    def test_wrong_point_count_and_provider_error_produce_no_fabricated_quantiles(self):
        for payload in (fixture_payload()[:-1], [{'error': True, 'reason': 'unavailable'}] * 14):
            with self.subTest(points=len(payload)):
                result = e.run_ensemble(DAY, model=MODEL, client=fixture_client(payload), now=NOW)
                self.assertEqual(result['status'], 'error')
                self.assertEqual(result['n_valid'], 0)
                self.assertFalse(result['quantiles_available'])
                self.assertEqual(result['quantiles'], dict(p10=None, p50=None, p90=None))
                self.assertTrue(result.get('error'))

    def test_unexpected_member_id_is_not_renumbered_or_silently_mixed(self):
        payload = fixture_payload()
        payload[0]['hourly']['cloud_cover_member99'] = [50] * 6
        result = e.run_ensemble(DAY, model=MODEL, client=fixture_client(payload), now=NOW)
        self.assertEqual(result['status'], 'error')
        self.assertFalse(result['quantiles_available'])
        self.assertIn('99', result['error'])

    def test_stale_provenance_and_after_window_timing_are_explicit(self):
        result = e.run_ensemble(DAY, model=MODEL,
                                client=fixture_client(fixture_payload(), cache_age_seconds=7200),
                                now=datetime(2026, 10, 23, 20, tzinfo=UTC))
        self.assertTrue(result['provenance']['stale_live_cache'])
        self.assertTrue(any('缓存' in warning for warning in result['warnings']))
        self.assertTrue(any('事前预测' in warning for warning in result['warnings']))
        self.assertEqual(result['forecast_timing'], 'window_ended_latest_model_retrospective')
        self.assertIsNone(result['run_initialization_utc'])


class EnsembleCacheAndOutputTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.params = {'latitude': 47.56, 'longitude': 7.59, 'models': MODEL}
        self.client = e.EnsembleWeatherClient(self.directory.name)

    def seed_old_cache(self, age_hours=2):
        with patch.object(b.urllib.request, 'urlopen', return_value=io.BytesIO(b'{"version":1}')):
            self.client.get(e.ENSEMBLE_ENDPOINT, self.params)
        path = next(Path(self.directory.name).glob('*.json'))
        cached = json.loads(path.read_text())
        cached['retrieved_at_utc'] = (datetime.now(UTC) - timedelta(hours=age_hours)).isoformat()
        path.write_text(json.dumps(cached))

    def test_online_ensemble_cache_expires_even_on_distinct_ensemble_host(self):
        self.seed_old_cache()
        with patch.object(b.urllib.request, 'urlopen', return_value=io.BytesIO(b'{"version":2}')) as network:
            payload, provenance = self.client.get(e.ENSEMBLE_ENDPOINT, self.params)
        network.assert_called_once()
        self.assertEqual(payload['version'], 2)
        self.assertFalse(provenance['stale_live_cache'])
        self.assertFalse(provenance['from_cache'])

    def test_offline_stale_cache_retains_warning_and_avoids_network(self):
        self.seed_old_cache()
        client = e.EnsembleWeatherClient(self.directory.name, offline=True)
        with patch.object(b.urllib.request, 'urlopen') as network:
            payload, provenance = client.get(e.ENSEMBLE_ENDPOINT, self.params)
        network.assert_not_called()
        self.assertEqual(payload['version'], 1)
        self.assertTrue(provenance['stale_live_cache'])
        self.assertGreater(provenance['cache_age_seconds'], 3600)

    def test_cli_profile_and_flags_propagate_and_write_specific_summary(self):
        profile = p.make_profile('CLI profile', {'canvas': 10, 'corridor': 10,
                                               'view': 15, 'rain': 50, 'transparency': 15})
        profile_path = Path(self.directory.name) / 'profile.json'
        p.save_profile_file(profile_path, profile)
        output = Path(self.directory.name) / 'out'
        real_run = e.run_ensemble
        client = fixture_client(fixture_payload())

        def offline_run(day, **kwargs):
            return real_run(day, client=client, now=NOW, **kwargs)

        with patch.object(e, 'run_ensemble', side_effect=offline_run) as run, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            exit_code = e.main(['--date', DAY.isoformat(), '--model', MODEL,
                                '--profile-file', str(profile_path), '--output', str(output),
                                '--cache-dir', self.directory.name, '--offline', '--refresh'])
        self.assertEqual(exit_code, 0)
        self.assertTrue(run.call_args.kwargs['offline'])
        self.assertTrue(run.call_args.kwargs['refresh'])
        self.assertEqual(run.call_args.kwargs['profile']['profile_sha256'], profile['profile_sha256'])
        saved = json.loads((output / 'ensemble_summary.json').read_text())
        self.assertEqual(saved['kind'], 'ensemble_diagnostic')
        self.assertEqual(saved['scoring_profile_sha256'], profile['profile_sha256'])
        self.assertEqual(saved['provider_model'], MODEL)
        self.assertEqual(saved['n_valid'], 11)
        self.assertFalse((output / 'summary.json').exists())


if __name__ == '__main__':
    unittest.main()
