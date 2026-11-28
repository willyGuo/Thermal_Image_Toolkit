"""Verify redistribution eligibility, shared controls, and saved output."""

import csv
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.histogram import (
    _redistribute_histogram_with_cap, histogram_weighted_mapping_native_u8,
)
from thermal_toolkit.algorithms.parameters import AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.reports.histogram_weighted import save_histogram_weighted_intervals
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame


class WeightedRedistributionTests(unittest.TestCase):
    def setUp(self):
        self.previous = dict(weighted_aci.ACTIVE_WEIGHTED_ACI)
        weighted_aci.configure_weighted_aci({'enabled': False})
        self.source = np.repeat([100, 102, 104], [100, 5, 1]).reshape(2, 53).astype(np.uint8)

    def tearDown(self):
        weighted_aci.configure_weighted_aci(self.previous)

    def test_eligibility_cap_and_unallocated_excess(self):
        histogram = np.array([100, 0, 5, 0, 1])
        populated = _redistribute_histogram_with_cap(histogram, 35)
        np.testing.assert_array_equal(populated, [35, 0, 35, 0, 35])
        self.assertEqual(histogram.sum() - populated.sum(), 1)
    def test_mapping_range_off_switch_and_automatic_clip(self):
        for automatic in (False, True):
            weighted_aci.configure_weighted_aci({'enabled': automatic})
            data = {}
            result, info = histogram_weighted_mapping_native_u8(
                self.source, 255, clip_limit=1, interval_data=data)
            self.assertEqual(info['redistribution_scope'], 'populated_bins')
            self.assertEqual((info['mapping_first_dn'], info['mapping_last_dn']), (100, 104))
            self.assertFalse(np.any(data['before_bright_weights'][:100]))
            self.assertFalse(np.any(data['before_bright_weights'][104:]))
            self.assertEqual((int(result.min()), int(result.max())), (100, 104) if automatic else (0, 255))
            first, _ = histogram_weighted_mapping_native_u8(self.source, 255, redistribute=False)
            second, _ = histogram_weighted_mapping_native_u8(
                self.source, 255, redistribute=False)
            np.testing.assert_array_equal(first, second)
            constant, _ = histogram_weighted_mapping_native_u8(
                np.full((3, 4), 100), 255)
            self.assertTrue(np.all(constant == (100 if automatic else 0)))

    def test_old_empty_bin_setting_is_ignored(self):
        expected, _, _, defaults = apply_tone_mapping(self.source, 'histogram_weighted', 255)
        for value in (True, False):
            result, _, _, used = apply_tone_mapping(self.source, 'histogram_weighted', 255,
                {'histogram_weighted_redistribute_empty': value})
            np.testing.assert_array_equal(result, expected)
            self.assertEqual(used, defaults)

    def test_pipeline_uvc_and_csv_use_selected_scope(self):
        for grid in (1, 2):
            params = dict(DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'],
                          histogram_weighted_grid=grid, histogram_weighted_clip=1,
                          histogram_weighted_gain_limit=0)
            expected, _, _, used = apply_tone_mapping(self.source, 'histogram_weighted', 255, params)
            self.assertEqual(used, params)
            stage = AlgorithmStage('histogram_weighted', parameters=params)
            saved = json.loads(json.dumps(stage.to_dict()))
            restored = AlgorithmStage(saved['algorithm'], saved['enabled'], saved['parameters'])
            result, _ = apply_algorithm_pipeline(self.source, [restored])
            np.testing.assert_array_equal(result, expected)
            payload = process_uvc_pipeline_frame(self.source, {'stages': [restored], 'revision': 1})
            np.testing.assert_array_equal(payload['final_image'], expected)
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'intervals.csv'
                save_histogram_weighted_intervals(path, self.source, 255, params)
                with path.open(encoding='utf-8-sig', newline='') as stream:
                    rows = list(csv.DictReader(stream))
            for row in rows:
                if int(row['dn_start']) < 100 or int(row['dn_start']) >= 104:
                    self.assertEqual(float(row['before_bright_weight']), 0)

    def test_tone_and_both_editors_load_toggle_and_reset(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        app = QApplication.instance() or QApplication([])
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            combo = window.raw_input_mapping_combo
            combo.setCurrentIndex(combo.findData('histogram_weighted'))
            window.sync_image_input_mapping()
            self.assertFalse(hasattr(window, 'tone_histogram_weighted_redistribute_empty'))
            control = window.tone_histogram_weighted_redistribute
            self.assertTrue(control.isChecked())
            control.setChecked(False)
            self.assertFalse(window.current_tone_mapping_parameters()['histogram_weighted_redistribute'])
            window.reset_tone_mapping_parameters()
            self.assertTrue(control.isChecked())
            self.assertEqual(window.current_tone_mapping_parameters(),
                             DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'])
            for editor in (window.raw_pipeline_editor, window.uvc_pipeline_editor):
                editor.set_stages([AlgorithmStage('histogram_weighted', parameters={
                    'histogram_weighted_redistribute_empty': True})])
                self.assertFalse(hasattr(editor, 'stage_histogram_weighted_redistribute_empty'))
                self.assertNotIn('histogram_weighted_redistribute_empty',
                                 editor.configuration()[0]['parameters'])
                control = editor.stage_histogram_weighted_redistribute
                control.setChecked(False)
                self.assertFalse(editor.configuration()[0]['parameters']['histogram_weighted_redistribute'])
                saved = json.loads(json.dumps(editor.configuration()))
                editor.set_stages(saved)
                self.assertFalse(control.isChecked())
                editor.set_stages([AlgorithmStage('histogram_weighted')])
                self.assertTrue(control.isChecked())
        finally:
            window.close()
