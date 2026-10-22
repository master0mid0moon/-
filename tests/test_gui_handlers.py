"""Headless UI-handler integration checks; these do not visually test Tkinter.

Widget doubles exercise actual application handlers and temporary SQLite stores.
No personal history directory, network, or display server is used.
"""
import copy
import json
import sqlite3
import threading
import tempfile
import unittest
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch

import launch_gui as gui
from history_store import HistoryStore
from test_history_store import DAY, ISSUED, forecast
from test_weekly_forecast import record as week_record
import weekly_forecast
import scoring_profiles as profiles
import basel_sunset as core
from test_basel_sunset import fixture_locations
import twilight_timing
import ensemble_forecast
from test_ensemble_forecast import fixture_payload, fixture_client


class Var:
    def __init__(self, value=''):
        self.value = value
    def get(self):
        return self.value
    def set(self, value):
        self.value = value


class Widget:
    def __init__(self):
        self.config = {}
    def configure(self, **kwargs):
        self.config.update(kwargs)


class Text(Widget):
    def __init__(self, text=''):
        super().__init__()
        self.text = text
    def delete(self, *args):
        self.text = ''
    def insert(self, index, text):
        self.text = text + self.text if index == '1.0' else self.text + text
    def get(self, *args):
        return self.text
    def see(self, *args):
        pass


class Tree(Widget):
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.selected = ()
    def get_children(self):
        return tuple(self.rows)
    def delete(self, *keys):
        for key in keys:
            self.rows.pop(key, None)
        self.selected = tuple(key for key in self.selected if key in self.rows)
    def insert(self, parent, location, iid=None, values=()):
        key = iid if iid is not None else str(len(self.rows))
        self.rows[key] = tuple(values)
        return key
    def selection(self):
        return self.selected
    def selection_set(self, key):
        self.selected = (key,)
    def focus(self, *args):
        pass
    def see(self, *args):
        pass


class Tabs:
    def __init__(self):
        self.selected = None
    def select(self, tab):
        self.selected = tab


class GuiHandlersTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HistoryStore(Path(self.temp.name) / 'history.sqlite3')
        self.addCleanup(self.store.close)
        app = object.__new__(gui.SunsetApp)
        app.root = Mock()
        app.store = self.store
        app.running, app.process = False, None
        app.stop_requested = threading.Event()
        app.results, app.result_ids, app.history_rows = [], {}, {}
        app.prediction_choices = {}
        app.selected_result, app.feedback_supersedes_id = None, None
        app.summary_before, app.last_output = None, None
        for name in ('table', 'model_table', 'history_table', 'weekly_table', 'member_table',
                     'timing_table', 'phase_table', 'height_table'):
            setattr(app, name, Tree())
        for name in ('ensemble_text', 'model_detail', 'history_detail', 'feedback_notes', 'weekly_detail',
                     'member_detail', 'timing_sample_detail', 'phase_detail', 'geometry_detail'):
            setattr(app, name, Text())
        for name in ('predict_button', 'history_button', 'stop_button', 'folder_button',
                     'prediction_combo', 'quality_combo', 'observed_time_entry', 'week_button', 'profile_combo',
                     'colors_entry', 'sky_type_combo', 'ensemble_button', 'timing_model_combo'):
            setattr(app, name, Widget())
        app.feedback_timing_entries = {key: Widget() for key in ('onset_local', 'peak_local', 'end_local')}
        values = {'feedback_prediction_var': '不关联预报 · 仅记录实况',
                  'feedback_date_var': DAY, 'observed_var': '请选择观察状态',
                  'quality_var': '', 'observed_time_var': '', 'location_var': 'Basel',
                  'direction_var': '不确定', 'feedback_status': '', 'status_var': '',
                  'history_stats': '', 'onset_var': '', 'peak_var': '', 'end_var': '',
                  'colors_var': '', 'sky_type_var': '不确定', 'date_var': DAY,
                  'timing_model_var': '', 'timing_headline': '', 'ensemble_summary_var': '',
                  'ensemble_choice_var': next(iter(gui.ENSEMBLE_CHOICES))}
        for name, value in values.items():
            setattr(app, name, Var(value))
        app.tabs = Tabs()
        app.forecast_tab, app.feedback_tab, app.weekly_tab, app.diy_tab = object(), object(), object(), object()
        app.detail_sections = Tabs()
        app.detail_tab, app.timing_tab, app.geometry_tab, app.ensemble_tab = object(), object(), object(), object()
        app.timing_result, app.timing_analysis, app.timing_chosen_model = None, None, None
        app.timing_model_choices, app.timing_fallback_note = {}, ''
        app._timing_rows, app._timing_phases, app._height_scenarios = [], [], []
        app.ensemble_diagnostic, app.ensemble_prediction_id = None, None
        app.weekly_results, app.weekly_ids = [], {}
        app.week_start_var = Var('2026-10-23')
        app.model_vars = {model_id: Var(model_id in gui.SHORT_MODEL_IDS) for model_id in gui.MODEL_IDS}
        app.profile_store = profiles.ProfileStore(Path(self.temp.name) / 'profiles')
        app.active_profile = profiles.default_profile()
        app.active_profile_var = Var('Current default')
        app.profile_choice_var, app.profile_name_var, app.diy_status_var = Var(), Var(), Var()
        app.weight_vars = {key: Var() for key in profiles.FACTOR_KEYS}
        app.weight_effect_vars = {key: Var() for key in profiles.FACTOR_KEYS}
        app.diy_preview_text = Text()
        app._diy_loading, app._diy_dirty = False, False
        app._show_diy_profile(app.active_profile)
        app._refresh_profile_choices()
        app.logs = []
        app._append = app.logs.append
        self.app = app
        self.errors = self.enterContext(patch.object(gui.messagebox, 'showerror'))
        self.info = self.enterContext(patch.object(gui.messagebox, 'showinfo'))

    def output_summary(self, record=None):
        output = Path(self.temp.name) / 'results'
        output.mkdir(exist_ok=True)
        (output / 'summary.json').write_text(json.dumps({'results': [record or forecast()]}))
        return output

    def test_completed_prediction_is_automatically_saved_and_shows_each_model(self):
        output = self.output_summary()
        self.app._finished(0, output)
        records = self.store.list_predictions()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['score'], 19.4)
        self.assertEqual(self.app.result_ids[0], records[0]['prediction_id'])
        self.assertEqual(len(self.app.model_table.rows), 3)
        self.assertIn('中位数', self.app.ensemble_text.text)
        self.assertIn('19.4', self.app.ensemble_text.text)
        self.assertLessEqual(len(self.app.ensemble_text.text.splitlines()), 2)
        for detail in ('参数方案', '相对权重', 'scoring_profile', 'sha256', 'sha-256', 'hash', '哈希', 'synthetic-test-formula'):
            self.assertNotIn(detail, self.app.ensemble_text.text.lower())
        self.assertFalse(self.app.running)
        self.errors.assert_not_called()

    def test_failed_run_does_not_import_stale_previous_summary(self):
        output = self.output_summary()
        self.app.summary_before = self.app._summary_signature(output)
        self.app._finished(2, output)
        self.assertEqual(self.store.list_predictions(), [])
        self.assertEqual(self.app.results, [])
        self.assertTrue(any('旧结果' in text for text in self.app.logs))

    def test_database_save_failure_is_reported_without_claiming_success(self):
        output = self.output_summary()
        with patch.object(self.store, 'save_forecast', side_effect=sqlite3.OperationalError('readonly database')):
            self.app._finished(0, output)
        self.assertTrue(any('readonly database' in item for item in self.app.logs))
        self.assertIn('失败', self.app.status_var.get())
        self.assertEqual(self.store.list_predictions(), [])

    def test_repeated_completion_deduplicates_same_saved_prediction(self):
        output = self.output_summary()
        self.app._finished(0, output)
        first_id = self.app.result_ids[0]
        self.app._finished(0, output)
        self.assertEqual(self.app.result_ids[0], first_id)
        self.assertEqual(len(self.store.list_predictions()), 1)

    def test_selected_model_displays_its_own_reason_and_name(self):
        self.app._show_results([forecast()], save_new=True)
        self.app.model_table.selection_set('2')
        self.app._select_model()
        self.assertIn('74.1', self.app.model_detail.text)
        self.assertIn('ICON-CH2', self.app.model_detail.text)
        self.assertIn('• ', self.app.model_detail.text)
        self.assertLess(len(self.app.model_detail.text), 500)
        for detail in ('参数方案', '相对权重', 'scoring_profile', 'sha256', 'sha-256', 'hash', '哈希', 'synthetic-test-formula'):
            self.assertNotIn(detail, self.app.model_detail.text.lower())

    def test_feedback_from_current_result_links_exact_saved_snapshot(self):
        self.app._show_results([forecast()], save_new=True)
        first_id = self.app.result_ids[0]
        second_id = self.store.save_forecast(forecast(70), issued_at_utc=ISSUED)
        self.app.refresh_history()
        self.app._feedback_for_active()
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[3])
        self.app.observed_time_var.set('19:00')
        self.app.feedback_notes.text = 'Bright red clouds.'
        self.app._save_feedback()
        self.errors.assert_not_called()
        self.assertEqual(len(self.store.list_feedback(prediction_id=first_id)), 1)
        self.assertEqual(self.store.list_feedback(prediction_id=second_id), [])
        self.assertEqual(self.store.get_prediction(first_id)['score'], 19.4)
        self.assertIs(self.app.tabs.selected, self.app.feedback_tab)

    def test_switching_to_unobserved_does_not_save_zero_or_old_observation_time(self):
        self.app._show_results([forecast()], save_new=True)
        prediction_id = self.app.result_ids[0]
        self.app._feedback_for_active()
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app.observed_time_var.set('19:00')
        self.app.observed_var.set(gui.OBSERVED_NO)
        self.app._observed_changed()
        self.app._save_feedback()
        self.errors.assert_not_called()
        row = self.store.list_feedback(prediction_id=prediction_id)[0]
        self.assertFalse(row['observed'])
        self.assertIsNone(row['quality'])
        self.assertIsNone(row['observed_at_local'])

    def test_structured_actual_times_and_colors_link_exact_selected_snapshot(self):
        self.app._show_results([forecast()], save_new=True)
        prediction_id = self.app.result_ids[0]
        other = self.store.save_forecast(forecast(70), issued_at_utc=ISSUED)
        self.app.refresh_history()
        self.app._feedback_for_active()
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app._observed_changed()
        self.app.quality_var.set(gui.QUALITY_NAMES[3])
        self.app.onset_var.set('18:20')
        self.app.peak_var.set('18:43')
        self.app.end_var.set('19:00')
        self.app.colors_var.set('橙红、粉色')
        self.app.sky_type_var.set('云彩着色')
        self.app._save_feedback()
        self.errors.assert_not_called()
        row = self.store.get_prediction(prediction_id)
        self.assertEqual(row['timing_details']['onset_local'], DAY + 'T18:20:00+02:00')
        self.assertEqual(row['timing_details']['peak_local'], DAY + 'T18:43:00+02:00')
        self.assertEqual(row['timing_details']['end_local'], DAY + 'T19:00:00+02:00')
        self.assertEqual(row['timing_details']['colors'], '橙红、粉色')
        self.assertEqual(row['timing_details']['sky_type'], 'clouds')
        self.assertEqual(row['score'], 19.4)
        self.assertEqual(self.store.get_prediction(other)['timing_details'], {})

    def test_unobserved_clears_and_disables_all_actual_timing_controls(self):
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app._observed_changed()
        for variable in (self.app.onset_var, self.app.peak_var, self.app.end_var):
            variable.set('18:30')
        self.app.colors_var.set('红')
        self.app.sky_type_var.set('两者都有')
        self.app.observed_var.set(gui.OBSERVED_NO)
        self.app._observed_changed()
        self.assertTrue(all(variable.get() == '' for variable in (self.app.onset_var, self.app.peak_var, self.app.end_var, self.app.colors_var)))
        self.assertEqual(self.app.sky_type_var.get(), '不确定')
        self.assertTrue(all(widget.config['state'] == 'disabled' for widget in self.app.feedback_timing_entries.values()))
        self.assertEqual(self.app.colors_entry.config['state'], 'disabled')
        self.assertEqual(self.app.sky_type_combo.config['state'], 'disabled')
        self.app._save_feedback()
        self.errors.assert_not_called()
        self.assertEqual(self.store.list_feedback()[0]['timing_details'], {})

    def test_reversed_actual_timing_reports_error_without_partial_feedback(self):
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app.onset_var.set('19:00')
        self.app.end_var.set('18:30')
        self.app._save_feedback()
        self.errors.assert_called_once()
        self.assertEqual(self.store.list_feedback(), [])

    def test_partial_actual_timing_does_not_fill_missing_onset_or_end(self):
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app.peak_var.set('18:40')
        self.app.colors_var.set('金黄')
        self.app._save_feedback()
        self.errors.assert_not_called()
        details = self.store.list_feedback()[0]['timing_details']
        self.assertEqual(set(details), {'peak_local', 'colors', 'sky_type'})
        self.assertEqual(details['sky_type'], 'unknown')

    def test_reopening_dst_actual_times_preserves_offset_when_saving_revision(self):
        first = self.store.save_feedback(date='2025-10-26', quality=2,
            observed_at_local='2025-10-26T02:15:00+01:00', timing_details={
                'onset_local': '2025-10-26T02:50:00+02:00',
                'peak_local': '2025-10-26T02:10:12.123456+01:00',
                'end_local': '2025-10-26T02:20:00+01:00',
                'colors': '粉紫', 'sky_type': 'both'})
        original = self.store.list_feedback()[0]
        self.app._fill_observation(original)
        self.app._observed_changed()
        self.assertEqual(self.app.onset_var.get(), '02:50+02:00')
        self.assertEqual(self.app.peak_var.get(), '02:10:12.123456+01:00')
        self.assertEqual(self.app.sky_type_var.get(), '两者都有')
        self.app._save_feedback()
        self.errors.assert_not_called()
        updated = self.store.list_feedback()[0]
        self.assertEqual(updated['supersedes_id'], first)
        self.assertEqual(updated['timing_details'], original['timing_details'])
        self.assertEqual(updated['observed_at_local'], original['observed_at_local'])

    def test_switching_prediction_does_not_copy_actual_times_to_another_snapshot(self):
        first = self.store.save_forecast(forecast(), issued_at_utc=ISSUED)
        second = self.store.save_forecast(forecast(70), issued_at_utc=ISSUED)
        self.store.save_feedback(first, DAY, quality=3,
                                 timing_details={'peak_local': DAY + 'T18:40:00', 'colors': '红', 'sky_type': 'clouds'})
        self.app.refresh_history()
        self.app._choose_prediction(first)
        self.assertTrue(self.app.peak_var.get().startswith('18:40'))
        self.assertEqual(self.app.colors_var.get(), '红')
        self.app._choose_prediction(second)
        self.assertEqual(self.app.peak_var.get(), '')
        self.assertEqual(self.app.colors_var.get(), '')
        self.assertEqual(self.app.sky_type_var.get(), '不确定')
        self.assertIsNone(self.app.feedback_supersedes_id)

    def test_actual_onset_naive_dst_ambiguity_reaches_store_validation(self):
        self.app.feedback_date_var.set('2025-10-26')
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app.onset_var.set('02:30')
        self.app._save_feedback()
        self.errors.assert_called_once()
        self.assertEqual(self.store.list_feedback(), [])

    def extended_timing_result(self):
        day = date.fromisoformat(DAY)
        sunset = core.sunset_time(day)
        points = core.sample_points(core.BASEL_LAT, core.BASEL_LON,
                                    core.solar_position(sunset, core.BASEL_LAT, core.BASEL_LON)[1])
        locations = fixture_locations(points, sunset)
        analysis = twilight_timing.build_twilight_analysis(day, core.BASEL_LAT, core.BASEL_LON,
                                                           sunset=sunset, points=points, locations=locations)
        result = forecast()
        for model, marker in zip(result['models'], (20, 40, 60)):
            saved = copy.deepcopy(analysis)
            for row in saved['timeline']:
                row['weather_condition_index'] = marker
            saved['timeline'][0]['weather_condition_index'] = marker + 20
            model['twilight_analysis'] = saved
        return result

    def synthetic_ensemble(self):
        day = date.fromisoformat(DAY)
        payload = fixture_payload(day=day, member_rain=True)
        client = fixture_client(payload, retrieved_at_utc=ISSUED)
        return ensemble_forecast.run_ensemble(day, model='meteoswiss_icon_ch1',
                                             client=client, now=datetime.fromisoformat(ISSUED))

    def test_legacy_prediction_shows_astronomy_without_expanding_old_weather_scores(self):
        original = forecast()
        self.app._set_timing_result(original)
        self.assertEqual(len(self.app.timing_table.rows), 25)
        self.assertEqual(len(self.app.phase_table.rows), 5)
        self.assertEqual(len(self.app.height_table.rows), 5)
        self.assertTrue(all(row[3] == '—' for row in self.app.timing_table.rows.values()))
        self.assertEqual(self.app.timing_analysis['weather_data']['valid_samples'], 0)
        self.assertIn('未从原有天气指数外推', self.app.timing_sample_detail.text)
        self.assertIn('不是经过验证', self.app.phase_detail.text)
        self.assertIn('不是本次实测或模型预报的云高', self.app.geometry_detail.text)
        self.assertEqual(original, forecast())
        self.assertEqual(self.store.list_predictions(), [])

    def test_timing_curve_selection_uses_saved_selected_model_and_reference_sunset_row(self):
        result = self.extended_timing_result()
        before = copy.deepcopy(result)
        self.app._set_timing_result(result, model_id='icon_eu')
        self.assertEqual(self.app.timing_chosen_model, 'icon_eu')
        self.assertEqual(self.app.timing_table.rows['12'][3], '40.0')
        self.assertEqual(self.app.timing_table.selection(), ('12',))
        self.assertEqual(self.app.timing_table.rows['0'][3], '60.0')
        self.assertIn('最高值不能解释为最红、最亮或最美', self.app.timing_sample_detail.text)
        label = next(key for key, value in self.app.timing_model_choices.items() if value == 'meteoswiss_icon_ch2')
        self.app.timing_model_var.set(label)
        self.app._select_timing_model()
        self.assertEqual(self.app.timing_table.rows['12'][3], '60.0')
        self.assertEqual(self.app.timing_chosen_model, 'meteoswiss_icon_ch2')
        self.assertEqual(result, before)

    def test_explicit_astronomy_selection_stays_astronomy_with_model_options_retained(self):
        result = self.extended_timing_result()
        self.app._set_timing_result(result)
        self.assertEqual(self.app.timing_chosen_model, 'icon_d2')
        label = next(key for key, value in self.app.timing_model_choices.items() if value is None)
        self.app.timing_model_var.set(label)
        self.app._select_timing_model()
        self.assertIsNone(self.app.timing_chosen_model)
        self.assertTrue(all(row['weather_condition_index'] is None for row in self.app.timing_analysis['timeline']))
        self.assertEqual(set(self.app.timing_model_choices.values()), {None, 'icon_d2', 'icon_eu', 'meteoswiss_icon_ch2'})
        self.assertIs(self.app.timing_result, result)

    def test_astronomy_only_button_uses_selected_date_without_weather_request_or_history(self):
        self.app.date_var.set(DAY)
        with patch.object(core.urllib.request, 'urlopen', side_effect=AssertionError('astronomy must not fetch')) as network:
            self.app._astronomy_only()
        network.assert_not_called()
        self.errors.assert_not_called()
        self.assertEqual(self.app.timing_analysis['date'], DAY)
        self.assertEqual(self.app.timing_analysis['status'], 'astronomy_only')
        self.assertIs(self.app.tabs.selected, self.app.detail_tab)
        self.assertIs(self.app.detail_sections.selected, self.app.timing_tab)
        self.assertEqual(self.store.list_predictions(), [])
        self.assertEqual(self.app.results, [])

    def test_timing_failure_clears_stale_rows_and_keeps_baseline_prediction(self):
        self.app._show_results([forecast()], save_new=True)
        prediction_id = self.app.result_ids[0]
        self.assertEqual(len(self.app.timing_table.rows), 25)
        self.app._set_timing_result({'date': 'invalid date', 'score': 90, 'models': []})
        self.assertIsNone(self.app.timing_analysis)
        self.assertEqual(self.app.timing_table.rows, {})
        self.assertEqual(self.app.phase_table.rows, {})
        self.assertEqual(self.app.height_table.rows, {})
        self.assertIn('无法计算', self.app.timing_headline.get())
        self.assertEqual(self.store.get_prediction(prediction_id)['score'], 19.4)

    def test_ensemble_snapshot_helper_deepcopies_and_never_promotes_failed_quantiles(self):
        diagnostic = self.synthetic_ensemble()
        saved = gui.ensemble_history_snapshot(diagnostic)
        self.assertEqual(saved['forecast_role'], 'ensemble_diagnostic')
        self.assertEqual(saved['score'], diagnostic['quantiles']['p50'])
        self.assertEqual(saved['models'][0]['model'], 'ensemble:meteoswiss_icon_ch1')
        diagnostic['member_scores'][0]['score'] = 0
        self.assertNotEqual(saved['ensemble_diagnostic']['member_scores'][0]['score'], 0)
        diagnostic['quantiles_available'] = False
        diagnostic['quantiles']['p50'] = 99
        unavailable = gui.ensemble_history_snapshot(diagnostic)
        self.assertIsNone(unavailable['score'])
        self.assertIsNone(unavailable['models'][0]['score'])

    def test_ensemble_completion_saves_independent_snapshot_without_replacing_main_or_week(self):
        self.app._show_results([forecast()], save_new=True)
        short_id = self.app.result_ids[0]
        weekly = self.synthetic_week()
        self.app.weekly_results, self.app.weekly_ids = weekly, {0: 'unchanged-week-id'}
        diagnostic = self.synthetic_ensemble()
        output = Path(self.temp.name) / 'ensemble_results'
        output.mkdir()
        (output / 'ensemble_summary.json').write_text(json.dumps(diagnostic), encoding='utf-8')
        self.app.run_script_name = 'ensemble_forecast.py'
        self.app._finished(0, output)
        self.errors.assert_not_called()
        self.assertEqual(len(self.store.list_predictions()), 2)
        self.assertEqual(self.app.result_ids[0], short_id)
        self.assertEqual(self.app.results[0]['score'], 19.4)
        self.assertEqual(self.app.weekly_results, weekly)
        self.assertEqual(self.app.weekly_ids, {0: 'unchanged-week-id'})
        saved = self.store.get_prediction(self.app.ensemble_prediction_id)
        self.assertEqual(saved['forecast_role'], 'ensemble_diagnostic')
        self.assertEqual(saved['score'], diagnostic['quantiles']['p50'])
        self.assertEqual(saved['snapshot']['ensemble_diagnostic'], diagnostic)
        self.assertEqual(len(self.app.member_table.rows), 11)
        self.assertIn('有效成员 11 / 11', self.app.ensemble_summary_var.get())

    def test_ensemble_feedback_and_history_reopen_target_ensemble_snapshot(self):
        diagnostic = self.synthetic_ensemble()
        self.app._show_ensemble(diagnostic, save_new=True)
        ensemble_id = self.app.ensemble_prediction_id
        self.app._show_results([forecast()], save_new=True)
        short_id = self.app.result_ids[0]
        self.app._feedback_for_ensemble()
        self.assertEqual(self.app.prediction_choices[self.app.feedback_prediction_var.get()], ensemble_id)
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app.peak_var.set('18:40')
        self.app.colors_var.set('红')
        self.app._save_feedback()
        self.errors.assert_not_called()
        self.assertEqual(len(self.store.list_feedback(prediction_id=ensemble_id)), 1)
        self.assertEqual(self.store.list_feedback(prediction_id=short_id), [])
        key = next(key for key, row in self.app.history_rows.items() if row['prediction_id'] == ensemble_id)
        self.app.history_table.selection_set(key)
        self.app._history_to_feedback()
        self.assertEqual(self.app.ensemble_prediction_id, ensemble_id)
        self.assertEqual(self.app.result_ids[0], short_id)
        self.assertEqual(self.app.ensemble_diagnostic, diagnostic)
        self.assertEqual(self.app.colors_var.get(), '红')
        self.assertIs(self.app.tabs.selected, self.app.feedback_tab)
        self.assertEqual(len(self.store.list_predictions()), 2)

    def test_ensemble_failed_run_does_not_reimport_unchanged_old_summary(self):
        output = Path(self.temp.name) / 'old_ensemble'
        output.mkdir()
        (output / 'ensemble_summary.json').write_text(json.dumps(self.synthetic_ensemble()), encoding='utf-8')
        self.app.run_script_name = 'ensemble_forecast.py'
        self.app.summary_before = self.app._summary_signature(output, 'ensemble_summary.json')
        self.app._finished(1, output)
        self.assertIsNone(self.app.ensemble_diagnostic)
        self.assertIsNone(self.app.ensemble_prediction_id)
        self.assertEqual(self.store.list_predictions(), [])
        self.assertTrue(any('旧结果' in item for item in self.app.logs))

    def test_selected_member_explains_own_scenario_without_claiming_observed_weather(self):
        diagnostic = self.synthetic_ensemble()
        self.app._show_ensemble(diagnostic)
        self.app.member_table.selection_set('3')
        self.app._select_member()
        member = diagnostic['member_scores'][3]
        self.assertIn('member03', self.app.member_detail.text)
        self.assertIn(gui.display_score(member['score']), self.app.member_detail.text)
        self.assertIn('不能把该成员当作最终实况', self.app.member_detail.text)
        self.assertIn('ICON-CH1', self.app.member_detail.text)

    def test_ensemble_start_freezes_profile_and_leaves_existing_forecast_selection(self):
        self.app._show_results([forecast()], save_new=True)
        short_id = self.app.result_ids[0]
        self.app._show_ensemble(self.synthetic_ensemble(), save_new=True)
        profile = profiles.make_profile('ensemble custom', {'canvas': 20, 'corridor': 35, 'view': 15, 'rain': 15, 'transparency': 15})
        self.app.active_profile = profile
        output = Path(self.temp.name) / 'new_ensemble'
        with patch.object(gui.threading, 'Thread') as thread:
            self.app._start(['--date', DAY, '--model', 'meteoswiss_icon_ch1', '--output', str(output)],
                            output, script_name='ensemble_forecast.py')
        self.errors.assert_not_called()
        worker_args = thread.call_args.kwargs['args']
        arguments = worker_args[1]
        saved = profiles.load_profile_file(arguments[arguments.index('--profile-file') + 1])
        self.assertEqual(saved['profile_sha256'], profile['profile_sha256'])
        self.assertEqual(self.app.result_ids[0], short_id)
        self.assertEqual(self.app.results[0]['score'], 19.4)
        self.assertIsNone(self.app.ensemble_prediction_id)
        self.assertIsNone(self.app.ensemble_diagnostic)
        self.assertIs(self.app.tabs.selected, self.app.detail_tab)
        self.assertIs(self.app.detail_sections.selected, self.app.ensemble_tab)
        self.assertTrue(all(button.config['state'] == 'disabled' for button in self.app._run_buttons()))

    def test_ensemble_quality_gate_shows_unknown_instead_of_stale_numeric_median(self):
        diagnostic = self.synthetic_ensemble()
        diagnostic.update(quantiles_available=False, n_valid=4, status='error')
        diagnostic['quantiles']['p50'] = 99
        self.app._show_ensemble(diagnostic, save_new=True)
        saved = self.store.get_prediction(self.app.ensemble_prediction_id)
        self.assertIsNone(saved['score'])
        self.assertIn('资料不足，不显示分位数', self.app.ensemble_summary_var.get())
        self.assertNotIn('中位数 99', self.app.ensemble_summary_var.get())

    def test_history_reopen_preserves_selected_snapshot_and_feedback_revision_link(self):
        first = self.store.save_forecast(forecast(), issued_at_utc=ISSUED)
        second = self.store.save_forecast(forecast(70), issued_at_utc=ISSUED)
        first_feedback = self.store.save_feedback(prediction_id=first, date=DAY, quality=2,
            observed=True, observed_at_local=DAY + 'T19:00:00+02:00', notes='Original.')
        self.app.refresh_history()
        key = next(key for key, row in self.app.history_rows.items() if row['prediction_id'] == first)
        self.app.history_table.selection_set(key)
        self.app._history_to_feedback()
        self.assertEqual(self.app.result_ids[0], first)
        self.assertEqual(self.app.prediction_choices[self.app.feedback_prediction_var.get()], first)
        self.assertEqual(self.app.feedback_supersedes_id, first_feedback)
        self.assertEqual(len(self.store.list_predictions()), 2)
        self.app.quality_var.set(gui.QUALITY_NAMES[3])
        self.app.feedback_notes.text = 'Corrected.'
        self.app._save_feedback()
        self.errors.assert_not_called()
        self.assertEqual(len(self.store.list_feedback(prediction_id=first)), 2)
        self.assertEqual(self.store.list_feedback(prediction_id=second), [])
        self.assertEqual(self.store.get_prediction(first)['score'], 19.4)

    def test_date_only_history_observation_stays_unlinked_when_reopened(self):
        prediction_id = self.store.save_forecast(forecast(), issued_at_utc=ISSUED)
        feedback_id = self.store.save_feedback(date=DAY, quality=1, observed=True,
            observed_at_local=DAY + 'T19:00:00+02:00', notes='Unlinked observation.')
        self.app.refresh_history()
        key = next(key for key, row in self.app.history_rows.items() if row['prediction_id'] is None)
        self.app.history_table.selection_set(key)
        self.app._history_to_feedback()
        self.assertIsNone(self.app.prediction_choices[self.app.feedback_prediction_var.get()])
        self.assertEqual(self.app.feedback_supersedes_id, feedback_id)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app._save_feedback()
        self.errors.assert_not_called()
        self.assertEqual(self.store.list_feedback(prediction_id=prediction_id), [])
        self.assertEqual(len(self.store.list_feedback(date=DAY)), 2)

    def test_prediction_choice_labels_do_not_collapse_same_minute_same_score_snapshots(self):
        for marker in range(17):
            record = forecast()
            record['synthetic_dedup_marker'] = marker
            self.store.save_forecast(record, issued_at_utc=ISSUED)
        self.app.refresh_history()
        self.assertEqual(len(self.store.list_predictions()), 17)
        self.assertEqual(len(self.app.prediction_choices) - 1, 17)
        for row in self.store.list_predictions():
            self.app._choose_prediction(row['prediction_id'])
            self.assertEqual(self.app.prediction_choices[self.app.feedback_prediction_var.get()], row['prediction_id'])

    def test_explicit_import_is_marked_unverified_and_does_not_infer_feedback(self):
        record = forecast()
        record['observation_label'] = {'quality': 3, 'positive': True}
        source = Path(self.temp.name) / 'old_summary.json'
        source.write_text(json.dumps({'generated_at_utc': ISSUED, 'results': [record]}))
        with patch.object(gui.filedialog, 'askopenfilename', return_value=str(source)):
            self.app._import_predictions()
        self.errors.assert_not_called()
        rows = self.store.list_predictions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['timing_classification'], 'imported_unverified')
        self.assertFalse(rows[0]['is_prospective'])
        self.assertEqual(self.store.list_feedback(), [])
        self.assertIn('未核验', gui.timing_label(rows[0]))

    def test_history_types_and_unknown_observation_remain_distinct(self):
        cases = [('single-run', '历史预报回测'), ('reconstruction', '历史天气重建')]
        for source, expected in cases:
            prediction_id = self.store.save_forecast(forecast(source=source), issued_at_utc=ISSUED)
            self.assertEqual(gui.timing_label(self.store.get_prediction(prediction_id)), expected)
        unknown = {'observation': {'observed': False, 'quality': None}}
        negative = {'observation': {'observed': True, 'quality': 0}}
        self.assertNotEqual(gui.observation_label(unknown), gui.observation_label(negative))
        self.assertIn('未观察', gui.observation_label(unknown))
        self.assertIn('未见明显彩霞', gui.observation_label(negative))

    def synthetic_week(self):
        now = datetime(2026, 10, 14, 10, tzinfo=timezone.utc)
        with patch.object(weekly_forecast, 'run_date', side_effect=lambda day, **kwargs: week_record(day, 70)):
            return weekly_forecast.run_week(now=now, client=Mock())['results']

    def test_optional_ecmwf_checkbox_is_respected_without_forcing_it_into_short_term_set(self):
        self.assertEqual(self.app._models(), ','.join(gui.SHORT_MODEL_IDS))
        self.app.model_vars['ecmwf_ifs'].set(True)
        self.assertEqual(self.app._models(), ','.join((*gui.SHORT_MODEL_IDS, 'ecmwf_ifs')))
        self.assertIn('ecmwf_ifs', self.app._models())
        for model in gui.MODEL_IDS:
            self.app.model_vars[model].set(True)
        self.assertEqual(self.app._models(), ','.join(gui.MODEL_IDS))

    def test_single_future_ecmwf_prediction_explains_real_lead_without_changing_score(self):
        future_day = gui.zurich_today() + timedelta(days=6)
        result = week_record(future_day, 70.0)
        self.app._show_results([result], save_new=True)
        saved = self.store.get_prediction(self.app.result_ids[0])
        self.assertEqual(saved['lead_days'], 6)
        self.assertEqual(saved['score'], 70.0)
        self.assertEqual(saved['snapshot']['models'][0]['score'], 70.0)
        self.assertNotEqual(saved.get('forecast_role'), 'weekly_trend')
        self.assertEqual(saved['horizon_note'], gui.forecast_horizon_note(6))
        self.assertIn('ECMWF', self.app.model_detail.text)

    def test_week_button_uses_dedicated_ecmwf_runner_without_short_model_arguments(self):
        self.app._start = Mock()
        self.app._models = Mock(side_effect=AssertionError('weekly request must not read short model choices'))
        with patch.object(gui, 'zurich_today', return_value=date(2026, 10, 22)):
            self.app._week()
        args, output = self.app._start.call_args.args
        self.assertEqual(self.app._start.call_args.kwargs['script_name'], 'weekly_forecast.py')
        self.assertEqual(args[args.index('--start-date')+1], '2026-10-23')
        self.assertEqual(args[args.index('--days')+1], '7')
        self.assertNotIn('--models', args)

    def test_week_completion_saves_all_seven_and_displays_trend_roles(self):
        rows = self.synthetic_week()
        output = Path(self.temp.name) / 'week'
        output.mkdir()
        (output / 'summary.json').write_text(json.dumps({'results': rows, 'forecast_role': 'weekly_trend'}))
        self.app._finished(0, output)
        self.errors.assert_not_called()
        self.assertEqual(len(self.store.list_predictions()), 7)
        self.assertEqual(len(self.app.weekly_table.rows), 7)
        self.assertEqual(len(self.app.weekly_ids), 7)
        self.app.weekly_table.selection_set('6')
        self.app._select_weekly_result()
        self.assertEqual(self.app.weekly_table.rows['6'][1], '7天')
        saved = self.store.get_prediction(self.app.weekly_ids[6])
        self.assertEqual(saved['lead_days'], 7)
        self.assertEqual(saved['forecast_role'], 'weekly_trend')
        self.assertEqual(saved['horizon_note'], rows[6]['horizon_note'])
        self.assertIn('ECMWF', self.app.weekly_detail.text)
        self.assertTrue(all('一周趋势' in gui.timing_label(row) for row in self.store.list_predictions()))

    def test_week_feedback_remains_linked_to_week_snapshot_after_a_short_forecast(self):
        rows = self.synthetic_week()
        self.app._show_results(rows, save_new=True)
        selected_id = self.app.weekly_ids[4]
        self.app._show_results([forecast(19.4)], save_new=True)
        short_id = self.app.result_ids[0]
        self.assertNotEqual(selected_id, short_id)
        self.app.weekly_table.selection_set('4')
        self.app._feedback_for_weekly()
        self.assertEqual(self.app.prediction_choices[self.app.feedback_prediction_var.get()], selected_id)
        self.assertEqual(self.app.feedback_date_var.get(), rows[4]['date'])
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app.observed_time_var.set('19:00')
        self.app._save_feedback()
        self.errors.assert_not_called()
        self.assertEqual(len(self.store.list_feedback(prediction_id=selected_id)), 1)
        self.assertEqual(self.store.list_feedback(prediction_id=short_id), [])
        self.assertEqual(self.store.get_prediction(selected_id)['score'], 70)

    def edit_diy_weights(self, values, name='My corridor profile'):
        self.app.profile_name_var.set(name)
        for key, value in values.items():
            self.app.weight_vars[key].set(str(value))
        self.app._diy_dirty = True

    def test_untouched_default_editor_retains_exact_frozen_exponents(self):
        draft = self.app._draft_diy('Renamed default copy')
        self.assertTrue(draft['uses_default_formula'])
        self.assertEqual(draft['exponents'], profiles.default_profile()['exponents'])
        self.assertEqual(self.app.profile_store.load_active()['id'], 'default')

    def test_diy_save_applies_profile_and_remembers_selection_after_reopening(self):
        self.edit_diy_weights({'canvas': 5, 'corridor': 50, 'view': 15, 'rain': 15, 'transparency': 15})
        self.app._save_diy_profile()
        self.errors.assert_not_called()
        chosen = self.app.active_profile
        self.assertEqual(chosen['name'], 'My corridor profile')
        self.assertNotEqual(chosen['id'], 'default')
        reopened = profiles.ProfileStore(Path(self.temp.name) / 'profiles')
        self.assertEqual(reopened.load_active()['profile_sha256'], chosen['profile_sha256'])
        self.assertEqual(reopened.load(chosen['id'])['weights_pct']['corridor'], 50)

    def test_normalization_does_not_apply_unsaved_editor_changes(self):
        original = copy.deepcopy(self.app.active_profile)
        self.edit_diy_weights(dict.fromkeys(profiles.FACTOR_KEYS, 20), name='Unapplied equal weights')
        self.app._normalize_diy()
        self.errors.assert_not_called()
        self.assertAlmostEqual(sum(self.app.diy_loaded_profile['weights_pct'].values()), 100)
        self.assertEqual(self.app.active_profile, original)
        self.assertEqual(self.app.profile_name_var.get(), 'Unapplied equal weights')
        self.assertEqual(self.app.profile_store.load_active()['id'], 'default')

    def test_saved_profile_can_be_reapplied_and_default_restored_without_deleting_it(self):
        profile = profiles.make_profile('Saved custom', {'canvas': 50, 'corridor': 5, 'view': 15, 'rain': 15, 'transparency': 15})
        self.app.profile_store.save(profile)
        self.app._refresh_profile_choices(profile['id'])
        self.app._apply_diy_profile()
        self.assertEqual(self.app.active_profile['id'], profile['id'])
        self.app._reset_diy_profile()
        self.errors.assert_not_called()
        self.assertEqual(self.app.active_profile['id'], 'default')
        self.assertEqual(self.app.profile_store.load_active()['id'], 'default')
        self.assertEqual(self.app.profile_store.load(profile['id'])['profile_sha256'], profile['profile_sha256'])

    def test_invalid_diy_values_do_not_change_active_profile_or_saved_store(self):
        before = copy.deepcopy(self.app.active_profile)
        before_count = len(self.app.profile_store.list_profiles())
        self.edit_diy_weights({'canvas': float('nan'), 'corridor': 50, 'view': 15, 'rain': 15, 'transparency': 15})
        self.app._save_diy_profile()
        self.errors.assert_called_once()
        self.assertEqual(self.app.active_profile, before)
        self.assertEqual(len(self.app.profile_store.list_profiles()), before_count)

    def test_diy_preview_changes_display_only_and_does_not_create_history_record(self):
        day = date(2026, 10, 15)
        sunset = core.sunset_time(day)
        points = core.sample_points(core.BASEL_LAT, core.BASEL_LON, core.solar_position(sunset, core.BASEL_LAT, core.BASEL_LON)[1])
        client = Mock()
        client.get.return_value = (fixture_locations(points, sunset), {'url': 'https://example.test/weather', 'retrieved_at_utc': ISSUED})
        original = core.run_date(day, models=['icon_eu'], client=client)
        self.app._show_results([original], save_new=True)
        before_result = copy.deepcopy(self.app.selected_result)
        before_ids = [row['prediction_id'] for row in self.store.list_predictions()]
        self.edit_diy_weights({'canvas': 5, 'corridor': 50, 'view': 15, 'rain': 15, 'transparency': 15})
        self.app._preview_diy()
        self.errors.assert_not_called()
        self.assertIn('DIY预览', self.app.diy_preview_text.text)
        self.assertIn('不写入预报历史', self.app.diy_preview_text.text)
        self.assertEqual(self.app.selected_result, before_result)
        self.assertEqual([row['prediction_id'] for row in self.store.list_predictions()], before_ids)
        self.assertEqual(self.app.active_profile['id'], 'default')

    def test_start_freezes_selected_profile_file_and_passes_it_to_worker(self):
        profile = profiles.make_profile('Run snapshot', {'canvas': 50, 'corridor': 5, 'view': 15, 'rain': 15, 'transparency': 15})
        self.app.active_profile = profile
        output = Path(self.temp.name) / 'profile_run'
        with patch.object(gui.threading, 'Thread') as thread:
            self.app._start(['predict', '--output', str(output)], output)
        self.errors.assert_not_called()
        thread.return_value.start.assert_called_once()
        program, arguments, passed_output = thread.call_args.kwargs['args']
        profile_path = Path(arguments[arguments.index('--profile-file')+1])
        self.assertEqual(passed_output, output)
        self.assertEqual(profiles.load_profile_file(profile_path)['profile_sha256'], profile['profile_sha256'])
        self.app.active_profile = profiles.default_profile()
        self.assertEqual(profiles.load_profile_file(profile_path)['profile_sha256'], profile['profile_sha256'])

    def test_weekly_day_selection_is_used_for_diy_preview(self):
        rows = self.synthetic_week()
        self.app._show_results(rows, save_new=True)
        self.app._show_results([forecast()], save_new=True)
        self.app.weekly_table.selection_set('4')
        self.app._select_weekly_result()
        self.assertEqual(self.app.timing_result['date'], rows[4]['date'])
        self.assertEqual(self.app.timing_chosen_model, 'ecmwf_ifs')
        self.edit_diy_weights({'canvas': 5, 'corridor': 50, 'view': 15, 'rain': 15, 'transparency': 15})
        def preview(result, selected_profile):
            return {**copy.deepcopy(result), 'scoring_profile': selected_profile}
        with patch.object(gui, 'reweight_result', side_effect=preview) as reweight:
            self.app._preview_diy()
        self.assertEqual(reweight.call_args.args[0]['date'], rows[4]['date'])
        self.assertIn(rows[4]['date'], self.app.diy_preview_text.text)
        self.errors.assert_not_called()

    def test_short_model_selection_after_weekly_selection_uses_short_result(self):
        self.app._show_results(self.synthetic_week(), save_new=True)
        self.app._show_results([forecast()], save_new=True)
        self.app.weekly_table.selection_set('4')
        self.app._select_weekly_result()
        self.app.model_table.selection_set('2')
        self.app._select_model()
        self.assertIn('ICON-CH2', self.app.model_detail.text)
        self.assertIn('74.1', self.app.model_detail.text)
        self.assertEqual(len(self.app.selected_result['models']), 3)
        self.assertEqual(self.app.timing_result['date'], DAY)
        self.assertEqual(self.app.timing_chosen_model, 'meteoswiss_icon_ch2')
        self.errors.assert_not_called()

    def test_gui_does_not_bypass_store_daylight_saving_time_validation(self):
        self.app.feedback_date_var.set('2026-03-29')
        self.app.observed_var.set(gui.OBSERVED_YES)
        self.app.quality_var.set(gui.QUALITY_NAMES[2])
        self.app.observed_time_var.set('02:30')
        self.app._save_feedback()
        self.errors.assert_called_once()
        self.assertEqual(self.store.list_feedback(), [])


if __name__ == '__main__':
    unittest.main()
