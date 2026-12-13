"""Check 8-bit Weighted Mapping stage integration and parameter propagation."""

import json
import os
import unittest
from unittest.mock import patch
import numpy as np

from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.enhancement import apply_image_algorithm
from thermal_toolkit.algorithms.parameters import (
    AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS, default_algorithm_parameters,
)
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline, pipeline_execution_json
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.algorithms.mapping import raw_to_display_u8
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame


class WeightedEnhancementTests(unittest.TestCase):
    def setUp(self):
        self.previous_aci = dict(weighted_aci.ACTIVE_WEIGHTED_ACI)
        weighted_aci.configure_weighted_aci({'enabled': False})

    def tearDown(self):
        weighted_aci.configure_weighted_aci(self.previous_aci)

    def test_mapping_consumes_preceding_step_and_passes_all_parameters(self):
        raw = np.random.default_rng(42).integers(3000, 13000, (31, 43), dtype=np.uint16)
        tone, *_ = apply_tone_mapping(raw, "linear", 16383)
        gamma = AlgorithmStage("gamma", parameters={"gamma": 1.2})
        previous, _ = apply_algorithm_pipeline(tone, [gamma])
        for grid in (1, 3):
            for gain in (0, 0.1, 0.5, 1, 1.5, 2, 4):
                params = {
                    "histogram_weighted_simple_mode": "off",
                    "histogram_weighted_balanced_background": False,
                    "histogram_weighted_grid": grid,
                    "histogram_weighted_clip": 0.7,
                    "histogram_weighted_redistribute": False,
                    "histogram_weighted_bright_percentile": 60.0,
                    "histogram_weighted_bright_weight": 1.7,
                    "histogram_weighted_gain_limit": gain,
                    "histogram_weighted_linear_blend": False,
                    "histogram_weighted_linear_percent": 30.0,
                }
                with self.subTest(grid=grid, gain=gain):
                    stage = AlgorithmStage("histogram_weighted", parameters=params)
                    expected, *_ = apply_tone_mapping(previous, "histogram_weighted", 255, params)
                    result, records = apply_algorithm_pipeline(tone, [gamma, stage])
                    np.testing.assert_array_equal(result, expected)
                    np.testing.assert_array_equal(records[0]["image"], previous)
                    self.assertEqual(result.dtype, np.uint8)
                    record = json.loads(json.dumps(pipeline_execution_json(records)))[1]
                    self.assertEqual(record["parameters"], params)
                    self.assertIn("8-bit", record["details"][0])

    def test_defaults_and_roundtrip_do_not_share_parameters(self):
        first, second = AlgorithmStage("histogram_weighted"), AlgorithmStage("histogram_weighted")
        first.parameters["histogram_weighted_gain_limit"] = 2
        self.assertEqual(second.parameters, default_algorithm_parameters("histogram_weighted"))
        tone_defaults = dict(DEFAULT_TONE_MAPPING_PARAMETERS["histogram_weighted"])
        self.assertEqual(tone_defaults.pop("histogram_weighted_bins"), 0)
        self.assertEqual(second.parameters, tone_defaults)
        saved = json.loads(json.dumps(first.to_dict()))
        restored = AlgorithmStage(saved["algorithm"], saved["enabled"], saved["parameters"])
        self.assertEqual(restored.parameters, first.parameters)

    def test_direct_and_pipeline_defaults_match_tone_in_manual_and_automatic_modes(self):
        source = np.random.default_rng(7).integers(70, 130, (24, 32), dtype=np.uint8)
        for automatic in (False, True):
            weighted_aci.configure_weighted_aci({'enabled': automatic})
            with self.subTest(automatic=automatic):
                expected, *_ = apply_tone_mapping(source, 'histogram_weighted', 255)
                direct, _ = apply_image_algorithm(source, 'histogram_weighted')
                result, _ = apply_algorithm_pipeline(source, [AlgorithmStage('histogram_weighted')])
                np.testing.assert_array_equal(direct, expected)
                np.testing.assert_array_equal(result, expected)

    def test_saved_off_parameters_remain_off(self):
        saved = {'histogram_weighted_gain_limit': 0, 'histogram_weighted_bright_weight': 1.0}
        stage = AlgorithmStage('histogram_weighted', parameters=saved)
        for key, value in saved.items():
            self.assertEqual(stage.parameters[key], value)
        source = np.tile(np.arange(100, 121, dtype=np.uint8), (10, 1))
        expected, *_ = apply_tone_mapping(source, 'histogram_weighted', 255, saved)
        result, _ = apply_image_algorithm(source, 'histogram_weighted', **saved)
        np.testing.assert_array_equal(result, expected)

    def test_image_and_uvc_controls_and_resets_match_tone(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication, QCheckBox, QComboBox
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        app = QApplication.instance() or QApplication([])
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            combo = window.raw_input_mapping_combo
            combo.setCurrentIndex(combo.findData('histogram_weighted'))
            window.reset_tone_mapping_parameters()
            expected = window.current_tone_mapping_parameters()
            self.assertEqual(expected.pop('histogram_weighted_bins'), 0)
            for editor in (window.raw_pipeline_editor, window.uvc_pipeline_editor):
                editor.set_stages([AlgorithmStage('histogram_weighted')])
                self.assertEqual(set(editor.histogram_weighted_widgets), set(expected))
                for key, widget in editor.histogram_weighted_widgets.items():
                    tone_widget = getattr(window, f'tone_{key}')
                    if isinstance(widget, QCheckBox):
                        self.assertEqual(widget.isChecked(), tone_widget.isChecked())
                    elif isinstance(widget, QComboBox):
                        self.assertEqual(widget.currentData(), tone_widget.currentData())
                        self.assertEqual([widget.itemData(i) for i in range(widget.count())],
                                         [tone_widget.itemData(i) for i in range(tone_widget.count())])
                    else:
                        self.assertEqual(widget.value(), tone_widget.value())
                        if key != 'histogram_weighted_clip':
                            self.assertEqual(widget.maximum(), tone_widget.maximum())
                        self.assertEqual(widget.minimum(), tone_widget.minimum())
                        self.assertEqual(widget.singleStep(), tone_widget.singleStep())
                editor.stage_histogram_weighted_gain_limit.setValue(8.5)
                self.assertEqual(editor.configuration()[0]['parameters']['histogram_weighted_gain_limit'], 8.5)
                editor.stage_histogram_weighted_bright_weight.setValue(1)
                editor.reset_selected_step()
                self.assertEqual(editor.configuration()[0]['parameters'], expected)
                editor.stage_histogram_weighted_grid.setValue(3)
                editor.reset_all_parameters()
                self.assertEqual(editor.configuration()[0]['parameters'], expected)
                editor.stage_histogram_weighted_clip.setValue(0)
                self.assertFalse(editor.stage_histogram_weighted_redistribute.isEnabled())
                weighted_aci.configure_weighted_aci({'enabled': True})
                editor.load_selected_step(0)
                self.assertFalse(editor.stage_histogram_weighted_clip.isEnabled())
                self.assertTrue(editor.stage_histogram_weighted_redistribute.isEnabled())
                weighted_aci.configure_weighted_aci({'enabled': False})
            window.tone_histogram_weighted_gain_limit.setValue(8.5)
            self.assertEqual(window.current_tone_mapping_parameters()['histogram_weighted_gain_limit'], 8.5)
        finally:
            window.close()
            app.processEvents()

    def test_uvc_uses_same_eight_bit_mapping(self):
        raw = np.random.default_rng(2).integers(2000, 12000, (32, 48), dtype=np.uint16)
        stage = AlgorithmStage("histogram_weighted", parameters={"histogram_weighted_gain_limit": 2})
        for frame in (raw, raw_to_display_u8(raw, 16383)):
            with self.subTest(dtype=frame.dtype):
                payload = process_uvc_pipeline_frame(frame, {"stages": [stage], "raw_max": 16383, "revision": 1})
                expected_input = raw_to_display_u8(raw, 16383)
                np.testing.assert_array_equal(payload["pipeline_input"], expected_input)
                expected, _ = apply_algorithm_pipeline(expected_input, [stage])
                np.testing.assert_array_equal(payload["final_image"], expected)


if __name__ == "__main__":
    unittest.main()
