"""Analytic geometry and operational checks, not a colour-skill evaluation.

Numeric shadow references below are independently derived from tangent-ray
geometry. Mock hourly weather exercises plumbing only, never ground truth.
"""
import copy
import math
import statistics
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch

import basel_sunset as b
import twilight_timing as t
from scoring_profiles import make_profile
from test_basel_sunset import fixture_locations

UTC = timezone.utc


class TangentRayGeometryTests(unittest.TestCase):
    def test_known_spherical_earth_shadow_heights(self):
        # R=6371.0088 km; h=R/cos(d)-R, independently rounded to 6 decimals.
        for depression, expected in ((1, 0.970483), (2, 3.883412), (3, 8.743228),
                                     (6, 35.093298)):
            with self.subTest(depression=depression):
                self.assertAlmostEqual(t.earth_shadow_height_km(-depression), expected, places=5)
        self.assertEqual(t.earth_shadow_height_km(0), 0)
        self.assertEqual(t.earth_shadow_height_km(15), 0)
        self.assertTrue(math.isinf(t.earth_shadow_height_km(-90)))

    def test_lighting_changes_at_independent_critical_angles(self):
        for height, depression in ((2, 1.4354620895), (6, 2.4856432943),
                                    (10, 3.2081132564)):
            with self.subTest(height=height):
                self.assertTrue(t.cloud_sunlit(-depression + 0.0001, height))
                self.assertFalse(t.cloud_sunlit(-depression - 0.0001, height))

    def test_sunlit_agrees_with_vector_ray_sphere_intersection(self):
        # Independent closest approach of r + u*s to the origin, u>=0.
        # Cloud position is on z; sun vector uses geometric elevation.
        radius = 6371.0088
        for height in (0, 0.5, 2, 10, 13):
            for elevation in (-89, -12, -6, -3, -1, 0, 1, 45, 90):
                with self.subTest(height=height, elevation=elevation):
                    r = (0, 0, radius + height)
                    s = (math.cos(math.radians(elevation)), 0, math.sin(math.radians(elevation)))
                    dot = sum(a * c for a, c in zip(r, s))
                    nearest_parameter = max(0, -dot)
                    nearest_distance = math.sqrt(sum((a + nearest_parameter * c) ** 2 for a, c in zip(r, s)))
                    expected = nearest_distance >= radius - 1e-9
                    self.assertEqual(t.cloud_sunlit(elevation, height), expected)

    def test_sunset_convention_is_not_reapplied_to_point_sun_geometry(self):
        # At standard apparent sunset the sun-centre is already below the
        # geometric horizon: a 0.5km cloud is in shadow, a 1km cloud is lit.
        self.assertFalse(t.cloud_sunlit(-0.833, 0.5))
        self.assertTrue(t.cloud_sunlit(-0.833, 1))
        self.assertFalse(t.cloud_sunlit(-0.1, 0))
        self.assertTrue(t.cloud_sunlit(0, 0))

    def test_sunlit_is_monotonic_in_cloud_height_and_solar_elevation(self):
        heights = [0, 0.5, 1, 2, 5, 10, 13]
        for elevation in (-6, -4, -2, -1, 0, 2):
            states = [t.cloud_sunlit(elevation, height) for height in heights]
            self.assertEqual(states, sorted(states))
        for height in heights:
            states = [t.cloud_sunlit(elevation, height) for elevation in (-12, -6, -3, -1, 0, 6)]
            self.assertEqual(states, sorted(states))

    def test_invalid_geometry_is_rejected_instead_of_plausible_output(self):
        for angle, height, radius in ((float('nan'), 1, 6371), (True, 1, 6371),
                                      (-91, 1, 6371), (91, 1, 6371),
                                      (-2, -1, 6371), (-2, 1, 0), (-2, 1, float('inf'))):
            with self.subTest(values=(angle, height, radius)), self.assertRaises(ValueError):
                t.cloud_sunlit(angle, height, radius)


class TwilightAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 10, 15)
        self.sunset = b.sunset_time(self.day)
        self.points = b.sample_points(b.BASEL_LAT, b.BASEL_LON, b.solar_position(self.sunset, b.BASEL_LAT, b.BASEL_LON)[1])
        self.locations = fixture_locations(self.points, self.sunset)

    def build(self, **changes):
        args = {'sunset': self.sunset, 'points': self.points}
        args.update(changes)
        return t.build_twilight_analysis(self.day, b.BASEL_LAT, b.BASEL_LON, **args)

    def test_no_weather_still_returns_conditional_astronomy_without_invented_curve(self):
        result = self.build()
        self.assertEqual(result['status'], 'astronomy_only')
        self.assertFalse(result['weather_data']['available'])
        self.assertEqual(result['weather_data']['valid_samples'], 0)
        self.assertEqual(len(result['timeline']), 25)
        self.assertTrue(all(row['weather_condition_index'] is None for row in result['timeline']))
        self.assertFalse(result['observation_window']['guaranteed'])
        self.assertNotIn('peak_time_local', result)
        self.assertNotIn('beauty_peak', result)
        self.assertTrue(all(phase['editorial_band'] and not phase['validated_color_change_points']
                            for phase in result['phases']))
        self.assertEqual(result['assumptions']['solar_source'], 'geometric_solar_center')
        self.assertFalse(result['assumptions']['refraction'])
        self.assertFalse(result['assumptions']['terrain_dem'])

    def test_eight_descending_crossings_are_ordered_and_match_solar_altitudes(self):
        result = self.build()
        moments = []
        for key, elevation in t.SOLAR_CROSSINGS:
            crossing = result['crossings'][key]
            self.assertEqual(crossing['status'], 'ok')
            moment = datetime.fromisoformat(crossing['time_utc'])
            moments.append(moment)
            self.assertLess(abs(b.solar_position(moment, b.BASEL_LAT, b.BASEL_LON)[0] - elevation), 0.004)
        self.assertEqual(moments, sorted(moments))
        convention_sunset = datetime.fromisoformat(result['crossings']['-0.833']['time_local'])
        self.assertLess(abs((convention_sunset - self.sunset).total_seconds()), 1.1)

    def test_display_samples_are_five_minutes_but_hourly_input_stays_labelled_hourly(self):
        result = self.build(locations=self.locations)
        self.assertEqual(result['weather_data']['api_interval_minutes'], 60)
        self.assertEqual(result['weather_data']['display_step_minutes'], 5)
        self.assertEqual(result['weather_data']['valid_samples'], 25)
        self.assertEqual([row['minutes_from_sunset'] for row in result['timeline']], list(range(-60, 61, 5)))
        utc_times = [datetime.fromisoformat(row['time_utc']) for row in result['timeline']]
        self.assertTrue(all(after - before == timedelta(minutes=5) for before, after in zip(utc_times, utc_times[1:])))
        self.assertTrue(all(after['solar_elevation_deg'] < before['solar_elevation_deg']
                            for before, after in zip(result['timeline'], result['timeline'][1:])))

    def test_higher_hypothetical_clouds_have_later_cutoffs(self):
        result = self.build()
        scenarios = result['height_scenarios']
        self.assertEqual([row['height_km'] for row in scenarios], [1, 2, 5, 10, 13])
        times = [datetime.fromisoformat(row['center_cutoff_utc']) for row in scenarios]
        self.assertEqual(times, sorted(times))
        for row in scenarios:
            self.assertEqual(len(row['point_cutoffs']), 5)
            self.assertIn('not_observed_cloud_height', row['height_reference'])
        for row in result['timeline']:
            fractions = [state['sunlit_fraction'] for state in row['illumination']]
            self.assertEqual(fractions, sorted(fractions))
            self.assertTrue(all(0 <= fraction <= 1 for fraction in fractions))

    def test_cloud_position_uses_its_own_solar_angle(self):
        points = [{'name': 'west', 'role': 'canvas', 'latitude': b.BASEL_LAT, 'longitude': b.BASEL_LON - 1},
                  {'name': 'east', 'role': 'canvas', 'latitude': b.BASEL_LAT, 'longitude': b.BASEL_LON + 1}]
        result = self.build(points=points)
        times = result['height_scenarios'][2]['point_cutoffs']
        cutoffs = {row['point']: datetime.fromisoformat(row['cutoff_utc']) for row in times}
        self.assertGreater(cutoffs['west'], cutoffs['east'])
        self.assertGreater((cutoffs['west'] - cutoffs['east']).total_seconds(), 300)
        self.assertEqual(result['assumptions']['cloud_position_count'], 2)

    def test_timezone_representation_does_not_change_physical_samples(self):
        local = self.build()
        utc = self.build(sunset=self.sunset.astimezone(UTC))
        self.assertEqual(local['crossings'], utc['crossings'])
        self.assertEqual(local['timeline'], utc['timeline'])
        for day, offset in ((date(2026, 10, 24), 2), (date(2026, 10, 25), 1)):
            result = t.build_twilight_analysis(day, b.BASEL_LAT, b.BASEL_LON)
            crossing = datetime.fromisoformat(result['crossings']['-6']['time_local'])
            self.assertEqual(crossing.utcoffset(), timedelta(hours=offset))

    def test_terrain_horizon_changes_reference_sunset_not_geometric_illumination(self):
        flat = self.build()
        raised = t.build_twilight_analysis(self.day, b.BASEL_LAT, b.BASEL_LON, horizon_deg=3, points=self.points)
        self.assertLess(datetime.fromisoformat(raised['reference_sunset_utc']),
                        datetime.fromisoformat(flat['reference_sunset_utc']))
        self.assertEqual(flat['crossings'], raised['crossings'])
        self.assertEqual(flat['height_scenarios'], raised['height_scenarios'])

    def test_extended_missing_hours_stay_empty_without_extrapolation(self):
        # Keep only the three hours covering all baseline +/-30min samples.
        # Some of the extended +/-60min samples then have no left bracket.
        rows = copy.deepcopy(self.locations)
        hour = self.sunset.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        for row in rows:
            keep = [i for i, stamp in enumerate(row['hourly']['time'])
                    if hour <= b.parse_utc(stamp) <= hour + timedelta(hours=2)]
            row['hourly'] = {key: [values[i] for i in keep] for key, values in row['hourly'].items()}
        result = self.build(locations=rows)
        self.assertEqual(result['status'], 'partial_weather')
        self.assertEqual(len(result['timeline']), 25)
        self.assertGreater(result['weather_data']['valid_samples'], 0)
        self.assertLess(result['weather_data']['valid_samples'], 25)
        for row in result['timeline']:
            if datetime.fromisoformat(row['time_utc']) < hour:
                self.assertIsNone(row['weather_condition_index'])

    def test_malformed_weather_times_do_not_remove_astronomy(self):
        rows = copy.deepcopy(self.locations)
        for row in rows:
            row['hourly']['time'] = ['bad timestamp'] * len(row['hourly']['time'])
        result = self.build(locations=rows)
        self.assertEqual(result['status'], 'astronomy_only')
        self.assertEqual(result['crossings']['-6']['status'], 'ok')
        self.assertIsNone(result['weather_data']['api_interval_minutes'])

    def test_profile_propagates_without_modifying_input_or_choosing_beauty_peak(self):
        custom = make_profile('Cloud sensitivity', {'canvas': 40, 'corridor': 15, 'view': 15, 'rain': 15, 'transparency': 15})
        locations = fixture_locations(self.points, self.sunset, cloud_cover_low=20, cloud_cover_mid=0, cloud_cover_high=10)
        before = copy.deepcopy((locations, self.points, custom))
        result = self.build(locations=locations, profile=custom)
        expected = b.score_snapshot(self.points, locations, self.sunset, profile=custom)
        row = result['timeline'][12]
        self.assertEqual(row['weather_condition_index'], expected['score'])
        self.assertEqual(result['scoring_profile_sha256'], custom['profile_sha256'])
        self.assertNotEqual(row['weather_condition_index'], b.score_snapshot(self.points, locations, self.sunset)['score'])
        self.assertEqual((locations, self.points, custom), before)
        self.assertNotIn('peak_time_local', result)

    def test_core_attachment_preserves_original_seven_samples_and_default_hash(self):
        client = Mock()
        client.get.return_value = (self.locations, {'retrieved_at_utc': '2026-10-22T10:00:00Z'})
        result = b.run_model(self.day, 'icon_eu', 'single-run', self.sunset, self.points, client)
        expected = [b.score_snapshot(self.points, self.locations, self.sunset + timedelta(minutes=offset))
                    for offset in range(-30, 31, 10)]
        self.assertEqual(result['timeline'], expected)
        self.assertEqual(result['score'], round(statistics.median(row['score'] for row in expected), 1))
        self.assertEqual(result['formula_sha256'], 'd10d648de026488e64806053afe57820da0f14c36474b52f4d3921b9223a3bc8')
        metadata = result['twilight_analysis']['source_metadata']
        self.assertEqual(metadata['source'], 'single-run')
        self.assertEqual(metadata['run_initialization_utc'], '2026-10-15T00:00:00+00:00')
        self.assertEqual(metadata['weather_retrieved_at_utc'], '2026-10-22T10:00:00Z')
        self.assertNotEqual(metadata['analysis_generated_at_utc'], metadata['run_initialization_utc'])

    def test_analysis_failure_never_erases_valid_baseline_score(self):
        client = Mock()
        client.get.return_value = (self.locations, {})
        with patch.object(t, 'build_twilight_analysis', side_effect=RuntimeError('diagnostic failure')):
            result = b.run_model(self.day, 'icon_eu', 'forecast', self.sunset, self.points, client)
        self.assertEqual(result['status'], 'ok')
        self.assertIsNotNone(result['score'])
        self.assertEqual(len(result['timeline']), 7)
        self.assertEqual(result['twilight_analysis']['status'], 'analysis_error')
        self.assertTrue(result['twilight_analysis']['baseline_score_preserved'])


if __name__ == '__main__':
    unittest.main()
