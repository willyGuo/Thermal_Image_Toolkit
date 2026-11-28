"""RAW right shift, preview/save parity and interval-report input coverage."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from thermal_toolkit.algorithms.raw_shift import raw_right_shift
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping


class RawShiftTests(unittest.TestCase):
    def test_shift_discards_low_bits_preserves_source_and_full_scale(self):
        source = np.array([[0, 1, 3, 4, 40003, 65535]], dtype=np.uint16)
        original = source.copy()
        result, maximum = raw_right_shift(source, 65535, 2)
        np.testing.assert_array_equal(result, [[0, 0, 0, 1, 10000, 16383]])
        np.testing.assert_array_equal(source, original)
        self.assertEqual(maximum, 65535)
        self.assertIs(raw_right_shift(source, 65535, 0)[0], source)
        with self.assertRaises(ValueError):
            raw_right_shift(source, 65535, 16)

    def test_gui_preview_save_and_reports_use_shifted_domain(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from PIL import Image
        app = QApplication.instance() or QApplication([])
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            source = np.tile(np.arange(40000, 40120, dtype=np.uint16), (20, 1))
            original = source.copy()
            info = dict(value_max=65535, bit_depth=16, value_name='RAW DN', source_type='raw', width=120, height=20)
            window.raw_algorithm_info = info
            window.raw_algorithm_source = source
            self.assertFalse(hasattr(window, 'raw_shift_enabled'))
            self.assertEqual(window.raw_shift_bits.value(), 0)
            self.assertEqual(window.raw_shift_bits.minimum(), 0)
            window.raw_input_mapping_combo.setCurrentIndex(window.raw_input_mapping_combo.findData('linear'))
            np.testing.assert_array_equal(window.raw_tone_mapping_input, source)
            self.assertFalse(window.raw_shift_details['enabled'])
            window.raw_shift_bits.setValue(2)
            self.assertTrue(window.raw_shift_bits.isEnabled())
            self.assertEqual(window.tone_white_dn.value(), 65535)
            expected, *_ = apply_tone_mapping(source >> 2, 'linear', 65535, window.current_tone_mapping_parameters())
            np.testing.assert_array_equal(window.raw_pipeline_input, expected)
            self.assertEqual(window.raw_tone_mapping_input_info['bit_depth'], 16)
            np.testing.assert_array_equal(window.raw_tone_mapping_input, source >> 2)
            self.assertEqual(int(expected[0, 0]), 10000 * 255 // 65535)
            window.tone_white_dn.setValue(100)
            window.reset_tone_mapping_parameters()
            self.assertEqual(window.tone_white_dn.value(), 65535)
            # Exercise both interval exporters, not just the pixel conversion.
            module = 'thermal_toolkit.features.image_algorithm.page.'
            for method, reporter in (('histogram_weighted', 'save_histogram_weighted_intervals'),
                                     ('weighted_plateau', 'save_weighted_plateau_intervals')):
                window.raw_input_mapping_combo.setCurrentIndex(window.raw_input_mapping_combo.findData(method))
                preview = window.raw_pipeline_final.copy()
                with tempfile.TemporaryDirectory() as folder:
                    destination = Path(folder)
                    with patch.object(window, 'load_analysis_source', return_value=(source, info)), patch.object(window, 'make_output', return_value=destination), patch(module + 'save_histogram_excel'), patch(module + 'save_quality_excel'), patch(module + reporter) as report:
                        window.run_raw_algorithm()
                    np.testing.assert_array_equal(report.call_args.args[1], source >> 2)
                    self.assertEqual(report.call_args.args[2], 65535)
                    manifest = json.loads((destination / 'pipeline.json').read_text(encoding='utf-8'))
                    self.assertEqual(manifest['source_info']['value_max'], 65535)
                    self.assertEqual(manifest['raw_shift']['bits'], 2)
                    self.assertEqual(manifest['tone_mapping']['input_max'], 65535)
                    self.assertEqual(manifest['raw_shift']['output_bit_depth'], 16)
                    self.assertEqual(manifest['raw_shift']['output_max'], 65535)
                    np.testing.assert_array_equal(np.asarray(Image.open(destination / 'final_pipeline.png')), preview)
            window.raw_shift_bits.setValue(4)
            self.assertEqual(window.tone_white_dn.maximum(), 65535)
            np.testing.assert_array_equal(window.raw_tone_mapping_input, source >> 4)
            window.raw_shift_bits.setValue(0)
            self.assertFalse(window.raw_shift_details['enabled'])
            self.assertEqual(window.raw_shift_details['bits'], 0)
            self.assertEqual(window.tone_white_dn.maximum(), 65535)
            np.testing.assert_array_equal(window.raw_tone_mapping_input, source)
            np.testing.assert_array_equal(source, original)
        finally:
            window.close()
            app.processEvents()


if __name__ == '__main__':
    unittest.main()
