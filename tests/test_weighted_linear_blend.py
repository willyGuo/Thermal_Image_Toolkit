"""Automatic mapping endpoints, interpolation, exports and shared pipelines."""
import csv
import tempfile
import unittest
from pathlib import Path

import numpy as np

from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8
from thermal_toolkit.algorithms.weighted_grid import histogram_weighted_grid_u8
from thermal_toolkit.algorithms.parameters import AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.reports.histogram_weighted import save_histogram_weighted_intervals
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame


class WeightedLinearBlendTests(unittest.TestCase):
    def setUp(self):
        self.previous = dict(weighted_aci.ACTIVE_WEIGHTED_ACI)

    def tearDown(self):
        weighted_aci.configure_weighted_aci(self.previous)

    def test_low_raw14_is_linear_regardless_of_bright_weight_or_redistribution(self):
        source = np.resize(np.arange(10061, 10104, dtype=np.uint16), (48, 64))
        weighted_aci.configure_weighted_aci(dict(parameter_mode='single',
            relative_range_thl=.0157, relative_range_thh=.0201))
        expected = np.rint(source * (255.0 / 16383)).astype(np.uint8)
        for grid in (1, 2):
            for redistribute in (False, True):
                for bright in (1.0, 1.5, 2.0):
                    actual, _ = histogram_weighted_grid_u8(source, 16383,
                        redistribute=redistribute, bright_weight=bright, grid=grid)
                    np.testing.assert_array_equal(actual, expected)

    def test_middle_blends_same_clipped_weighted_lut_and_high_is_unchanged(self):
        source = np.tile([100, 300], (20, 20))
        for high, ratio in ((2, .5), (1, 1)):
            weighted_aci.configure_weighted_aci(dict(parameter_mode='single', relative_range_thh=high))
            actual_data = {}
            _, info = histogram_weighted_mapping_native_u8(source, 16383, lut_data=actual_data)
            self.assertEqual(info['aci_ratio'], ratio)
            weighted_aci.configure_weighted_aci(dict(enabled=False))
            manual_data = {}
            # Match the automatic cap exactly to isolate the mapping blend.
            clip = info['clip_count_per_bin'] * 2 / source.size
            histogram_weighted_mapping_native_u8(source, 16383, clip_limit=clip, lut_data=manual_data)
            linear = np.arange(16384) * (255.0 / 16383)
            expected = np.rint((1-ratio) * linear + ratio * manual_data['lut']).astype(np.uint8)
            np.testing.assert_array_equal(actual_data['lut'], expected)

    def test_constant_tiles_are_linear_and_empty_input_stays_empty(self):
        weighted_aci.configure_weighted_aci({})
        source = np.block([[np.full((8, 8), 10000), np.full((8, 8), 10001)],
                           [np.full((8, 8), 10002), np.full((8, 8), 10003)]])
        result, _ = histogram_weighted_grid_u8(source, 16383, grid=2)
        np.testing.assert_array_equal(result, np.rint(source * (255.0 / 16383)).astype(np.uint8))
        empty, _ = histogram_weighted_mapping_native_u8(np.empty((0, 0)), 16383)
        self.assertEqual(empty.size, 0)

    def test_gain_limit_caps_blended_lut_before_rounding(self):
        weighted_aci.configure_weighted_aci(dict(parameter_mode='single', relative_range_thh=2))
        source = np.tile([100, 300], (20, 20))
        data = {}
        histogram_weighted_mapping_native_u8(source, 16383, gain_limit=.1, interval_data=data)
        self.assertLessEqual(float(np.diff(data['limited_lut_float']).max()), .10000001)
        self.assertTrue(np.all(np.diff(data['final_lut'].astype(int)) >= 0))

    def test_enhancement_identity_and_uvc_parity(self):
        weighted_aci.configure_weighted_aci(dict(parameter_mode='single',
            relative_range_thl=1, relative_range_thh=2))
        source = np.tile(np.arange(100, 110, dtype=np.uint8), (10, 1))
        for grid in (1, 2):
            params = dict(DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'],
                histogram_weighted_grid=grid, histogram_weighted_gain_limit=0)
            stage = AlgorithmStage('histogram_weighted', parameters=params)
            result, _ = apply_algorithm_pipeline(source, [stage])
            np.testing.assert_array_equal(result, source)
            payload = process_uvc_pipeline_frame(source, {'stages': [stage], 'revision': 1})
            np.testing.assert_array_equal(payload['final_image'], source)

    def test_saved_csv_lut_matches_preview(self):
        weighted_aci.configure_weighted_aci(dict(parameter_mode='single',
            relative_range_thl=.0157, relative_range_thh=.0201))
        source = np.resize(np.arange(10061, 10104), (20, 43))
        params = dict(DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'], histogram_weighted_gain_limit=0)
        result, _, calculated, _ = apply_tone_mapping(source, 'histogram_weighted', 16383, params)
        self.assertEqual(calculated['aci_mapping_blend'], 0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'intervals.csv'
            save_histogram_weighted_intervals(path, source, 16383, params)
            with path.open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
        for value in np.unique(source):
            self.assertEqual(int(rows[value]['final_output_start']), int(result[source == value][0]))


if __name__ == '__main__':
    unittest.main()
