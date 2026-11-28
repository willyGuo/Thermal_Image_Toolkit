"""Bright thresholds follow the histogram immediately before bright weighting."""

import unittest

import numpy as np

from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.histogram import (
    _histogram_percentile, histogram_weighted_mapping_native_u8,
)
from thermal_toolkit.algorithms.weighted_grid import histogram_weighted_grid_u8


class WeightedBrightThresholdTests(unittest.TestCase):
    def setUp(self):
        self.previous = dict(weighted_aci.ACTIVE_WEIGHTED_ACI)
        weighted_aci.configure_weighted_aci({'enabled': False})
        self.source = np.repeat([100, 102, 104], [100, 5, 1]).reshape(2, 53)

    def tearDown(self):
        weighted_aci.configure_weighted_aci(self.previous)

    def test_clip_and_redistribution_recompute_threshold_and_weights(self):
        self.assertEqual(float(np.percentile(self.source, 70)), 100)
        for redistribute, threshold, weights in (
            (False, 102, [4, 4, 8, 2]),
            (True, 103.4, [4, 4, 4, 8]),
        ):
            with self.subTest(redistribute=redistribute):
                data = {}
                _, info = histogram_weighted_mapping_native_u8(
                    self.source, 255, clip_limit=.1, redistribute=redistribute,
                    bright_weight=2, bright_percentile=70, interval_data=data)
                self.assertEqual(info['clip_count_per_bin'], 4)
                self.assertAlmostEqual(info['bright_threshold_dn'], threshold)
                self.assertAlmostEqual(data['bright_threshold_dn'], threshold)
                np.testing.assert_array_equal(data['adjusted_weights'][100:104], weights)

    def test_histogram_percentile_matches_linear_sample_percentile(self):
        for counts in ([0, 4, 0, 4, 1, 0], [1], [0, 1, 0, 1, 0], [100, 5, 1]):
            samples = np.repeat(np.arange(len(counts)), counts)
            for percentile in (0, 1, 50, 70, 99, 100):
                self.assertAlmostEqual(_histogram_percentile(counts, percentile),
                                       float(np.percentile(samples, percentile)))
        self.assertEqual(_histogram_percentile([0, 0], 70), 0)

    def test_no_clip_preserves_original_percentile(self):
        for percentile in (0, 50, 70, 99, 100):
            _, info = histogram_weighted_mapping_native_u8(
                self.source, 255, clip_limit=0, bright_weight=2,
                bright_percentile=percentile)
            self.assertAlmostEqual(info['bright_threshold_dn'],
                                   float(np.percentile(self.source, percentile)))

    def test_grid_recalculates_each_tiles_threshold(self):
        image = np.block([[self.source, self.source + 10],
                          [self.source + 20, self.source + 30]])
        _, info = histogram_weighted_grid_u8(
            image, 255, clip_limit=.1, redistribute=True,
            bright_weight=2, bright_percentile=70, grid=2)
        np.testing.assert_allclose([tile['bright_threshold_dn'] for tile in info['tiles']],
                                   [103.4, 113.4, 123.4, 133.4])

    def test_unrestricted_finite_weights_and_overflow_protection(self):
        for weight in (2.5, 12.3456, 1000, np.finfo(float).max):
            with self.subTest(weight=weight), np.errstate(over='raise', invalid='raise'):
                data = {}
                output, info = histogram_weighted_mapping_native_u8(
                    self.source, 255, clip_limit=.1, bright_weight=weight,
                    bright_percentile=70, interval_data=data)
                self.assertEqual(info['bright_weight'], weight)
                self.assertTrue(np.isfinite(data['adjusted_weights']).all())
                self.assertEqual((int(output.min()), int(output.max())), (0, 255))
        for weight in (0, .9, -1, float('nan'), float('inf')):
            with self.subTest(invalid=weight), self.assertRaises(ValueError):
                histogram_weighted_mapping_native_u8(self.source, 255, bright_weight=weight)

    def test_numeric_input_and_editor_parameter_roundtrip(self):
        import json
        import os
        from unittest.mock import patch
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from thermal_toolkit.algorithms.parameters import AlgorithmStage
        app = QApplication.instance() or QApplication([])
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            control = window.tone_histogram_weighted_bright_weight
            control.lineEdit().setText('12.3456')
            control.interpretText()
            self.assertAlmostEqual(control.value(), 12.3456)
            params = window.current_tone_mapping_parameters()
            self.assertAlmostEqual(params['histogram_weighted_bright_weight'], 12.3456)
            for editor in (window.raw_pipeline_editor, window.uvc_pipeline_editor):
                editor.set_stages([AlgorithmStage('histogram_weighted', parameters=params)])
                spin = editor.stage_histogram_weighted_bright_weight
                self.assertAlmostEqual(spin.value(), 12.3456)
                spin.setValue(1000)
                saved = json.loads(json.dumps(editor.configuration()))
                self.assertEqual(saved[0]['parameters']['histogram_weighted_bright_weight'], 1000)
                editor.set_stages([AlgorithmStage('histogram_weighted', parameters=saved[0]['parameters'])])
                self.assertEqual(spin.value(), 1000)
                editor.reset_selected_step()
                self.assertEqual(spin.value(), 1)
            window.reset_tone_mapping_parameters()
            self.assertEqual(control.value(), 1)
        finally:
            window.close()
            app.processEvents()


if __name__ == '__main__':
    unittest.main()
