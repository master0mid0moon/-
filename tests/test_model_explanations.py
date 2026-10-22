"""Qualitative explanation contract checks using explicitly synthetic fixtures."""
import copy
import json
import re
import unittest

import model_explanations as e
import formula_reference as formula_reference


def model(model_id='icon_eu', score=19.4):
    weather = {'cloud_cover': 83, 'cloud_cover_low': 75, 'cloud_cover_mid': 25,
               'cloud_cover_high': 40, 'precipitation': 0.2,
               'relative_humidity_2m': 87, 'visibility': None}
    components = {'canvas': 0.65, 'light_corridor': 0.45, 'local_view': 0.47,
                  'precipitation_factor': 0.87, 'transparency': 0.92}
    return {
        'model': model_id, 'status': 'ok', 'score': score, 'components': components,
        'warnings': ['能见度缺失：使用湿度与低云代理；透明度未被直接验证。'],
        'timeline': [
            {'time_local': '2026-10-15T18:42:00+02:00', 'score': score,
             'center_weather': weather,
             'components': {**components, 'transparency_source': 'humidity_lowcloud_proxy_missing_visibility'},
             'spatial_weather': [{'point': 'center', 'weather': weather},
                                 {'point': 'ray0_40', 'weather': weather}],
             'spatial_coverage': {'canvas': 5, 'corridor': 9, 'ray_counts': [3, 3, 3]}}
        ],
    }


def ensemble():
    return {'date': '2026-10-15', 'source': 'forecast', 'score': 19.4,
            'models': [model('icon_d2', 17.2), model('icon_eu', 19.4), model('meteoswiss_icon_ch2', 74.1)],
            'model_min': 17.2, 'model_max': 74.1, 'models_requested': 3, 'models_successful': 3,
            'warnings': ['0–100是指数，不是概率。']}


