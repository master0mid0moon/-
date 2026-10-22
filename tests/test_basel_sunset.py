"""Offline regression checks for operational requirements, not fitted case scores.

Run: python -m unittest -v test_basel_sunset.py
Synthetic weather here only tests software behavior; it is never a case label.
Reference sunsets were independently retrieved from Open-Meteo daily astronomy
for the requested Basel location (research archive); tolerance allows rounding.
"""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import basel_sunset as b

UTC = timezone.utc


def fixture_locations(points, moment, **changes):
    values = {
        'cloud_cover': 70.0, 'cloud_cover_low': 0.0,
        'cloud_cover_mid': 20.0, 'cloud_cover_high': 60.0,
        'precipitation': 0.0, 'relative_humidity_2m': 65.0,
        'visibility': 30000.0,
    }
    values.update(changes)
    base = moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    times = [(base + timedelta(hours=i)).isoformat() for i in range(6)]
    return [
        {'latitude': p['latitude'], 'longitude': p['longitude'], 'elevation': 250,
         'hourly': {'time': times, **{key: [value] * len(times) for key, value in values.items()}}}
        for p in points
    ]


class SolarAndTimeTests(unittest.TestCase):
    def test_basel_reference_sunset_minutes(self):
        references = {'2026-09-03': '20:06', '2026-09-19': '19:34',
                      '2026-10-15': '18:42', '2026-10-16': '18:40'}
        for day, hhmm in references.items():
            with self.subTest(day=day):
                actual = b.sunset_time(date.fromisoformat(day))
                expected = datetime.fromisoformat(day + 'T' + hhmm).replace(tzinfo=b.local_zone())
                self.assertLess(abs((actual - expected).total_seconds()), 120)
                self.assertGreater(b.solar_position(actual, b.BASEL_LAT, b.BASEL_LON)[1], 240)

    def test_swiss_dst_change_keeps_physical_sunset_continuous(self):
        before = b.sunset_time(date(2026, 10, 24))
        after = b.sunset_time(date(2026, 10, 25))
        self.assertEqual(before.utcoffset(), timedelta(hours=2))
        self.assertEqual(after.utcoffset(), timedelta(hours=1))
        self.assertLess(abs((after.astimezone(UTC) - before.astimezone(UTC)).total_seconds() - 86400), 240)

    def test_aware_time_required(self):
        with self.assertRaises(ValueError):
            b.solar_position(datetime(2026, 10, 15, 16), b.BASEL_LAT, b.BASEL_LON)

    def test_higher_horizon_sets_sun_earlier(self):
        day = date(2026, 10, 15)
        self.assertLess(b.sunset_time(day, horizon_deg=3), b.sunset_time(day))


class MissingAndSpatialDataTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 10, 15)
        self.sunset = b.sunset_time(self.day)
        self.points = b.sample_points(b.BASEL_LAT, b.BASEL_LON, 255)
        self.locations = fixture_locations(self.points, self.sunset)

    def test_complete_synthetic_sky_scores_with_bounded_index(self):
        snapshot = b.score_snapshot(self.points, self.locations, self.sunset)
        self.assertGreater(snapshot['score'], 65)
        self.assertLessEqual(snapshot['score'], 100)
        self.assertEqual(snapshot['spatial_coverage']['canvas'], 5)
        self.assertEqual(snapshot['spatial_coverage']['corridor'], 9)

    def test_missing_center_layer_abstains_instead_of_clear_sky(self):
        self.locations[0]['hourly']['cloud_cover_high'] = [None] * 6
        with self.assertRaises(b.DataError):
            b.score_snapshot(self.points, self.locations, self.sunset)

    def test_one_entire_light_ray_missing_abstains(self):
        for point, location in zip(self.points, self.locations):
            if point.get('ray') == 0:
                location['hourly']['cloud_cover_low'] = [None] * 6
        with self.assertRaises(b.DataError):
            b.score_snapshot(self.points, self.locations, self.sunset)

    def test_no_extrapolation_and_no_interpolation_across_missing_hour(self):
        location = self.locations[0]
        self.assertIsNone(b.interpolate_hourly(location, self.sunset + timedelta(days=1)))
        location['hourly']['time'][3] = (b.parse_utc(location['hourly']['time'][3]) + timedelta(hours=2)).isoformat()
        # Deliberate >1h interval, where values would otherwise look ideal.
        midpoint = b.parse_utc(location['hourly']['time'][2]) + timedelta(minutes=30)
        self.assertIsNone(b.interpolate_hourly(location, midpoint))

    def test_boolean_or_out_of_range_cloud_is_not_valid_measurement(self):
        for value in (True, -1, 101, float('nan')):
            with self.subTest(value=value):
                rows = fixture_locations(self.points, self.sunset, cloud_cover_low=value)
                with self.assertRaises(b.DataError):
                    b.score_snapshot(self.points, rows, self.sunset)

    def test_thick_local_low_cloud_reduces_view(self):
        clear = b.score_snapshot(self.points, self.locations, self.sunset)
        blocked = fixture_locations(self.points, self.sunset, cloud_cover_low=100)
        obscured = b.score_snapshot(self.points, blocked, self.sunset)
        self.assertLess(obscured['score'], clear['score'] / 2)

    def test_full_high_cloud_not_automatically_zero(self):
        rows = fixture_locations(self.points, self.sunset, cloud_cover=100, cloud_cover_high=100, cloud_cover_mid=0)
        snapshot = b.score_snapshot(self.points, rows, self.sunset)
        self.assertGreater(snapshot['score'], 45)

    def test_unknown_visibility_is_not_filled_with_measured_clear_air(self):
        rows = fixture_locations(self.points, self.sunset, visibility=None, relative_humidity_2m=None)
        snapshot = b.score_snapshot(self.points, rows, self.sunset)
        self.assertEqual(snapshot['components']['transparency_source'], 'unknown_neutral_discount')
        self.assertLess(snapshot['components']['transparency'], 1)


class ForecastProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 10, 15)
        self.sunset = b.sunset_time(self.day)
        self.points = b.sample_points(b.BASEL_LAT, b.BASEL_LON, 255)

    def test_run_not_available_at_decision_is_rejected_before_network(self):
        client = Mock()
        result = b.run_model(self.day, 'icon_eu', 'single-run', self.sunset,
                             self.points, client, run_hour=12, decision_hour=12)
        self.assertIsNone(result['score'])
        self.assertIn('尚不可用', result['error'])
        client.get.assert_not_called()

    def test_decision_after_sunset_is_not_a_forecast_verification(self):
        client = Mock()
        result = b.run_model(self.day, 'icon_eu', 'single-run', self.sunset,
                             self.points, client, run_hour=0, decision_hour=22)
        self.assertIsNone(result['score'])
        self.assertIn('早于日落', result['error'])
        client.get.assert_not_called()

    def test_explicit_prior_day_run_and_source_are_retained(self):
        client = Mock()
        client.get.return_value = (fixture_locations(self.points, self.sunset), {'url': 'https://example.test/single-run', 'retrieved_at_utc': '2026-10-22T12:00:00+00:00'})
        result = b.run_model(self.day, 'icon_eu', 'single-run', self.sunset,
                             self.points, client, run_hour=12, run_day_offset=-1, decision_hour=12)
        self.assertIsNotNone(result['score'])
        endpoint, params = client.get.call_args.args
        self.assertEqual(endpoint, b.ENDPOINTS['single-run'])
        self.assertEqual(params['run'], '2026-10-14T12:00')
        self.assertNotIn('start_date', params)
        self.assertNotIn('end_date', params)
        self.assertGreaterEqual(params['forecast_days'], 3)
        self.assertEqual(result['run_initialization_utc'], '2026-10-14T12:00:00+00:00')
        self.assertGreater(result['lead_hours_at_sunset'], 24)
        self.assertEqual(len(result['grid_points']), len(self.points))

    def test_wrong_number_of_returned_grid_points_abstains(self):
        client = Mock()
        client.get.return_value = (fixture_locations(self.points, self.sunset)[:-1], {'url': 'x'})
        result = b.run_model(self.day, 'icon_eu', 'single-run', self.sunset, self.points, client)
        self.assertIsNone(result['score'])
        self.assertIn('数量不符', result['error'])

    def test_partial_spatial_data_is_capped_and_warned(self):
        rows = fixture_locations(self.points, self.sunset)
        rows[1]['hourly']['cloud_cover_high'] = [None] * 6
        client = Mock()
        client.get.return_value = (rows, {'url': 'x'})
        result = b.run_model(self.day, 'icon_eu', 'single-run', self.sunset, self.points, client)
        self.assertEqual(result['status'], 'partial')
        self.assertLessEqual(result['score'], 60)
        self.assertTrue(result['warnings'])

    def test_live_endpoint_for_historical_day_is_blocked_at_cli(self):
        with contextlib.redirect_stderr(io.StringIO()), patch.object(b.WeatherClient, 'get') as network:
            exit_code = b.main(['predict', '--date', '2000-01-01'])
        self.assertEqual(exit_code, 2)
        network.assert_not_called()


class CacheFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.client = b.WeatherClient(self.temporary.name)
        self.params = {'latitude': 47.56, 'longitude': 7.59}

    def seed_cache(self, endpoint, age_hours):
        with patch.object(b.urllib.request, 'urlopen', return_value=io.BytesIO(b'{"version": 1}')):
            self.client.get(endpoint, self.params)
        path = next(Path(self.temporary.name).glob('*.json'))
        saved = json.loads(path.read_text())
        saved['retrieved_at_utc'] = (datetime.now(UTC) - timedelta(hours=age_hours)).isoformat()
        path.write_text(json.dumps(saved))

    def test_live_online_cache_older_than_hour_refreshes(self):
        self.seed_cache(b.ENDPOINTS['forecast'], 2)
        with patch.object(b.urllib.request, 'urlopen', return_value=io.BytesIO(b'{"version": 2}')) as network:
            payload, provenance = self.client.get(b.ENDPOINTS['forecast'], self.params)
        network.assert_called_once()
        self.assertEqual(payload['version'], 2)
        self.assertFalse(provenance['from_cache'])

    def test_live_fresh_cache_avoids_duplicate_network_request(self):
        self.seed_cache(b.ENDPOINTS['forecast'], 0.25)
        with patch.object(b.urllib.request, 'urlopen') as network:
            payload, provenance = self.client.get(b.ENDPOINTS['forecast'], self.params)
        network.assert_not_called()
        self.assertEqual(payload['version'], 1)
        self.assertTrue(provenance['from_cache'])
        self.assertFalse(provenance['stale_live_cache'])

    def test_live_offline_stale_cache_explicitly_marked(self):
        self.seed_cache(b.ENDPOINTS['forecast'], 2)
        offline = b.WeatherClient(self.temporary.name, offline=True)
        with patch.object(b.urllib.request, 'urlopen') as network:
            _, provenance = offline.get(b.ENDPOINTS['forecast'], self.params)
        network.assert_not_called()
        self.assertTrue(provenance['stale_live_cache'])

    def test_archived_single_run_can_be_replayed_without_expiring(self):
        self.seed_cache(b.ENDPOINTS['single-run'], 72)
        with patch.object(b.urllib.request, 'urlopen') as network:
            payload, provenance = self.client.get(b.ENDPOINTS['single-run'], self.params)
        network.assert_not_called()
        self.assertEqual(payload['version'], 1)
        self.assertTrue(provenance['from_cache'])

    def test_offline_cache_miss_never_uses_network_or_synthetic_values(self):
        offline = b.WeatherClient(self.temporary.name, offline=True)
        with patch.object(b.urllib.request, 'urlopen') as network, self.assertRaises(b.DataError):
            offline.get(b.ENDPOINTS['forecast'], self.params)
        network.assert_not_called()


class EvaluationTests(unittest.TestCase):
    def test_positive_only_cases_do_not_produce_accuracy(self):
        result = b.evaluate([{'date': '2026-10-15', 'score': 70}, {'date': '2026-10-14', 'score': 90}],
                            {'2026-10-15': {'positive': True, 'quality': 3, 'source': 'user'}})
        self.assertEqual(result['positive_cases_flagged'], 1)
        self.assertEqual(result['negative_cases'], 0)
        self.assertIsNone(result['accuracy'])
        self.assertIsNone(result['false_positives'])
        self.assertEqual(result['labeled_evaluated'], 1)

    def test_missing_prediction_is_not_counted_as_weather_negative(self):
        result = b.evaluate([{'date': '2026-10-15', 'score': None}],
                            {'2026-10-15': {'positive': True, 'quality': 3, 'source': 'user'}})
        self.assertEqual(result['labeled_unavailable'], ['2026-10-15'])
        self.assertEqual(result['labeled_evaluated'], 0)


if __name__ == '__main__':
    unittest.main()
