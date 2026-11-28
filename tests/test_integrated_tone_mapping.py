"""Weighted tone mapping followed by background-only enhancement."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from thermal_toolkit.algorithms.parameters import AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS, TONE_MAPPING_OPTIONS
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline
from thermal_toolkit.algorithms.soc_large_scale import background_soc_u8
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.algorithms.enhancement import apply_image_algorithm
from thermal_toolkit.algorithms.mapping import raw_to_display_u8
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame


class SeparateBackgroundTests(unittest.TestCase):
    def test_background_matches_direct_reference_without_weighted_mapping(self):
        rng = np.random.default_rng(20261105)
        for gain in (0, 2, 8):
            source = rng.integers(70, 160, (31, 43), dtype=np.uint8)
            params = dict(DEFAULT_TONE_MAPPING_PARAMETERS['background_soc'], large_scale_gain=gain)
            expected, _ = background_soc_u8(source, 255, **params)
            with patch('thermal_toolkit.algorithms.enhancement.apply_tone_mapping', side_effect=AssertionError('Repeated tone mapping')):
                actual, _ = apply_image_algorithm(source, 'background_soc', **params)
            np.testing.assert_array_equal(actual, expected)

    def test_separate_weighted_background_and_gamma_order_on_uvc(self):
        source = np.random.default_rng(9).integers(2200, 2500, (31, 43), dtype=np.uint16)
        uvc_input = raw_to_display_u8(source, 16383)
        weighted, _ = apply_image_algorithm(uvc_input, 'histogram_weighted')
        background, _ = background_soc_u8(weighted, 255, large_scale_gain=2)
        expected, _ = apply_image_algorithm(background, 'gamma', gamma=1.2)
        stages = [AlgorithmStage('histogram_weighted'), AlgorithmStage('background_soc', parameters={'large_scale_gain': 2}), AlgorithmStage('gamma', parameters={'gamma': 1.2})]
        result = process_uvc_pipeline_frame(source, {'stages': stages, 'raw_max': 16383, 'revision': 1})
        self.assertEqual(result['pipeline_input_max'], 255)
        np.testing.assert_array_equal(result['pipeline_input'], uvc_input)
        np.testing.assert_array_equal(result['final_image'], expected)

    def test_legacy_combined_stage_loads_as_background_only(self):
        stage = AlgorithmStage('weighted_background', parameters={'histogram_weighted_gain_limit': 3, 'tone_gamma': 2, 'large_scale_gain': 2})
        self.assertEqual(stage.algorithm_key, 'background_soc')
        self.assertEqual(set(stage.parameters), set(DEFAULT_TONE_MAPPING_PARAMETERS['background_soc']))
        self.assertEqual(stage.parameters['large_scale_gain'], 2)
        self.assertNotIn('weighted_background', [key for _, key in TONE_MAPPING_OPTIONS])

    def test_image_preview_controls_save_and_reset(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from PIL import Image
        app = QApplication.instance() or QApplication([])
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            self.assertEqual(window.raw_input_mapping_combo.currentData(), 'histogram_weighted')
            source = np.tile(np.arange(2260, 2290, dtype=np.uint16), (40, 1))
            info = dict(value_max=16383, bit_depth=14, value_name='RAW DN', source_type='raw', width=30, height=40)
            window.raw_algorithm_info = info
            window.raw_algorithm_source = source
            editor = window.raw_pipeline_editor
            editor.set_stages([AlgorithmStage('background_soc', parameters={'large_scale_gain': 2})])
            self.assertTrue(editor.parameter_rows[editor.stage_histogram_weighted_gain_limit].isHidden())
            self.assertFalse(editor.parameter_rows[editor.stage_large_scale_gain].isHidden())
            self.assertEqual(window.raw_input_mapping_combo.findData('background_soc'), -1)
            self.assertTrue(window.refresh_raw_pipeline_preview())
            weighted, *_ = apply_tone_mapping(source, 'histogram_weighted', 16383)
            expected, _ = background_soc_u8(weighted, 255, large_scale_gain=2)
            np.testing.assert_array_equal(window.raw_pipeline_final, expected)
            bins = window.tone_histogram_weighted_bins
            self.assertEqual(bins.currentData(), 0)
            bins.setCurrentIndex(bins.findData(1024))
            self.assertTrue(window.refresh_raw_pipeline_preview())
            weighted, *_ = apply_tone_mapping(
                source, 'histogram_weighted', 16383, window.current_tone_mapping_parameters())
            expected, _ = background_soc_u8(weighted, 255, large_scale_gain=2)
            np.testing.assert_array_equal(window.raw_pipeline_final, expected)
            module = 'thermal_toolkit.features.image_algorithm.page.'
            with tempfile.TemporaryDirectory() as folder:
                destination = Path(folder)
                with patch.object(window, 'load_analysis_source', return_value=(source, info)), patch.object(window, 'make_output', return_value=destination), patch(module + 'save_histogram_excel'), patch(module + 'save_quality_excel'):
                    window.run_raw_algorithm()
                manifest = json.loads((destination / 'pipeline.json').read_text(encoding='utf-8'))
                self.assertEqual(manifest['tone_mapping']['method'], 'histogram_weighted')
                self.assertEqual(manifest['tone_mapping']['parameters']['histogram_weighted_bins'], 1024)
                self.assertEqual(manifest['pipeline'][0]['algorithm'], 'background_soc')
                self.assertFalse(any(key.startswith('histogram_weighted') for key in manifest['pipeline'][0]['parameters']))
                np.testing.assert_array_equal(np.asarray(Image.open(destination / 'final_pipeline.png')), expected)
                np.testing.assert_array_equal(np.asarray(Image.open(destination / 'tone_mapped_histogram_weighted.png')), weighted)
            window.reset_tone_mapping_parameters()
            self.assertEqual(bins.currentData(), 0)
            editor.reset_selected_step()
            self.assertEqual(editor.configuration()[0]['parameters'], DEFAULT_TONE_MAPPING_PARAMETERS['background_soc'])
        finally:
            window.close()
            app.processEvents()
