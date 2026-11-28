"""Balanced Background numerical, shared-path, UI and export regressions."""
import csv
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image
from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8
from thermal_toolkit.algorithms.parameters import AlgorithmStage
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.reports.histogram_weighted import save_histogram_weighted_intervals
from thermal_toolkit.ui.weighted_mapping_details import weighted_mapping_details_html
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame

KEY = 'histogram_weighted_balanced_background'


class BalancedBackgroundTests(unittest.TestCase):
    def setUp(self):
        self.previous = dict(weighted_aci.ACTIVE_WEIGHTED_ACI)
        weighted_aci.configure_weighted_aci({'enabled': False})
        self.raw = np.full((100, 100), 4500, np.uint16)
        self.raw.flat[-500:] = np.resize(np.arange(4590, 4800, dtype=np.uint16), 500)

    def tearDown(self):
        weighted_aci.configure_weighted_aci(self.previous)

    def test_default_off_preserves_legacy_output_and_old_configs(self):
        old = AlgorithmStage('histogram_weighted', parameters={'histogram_weighted_grid': 3})
        self.assertFalse(old.parameters[KEY])
        for grid in [1, 3]:
            for aci in [False, True]:
                weighted_aci.configure_weighted_aci({'enabled': aci})
                params = {'histogram_weighted_grid': grid, 'histogram_weighted_linear_blend': True}
                a, *_ = apply_tone_mapping(self.raw, 'histogram_weighted', 16383, params)
                b, *_ = apply_tone_mapping(self.raw, 'histogram_weighted', 16383, dict(params, **{KEY: False}))
                np.testing.assert_array_equal(a, b)

    def test_hand_calculated_background_and_hot_anchor(self):
        a = np.full((10, 10), 100, np.uint16)
        no_hot, info = histogram_weighted_mapping_native_u8(a, 255, balanced_background=True)
        self.assertFalse(info['hot_tail_active'])
        np.testing.assert_array_equal(no_hot, np.full_like(a, 112, dtype=np.uint8))
        a[-1] = 200
        original = a.copy()
        out, info = histogram_weighted_mapping_native_u8(a, 255, gain_limit=2, balanced_background=True)
        self.assertTrue(info['hot_tail_active'])
        self.assertEqual(info['background_target_gray'], 92)
        self.assertEqual(info['hot_knee_dn'], 120)
        self.assertEqual(info['hot_knee_gray'], 116)
        np.testing.assert_array_equal(out[:-1], np.full((9, 10), 92, np.uint8))
        np.testing.assert_array_equal(a, original)
        self.assertGreater(int(out[-1, 0]), 116)

    def test_monotonicity_fractional_limits_and_anchors(self):
        for gain in [0, .1, .5, 1, 2, 4]:
            data = {}
            _, info = histogram_weighted_mapping_native_u8(
                self.raw, 16383, gain_limit=gain, balanced_background=True, interval_data=data)
            self.assertTrue(info['hot_tail_active'])
            steps = np.diff(data['limited_lut_float'])
            self.assertGreaterEqual(float(steps.min()), -1e-8)
            if gain:
                self.assertLessEqual(float(steps.max()), gain + 1e-8)
            self.assertEqual(int(data['final_lut'][4500]), 92)
            self.assertLessEqual(int(data['final_lut'].max()), 255)
        result, _ = histogram_weighted_mapping_native_u8(np.empty((0, 0), np.uint16), 16383, balanced_background=True)
        self.assertEqual(result.size, 0)

    def test_background_survives_hot_majority_and_median_crossing(self):
        # Identical cool/hot distributions; only the relative image area changes.
        # Expected cool center is always4500, including hot-majority cases.
        background_means = []
        for fraction in [.01, .1, .4, .49, .5, .51, .6, .8, .9, .95, .99]:
            for gain in [0, .1, 2]:
                count = int(round(10000*fraction))
                raw = np.resize(np.arange(4490, 4511, dtype=np.uint16), 10000)
                raw[:count] = np.resize(np.arange(4780, 4821, dtype=np.uint16), count)
                raw = raw.reshape(100, 100)
                background = np.arange(10000).reshape(raw.shape) >= count
                data = {}
                out, info = histogram_weighted_mapping_native_u8(
                    raw, 16383, gain_limit=gain, balanced_background=True, interval_data=data)
                self.assertTrue(info['hot_tail_active'], fraction)
                self.assertIn(info['background_estimation'], ['low_group_gap', 'low_group_otsu'])
                self.assertLessEqual(abs(info['background_center_dn']-4500), 1)
                self.assertGreaterEqual(int(out[background].min()), 16)
                self.assertGreater(int(np.ptp(out[background])), 0)
                self.assertEqual(int(np.count_nonzero(out[background]==0)), 0)
                self.assertGreaterEqual(float(np.diff(data['limited_lut_float']).min()), -1e-8)
                if gain:
                    self.assertLessEqual(float(np.diff(data['limited_lut_float']).max()), gain+1e-8)
                if gain==2:
                    # Target deliberately dims by up to20 Gray as hot area grows;
                    # check that the group estimate adds no majority-driven jump.
                    background_means.append(float(out[background].mean())-info['background_target_gray'])
        self.assertLess(max(background_means)-min(background_means), 2)

    def test_unimodal_gradient_and_tiny_cold_outliers_do_not_select_false_group(self):
        for raw in [np.resize(np.arange(4000, 4301, dtype=np.uint16), (100, 100)),
                    np.resize(np.arange(4490, 4511, dtype=np.uint16), (100, 100))]:
            raw.flat[0] = 0  # One defective/cold pixel is below the0.3% minimum.
            out, info = histogram_weighted_mapping_native_u8(raw, 16383, balanced_background=True)
            self.assertEqual(info['background_estimation'], 'global_median_fallback')
            self.assertEqual(info['background_center_dn'], float(np.median(raw)))
            self.assertGreaterEqual(int(out.min()), 16)

    def test_otsu_finds_cool_group_without_empty_histogram_gap(self):
        raw = np.resize(np.arange(200, 241, dtype=np.uint8), 10000)
        raw[:2000] = np.resize(np.arange(90, 111, dtype=np.uint8), 2000)
        raw[2000:2089] = np.arange(111, 200, dtype=np.uint8)  # Fill the gap.
        raw = raw.reshape(100, 100)
        out, info = histogram_weighted_mapping_native_u8(raw, 255, gain_limit=2, balanced_background=True)
        self.assertEqual(info['background_estimation'], 'low_group_otsu')
        self.assertLessEqual(abs(info['background_center_dn']-100), 1)
        self.assertTrue(info['hot_tail_active'])
        self.assertGreater(int(np.ptp(out[raw<=110])), 0)
        self.assertGreaterEqual(int(out.min()), 16)

    def test_shadow_floor_preserves_tones_when_no_confident_group_exists(self):
        raw = np.resize(np.arange(4000, 4301, dtype=np.uint16), (100, 100))
        data = {}
        _, info = histogram_weighted_mapping_native_u8(raw, 16383, gain_limit=2,
            balanced_background=True, interval_data=data)
        self.assertEqual(info['balanced_profile'], 'balanced_background_v2')
        self.assertEqual(info['background_shadow_floor_gray'], 16)
        shadows = data['final_lut'][4000:4151]
        self.assertGreaterEqual(int(shadows.min()), 16)
        self.assertGreater(len(np.unique(shadows)), 30)
        self.assertGreaterEqual(float(np.diff(data['limited_lut_float']).min()), -1e-8)

    def test_shared_enhancement_uvc_and_full_image_grid_precedence(self):
        source = (self.raw - 4400).clip(0, 255).astype(np.uint8)
        params = {KEY: True, 'histogram_weighted_grid': 4, 'histogram_weighted_linear_blend': True}
        expected, _, info, _ = apply_tone_mapping(source, 'histogram_weighted', 255, params)
        self.assertEqual(info['grid'], 1)
        self.assertEqual(info['requested_grid'], 4)
        self.assertFalse(info['linear_blend_enabled'])
        direct, *_ = apply_tone_mapping(source, 'histogram_weighted', 255, {KEY: True})
        np.testing.assert_array_equal(expected, direct)
        stages = [AlgorithmStage('histogram_weighted', parameters=params)]
        actual, records = apply_algorithm_pipeline(source, stages)
        np.testing.assert_array_equal(actual, expected)
        payload = process_uvc_pipeline_frame(source, {'stages': stages, 'raw_max': 255, 'revision': 1})
        np.testing.assert_array_equal(payload['final_image'], expected)
        self.assertTrue(records[0]['parameters'][KEY])

    def test_gain_validation_and_automatic_clip(self):
        with self.assertRaises(ValueError):
            histogram_weighted_mapping_native_u8(self.raw, 16383, gain_limit=.15, balanced_background=True)
        for enabled in [False, True]:
            weighted_aci.configure_weighted_aci({'enabled': enabled})
            out, _, info, _ = apply_tone_mapping(self.raw, 'histogram_weighted', 16383, {KEY: True})
            self.assertEqual(out.shape, self.raw.shape)
            self.assertEqual('aci_ratio' in info['hot_mapping_info'], enabled)

    def test_csv_and_details_describe_actual_global_segmented_lut(self):
        params = {KEY: True, 'histogram_weighted_grid': 4}
        out, _, info, used = apply_tone_mapping(self.raw, 'histogram_weighted', 16383, params)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'intervals.csv'
            save_histogram_weighted_intervals(path, self.raw, 16383, used)
            with path.open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
            self.assertNotIn('tile_y', rows[0])
            self.assertEqual(rows[4500]['balanced_background_enabled'], 'True')
            self.assertEqual(rows[4500]['weighted_component_scope'], 'hot_tail_only')
            self.assertEqual(rows[4500]['balanced_profile'], 'balanced_background_v2')
            self.assertEqual(rows[4500]['background_shadow_floor_gray'], '16.0')
            lut = np.array([int(r['final_output_start']) for r in rows]+[int(rows[-1]['final_output_end'])])
            np.testing.assert_array_equal(out, lut[self.raw])
        html = weighted_mapping_details_html({'value_max': 16383}, info, used)
        self.assertIn('Balanced Background', html)
        self.assertIn('No DDE', html)
        self.assertIn('low_group_gap', html)
        self.assertEqual(info['gain_anchor_scope'], 'background_and_hot_knee')


class BalancedBackgroundUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_toggle_roundtrip_reset_preview_and_save(self):
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        old_aci = dict(weighted_aci.ACTIVE_WEIGHTED_ACI)
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            weighted_aci.configure_weighted_aci({'enabled': False})
            combo = window.raw_input_mapping_combo
            combo.setCurrentIndex(combo.findData('histogram_weighted'))
            toggle = window.tone_histogram_weighted_balanced_background
            self.assertFalse(toggle.isChecked())
            window.tone_histogram_weighted_grid.setValue(3)
            window.tone_histogram_weighted_linear_blend.setChecked(True)
            toggle.setChecked(True)
            for key in ['histogram_weighted_grid', 'histogram_weighted_linear_blend', 'histogram_weighted_linear_percent']:
                self.assertFalse(window.tone_mapping_parameter_rows[key].isEnabled())
            toggle.setChecked(False)
            self.assertEqual(window.tone_histogram_weighted_grid.value(), 3)
            self.assertTrue(window.tone_histogram_weighted_linear_blend.isChecked())
            toggle.setChecked(True)
            source = np.full((20, 80), 4500, np.uint16)
            source[-2:] = np.resize(np.arange(4600, 4800, dtype=np.uint16), (2, 80))
            source_info = dict(width=80, height=20, bit_depth=14, value_max=16383, value_name='RAW DN', source_type='raw')
            window.raw_algorithm_source = source
            window.raw_algorithm_info = source_info
            params = window.current_tone_mapping_parameters()
            with patch.object(window, 'make_output', side_effect=AssertionError('Preview wrote output')):
                preview, _, _ = window.prepare_raw_pipeline_input(source)
            with tempfile.TemporaryDirectory() as folder:
                destination = Path(folder)
                module = 'thermal_toolkit.features.image_algorithm.page.'
                with patch.object(window, 'load_analysis_source', return_value=(source, source_info)), patch.object(window, 'make_output', return_value=destination), patch(module+'save_histogram_excel'), patch(module+'save_quality_excel'):
                    window.run_raw_algorithm()
                saved = json.loads((destination/'pipeline.json').read_text(encoding='utf-8'))
                self.assertTrue(saved['tone_mapping']['parameters'][KEY])
                self.assertTrue(saved['tone_mapping']['calculated']['balanced_background_enabled'])
                np.testing.assert_array_equal(np.asarray(Image.open(destination/'tone_mapped_histogram_weighted.png')), preview)
            for editor in (window.raw_pipeline_editor, window.uvc_pipeline_editor):
                editor.set_stages([AlgorithmStage('histogram_weighted', parameters={KEY: True, 'histogram_weighted_grid': 3, 'histogram_weighted_linear_blend': True})])
                self.assertTrue(editor.stage_histogram_weighted_balanced_background.isChecked())
                self.assertFalse(editor.stage_histogram_weighted_grid.isEnabled())
                self.assertFalse(editor.stage_histogram_weighted_linear_percent.isEnabled())
                config = json.loads(json.dumps(editor.configuration()))
                editor.set_stages([AlgorithmStage('histogram_weighted', parameters=config[0]['parameters'])])
                self.assertTrue(editor.configuration()[0]['parameters'][KEY])
                editor.stage_histogram_weighted_balanced_background.setChecked(False)
                self.assertTrue(editor.stage_histogram_weighted_grid.isEnabled())
                self.assertEqual(editor.stage_histogram_weighted_grid.value(), 3)
                self.assertTrue(editor.stage_histogram_weighted_linear_blend.isChecked())
                editor.reset_selected_step()
                self.assertFalse(editor.stage_histogram_weighted_balanced_background.isChecked())
            window.reset_tone_mapping_parameters()
            self.assertFalse(toggle.isChecked())
        finally:
            window.close()
            self.app.processEvents()
            weighted_aci.configure_weighted_aci(old_aci)


if __name__ == '__main__':
    unittest.main()