class ModelExplanationTests(unittest.TestCase):
    def test_known_catalog_identifies_provider_and_primary_sources(self):
        for model_id in ('icon_d2', 'icon_eu', 'meteoswiss_icon_ch2'):
            with self.subTest(model=model_id):
                item = e.MODEL_CATALOG[model_id]
                self.assertTrue(item['name'])
                self.assertTrue(item['provider'])
                self.assertTrue(item['source_urls'])
                self.assertTrue(all(url.startswith('https://') for url in item['source_urls']))
                self.assertTrue(item['limitations'])

    def test_ensemble_explains_median_instead_of_arithmetic_mean(self):
        text = e.explain_ensemble(ensemble())
        self.assertIsInstance(text, str)
        self.assertIn('中位数', text)
        self.assertIn('19.4', text)
        self.assertIn('17.2', text)
        self.assertIn('74.1', text)
        self.assertNotIn('36.9', text)  # arithmetic mean of these three scores
        self.assertTrue(re.search(r'不是.{0,5}概率|不代表.{0,5}概率|非概率', text))

    def test_missing_model_is_not_turned_into_bad_weather_or_zero(self):
        result = ensemble()
        result['models'][1] = {'model': 'icon_eu', 'status': 'error', 'score': None, 'error': 'HTTP 429 unavailable'}
        result['models'][0]['score'] = 30
        result['models'][2]['score'] = 70
        result['score'] = 50
        result['models_successful'] = 2
        text = e.explain_ensemble(result)
        self.assertIn('50', text)
        explanation = e.explain_model(result['models'][1], result)
        self.assertIsNone(explanation.get('score'))
        self.assertTrue(explanation['summary'])
        all_text = json.dumps(explanation, ensure_ascii=False)
        self.assertIn('429', all_text)
        self.assertTrue(any(word in all_text for word in ('缺失', '未', '无法', '不足', '失败')))

    def test_component_coefficients_are_not_claimed_as_additive_points(self):
        explanation = e.explain_model(model(), ensemble())
        self.assertIsInstance(explanation['components'], list)
        self.assertTrue(explanation['components'])
        by_key = {item['key']: item for item in explanation['components']}
        self.assertAlmostEqual(by_key['canvas']['value'], 0.65)
        self.assertEqual(by_key['canvas']['unit'], '无量纲系数')
        self.assertTrue(by_key['canvas']['meaning'])
        for component in explanation['components']:
            self.assertNotIn('contribution_points', component)
            self.assertNotIn('points_added', component)
        text = json.dumps(explanation, ensure_ascii=False)
        self.assertIsNone(re.search(r'云幕.{0,8}[+−-]\d+(?:\.\d+)?\s*分', text))

    def test_missing_optional_visibility_remains_explicit_uncertainty(self):
        explanation = e.explain_model(model(), ensemble())
        text = json.dumps(explanation, ensure_ascii=False)
        self.assertIn('能见度', text)
        self.assertTrue(any(word in text for word in ('缺失', '代理', '未知', '未验证')))
        self.assertTrue(explanation['limitations'])

    def test_actual_cloud_coverage_and_coefficients_are_kept_distinct(self):
        explanation = e.explain_model(model(), ensemble())
        self.assertEqual(explanation['weather_medians']['cloud_cover_low'], 75)
        weather_text = explanation['forecast_weather_summary']
        self.assertIn('75', weather_text)
        self.assertIn('%', weather_text)
        components = {item['key']: item for item in explanation['components']}
        self.assertAlmostEqual(components['local_view']['value'], 0.47)
        self.assertEqual(components['local_view']['unit'], '无量纲系数')

    def test_missing_components_are_unknown_rather_than_ideal(self):
        record = model()
        record['components'] = {'canvas': None, 'light_corridor': None}
        record['timeline'] = []
        explanation = e.explain_model(record, ensemble())
        for component in explanation['components']:
            if component['key'] in ('canvas', 'light_corridor'):
                self.assertIsNone(component['value'])
                self.assertTrue(any(word in component['display_value'] for word in ('未知', '缺', '—', '不足', '未')))

    def test_no_visibility_or_humidity_is_explicit_unknown_discount(self):
        record = model()
        record['timeline'][0]['components']['transparency_source'] = 'unknown_neutral_discount'
        record['timeline'][0]['center_weather']['relative_humidity_2m'] = None
        explanation = e.explain_model(record, ensemble())
        self.assertTrue(any('未知' in item and '透明度' in item for item in explanation['limitations']))

    def test_absent_timeline_container_does_not_fabricate_local_weather(self):
        record = model()
        record['timeline'] = None
        explanation = e.explain_model(record, ensemble())
        self.assertTrue(all(value is None for value in explanation['weather_medians'].values()))
        self.assertTrue(explanation['limitations'])

    def test_ecmwf_catalog_has_distinct_provider_and_long_range_role(self):
        item = e.MODEL_CATALOG['ecmwf_ifs']
        self.assertIn('ECMWF', item['provider'])
        self.assertTrue(item['source_urls'])
        self.assertTrue(item['horizon'])

    def test_ecmwf_only_ensemble_does_not_claim_all_models_are_icon(self):
        result = ensemble()
        result['models'] = [model('ecmwf_ifs', 74.1)]
        result['score'] = 74.1
        text = e.explain_ensemble(result)
        self.assertIn('74.1', text)
        self.assertIn('ECMWF', text)
        self.assertNotIn('三个默认模型均属于 ICON', text)
        self.assertNotIn('三个模型都属于ICON', text)

    def test_long_range_note_is_qualitative_and_does_not_alter_forecast(self):
        record = model('ecmwf_ifs', 74.1)
        result = ensemble()
        result['models'] = [record]
        result['lead_days'] = 6
        original = copy.deepcopy(record)
        explanation = e.explain_model(record, result)
        self.assertEqual(record, original)
        self.assertEqual(explanation['lead_days'], 6)
        self.assertTrue(explanation['horizon_note'])
        self.assertTrue(any(word in explanation['horizon_note'] for word in ('趋势', '不确定', '提前')))
        self.assertNotRegex(explanation['horizon_note'], r'成功概率[为约是 ]*\d|准确率[为约是 ]*\d')
        self.assertNotEqual(e.forecast_horizon_note(1), e.forecast_horizon_note(6))

    def test_unknown_model_is_handled_without_invented_catalog_identity(self):
        explanation = e.explain_model(model('future_unknown_model'), ensemble())
        self.assertEqual(explanation['model_id'], 'future_unknown_model')
        self.assertTrue(explanation['name'])
        self.assertTrue(explanation['limitations'])

    def test_complete_formula_reference_exposes_frozen_constants_and_weight_mapping(self):
        text = formula_reference.reference_text()
        for exact in ('0.72*l_j*(1-l_j)', '0.78*l_j^1.5', '0.15*m_j^1.5',
                      '1-0.88*l0^1.7', 'exp(-0.70*P)',
                      '100*C^0.70*K^0.80*B^1.00*R^1.00*T^1.00',
                      'a_i = 4.5*p_i/100'):
            with self.subTest(formula=exact):
                self.assertIn(exact, text)
        self.assertIn('不是各机构分别提供了不同的官方晚霞评分公式', text)
        self.assertIn('不是“五项各拿若干分再相加”', text)

    def test_cloud_reference_explains_overlap_and_keeps_provider_equations_schematic(self):
        sections = {section['id']: section for section in formula_reference.reference_sections()}
        self.assertIn('不能相加', sections['clouds']['title'])
        self.assertIn('不该把三者归一化到总和 100%', sections['clouds']['text'])
        self.assertIn('连续方程示意', sections['nwp']['text'])
        self.assertTrue(sections['nwp']['source_urls'])
        before = formula_reference.reference_text()
        sections['nwp']['text'] = 'Caller changed this local copy.'
        self.assertEqual(formula_reference.reference_text(), before)

    def test_component_explanation_uses_saved_custom_exponents_and_relative_weights(self):
        result = ensemble()
        result['scoring_profile'] = {
            'id': 'synthetic-custom', 'name': 'Synthetic saved profile', 'profile_sha256': 'synthetic-hash',
            'weights_pct': {'canvas': 5, 'corridor': 50, 'view': 15, 'rain': 15, 'transparency': 15},
            'exponents': {'canvas': 0.225, 'corridor': 2.25, 'view': 0.675, 'rain': 0.675, 'transparency': 0.675}}
        explanation = e.explain_model(model(), result)
        by_key = {item['key']: item for item in explanation['components']}
        self.assertAlmostEqual(by_key['light_corridor']['exponent'], 2.25)
        self.assertEqual(by_key['light_corridor']['weight_pct'], 50)
        self.assertAlmostEqual(by_key['light_corridor']['effective_multiplier'], 0.45**2.25)
        self.assertEqual(explanation['scoring_profile_sha256'], 'synthetic-hash')
        self.assertIn('Synthetic saved profile', explanation['summary'])

    def test_partial_custom_profile_metadata_does_not_invent_missing_default_weights(self):
        result = ensemble()
        result['scoring_profile'] = {'name': 'Incomplete saved profile', 'exponents': {'canvas': 0.225}}
        explanation = e.explain_model(model(), result)
        by_key = {item['key']: item for item in explanation['components']}
        self.assertIsNone(by_key['light_corridor']['exponent'])
        self.assertIsNone(by_key['light_corridor']['weight_pct'])
        self.assertAlmostEqual(by_key['canvas']['exponent'], 0.225)
        self.assertTrue(explanation['limitations'])

    def test_explanation_does_not_mutate_forecast_snapshot(self):
        record = model()
        original = copy.deepcopy(record)
        e.explain_model(record, ensemble())
        self.assertEqual(record, original)


if __name__ == '__main__':
    unittest.main()
