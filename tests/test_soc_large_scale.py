"""Scalar parity and integration for the portable low-resolution reference."""

from fractions import Fraction
import json
import os
import unittest
from unittest.mock import patch

import numpy as np

from thermal_toolkit.algorithms.soc_large_scale import background_soc_u8
from thermal_toolkit.algorithms.parameters import AlgorithmStage, DEFAULT_TONE_MAPPING_PARAMETERS
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.algorithms.pipeline import apply_algorithm_pipeline, pipeline_execution_json
from thermal_toolkit.uvc.processing import process_uvc_pipeline_frame


def scalar_reference(raw, maximum=16383, extra=2):
    """Slow scalar/rational reference, independent of NumPy convolution/resizing."""
    def rounded(value):
        f = Fraction(value)
        sign = -1 if f < 0 else 1
        f = abs(f)
        return sign * ((2 * f.numerator + f.denominator) // (2 * f.denominator))

    pixels = [[min(maximum, max(0, int(v))) for v in row] for row in raw]
    height, width = raw.shape
    ordered = sorted(v for row in pixels for v in row)

    def percentile(p):
        rank = (len(ordered) - 1) * Fraction(p, 100)
        a = rank.numerator // rank.denominator
        b = min(a + 1, len(ordered) - 1)
        return rounded((ordered[a] + (ordered[b] - ordered[a]) * (rank - a)) * 256)

    low, median, high = (percentile(p) for p in (2, 50, 95))
    gain = min(4 * 256, rounded(Fraction(120 * 256 * 256, max(high - low, 256))))
    sh, sw = (height + 7) // 8, (width + 7) // 8
    small = []
    for y in range(sh):
        row = []
        for x in range(sw):
            total = sum(min(high, max(low, pixels[min(y * 8 + dy, height - 1)][min(x * 8 + dx, width - 1)] * 256))
                        for dy in range(8) for dx in range(8))
            row.append(rounded(Fraction(total, 64)))
        small.append(row)
    kernel = [9, 36, 111, 266, 496, 722, 816, 722, 496, 266, 111, 36, 9]
    horizontal = [[rounded(Fraction(sum(k * small[y][min(sw - 1, max(0, x + i - 6))]
                                       for i, k in enumerate(kernel)), 4096))
                   for x in range(sw)] for y in range(sh)]
    blur = [[rounded(Fraction(sum(k * horizontal[min(sh - 1, max(0, y + i - 6))][x]
                                 for i, k in enumerate(kernel)), 4096))
             for x in range(sw)] for y in range(sh)]
    sorted_guide = sorted(v for row in blur for v in row)
    guide_median = rounded(Fraction(sorted_guide[(len(sorted_guide) - 1) // 2] + sorted_guide[len(sorted_guide) // 2], 2))
    output = np.zeros(raw.shape, dtype=np.uint8)
    for y in range(height):
        py = (2 * y + 1) * 16 - 128
        y0, fy = divmod(py, 256)
        for x in range(width):
            px = (2 * x + 1) * 16 - 128
            x0, fx = divmod(px, 256)
            def row_value(yy):
                row = blur[min(sh - 1, max(0, yy))]
                return rounded(Fraction(row[min(sw - 1, max(0, x0))] * (256 - fx)
                                        + row[min(sw - 1, max(0, x0 + 1))] * fx, 256))
            large = rounded(Fraction(row_value(y0) * (256 - fy) + row_value(y0 + 1) * fy, 256))
            base = 128 * 256 + rounded(Fraction((pixels[y][x] * 256 - median) * gain, 256))
            correction = rounded(Fraction((large - guide_median) * extra * 256, 256))
            output[y, x] = min(255, max(0, rounded(Fraction(base + correction, 256))))
    return output


class SocLargeScaleTests(unittest.TestCase):
    def test_scalar_reference_parity_padding_borders_and_high_dn(self):
        rng = np.random.default_rng(847)
        for shape, maximum in (((17, 25), 16383), ((1, 19), 255), ((11, 1), 65535), ((1, 1), 65535)):
            source = rng.integers(0, maximum + 1, shape, dtype=np.uint16)
            for extra in (0, 2, 4):
                with self.subTest(shape=shape, maximum=maximum, extra=extra):
                    actual, info = background_soc_u8(source, maximum, large_scale_gain=extra,
                                                       background_low_percentile=2,
                                                       background_high_percentile=95,
                                                       background_max_gain=4)
                    np.testing.assert_array_equal(actual, scalar_reference(source, maximum, extra))
                    self.assertEqual(info['guide_width'], (shape[1] + 7) // 8)
                    self.assertEqual(info['guide_height'], (shape[0] + 7) // 8)

    def test_flat_frame_shift_invariance_and_input_preservation(self):
        flat, _ = background_soc_u8(np.full((17, 25), 3000), 16383, large_scale_gain=2)
        self.assertTrue(np.all(flat == 128))
        source = np.tile(np.arange(2200, 2251), (33, 1))
        original = source.copy()
        first, info = background_soc_u8(source, 16383, large_scale_gain=2)
        second, _ = background_soc_u8(source + 8000, 16383, large_scale_gain=2)
        np.testing.assert_array_equal(first, second)
        np.testing.assert_array_equal(source, original)
        self.assertEqual(sum(info['gaussian_kernel_q12']), 4096)
        self.assertEqual(info['reference_version'], 'background_soc_q8_v1')

    def test_invalid_parameters(self):
        source = np.ones((9, 11))
        for params in ({'large_scale_gain': -1}, {'large_scale_gain': 9},
                       {'large_scale_gain': float('nan')}, {'background_low_percentile': 2.01}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                background_soc_u8(source, 16383, **params)

    def test_fractional_percentiles_and_noninteger_parameters_are_quantized(self):
        _, info = background_soc_u8(np.array([[0, 100]], dtype=np.uint16), 255,
                                    background_low_percentile=2.3,
                                    background_high_percentile=95.1, large_scale_gain=2.1)
        self.assertEqual(info['background_low_dn'], 589 / 256)
        self.assertEqual(info['background_high_dn'], 24346 / 256)
        self.assertEqual(info['background_median_dn'], 50)
        self.assertEqual(info['large_scale_gain_q8'], 538)

    def test_internal_background_component_custom_brightness(self):
        source = np.random.default_rng(81).integers(2250, 2290, (37, 51), dtype=np.uint16)
        params = dict(DEFAULT_TONE_MAPPING_PARAMETERS['background_soc'], large_scale_gain=3.5,
                      background_target_gray=112, background_output_span=100)
        actual, info = background_soc_u8(source, 16383, **params)
        reference, _ = background_soc_u8(source, 16383, **dict(params, background_target_gray=128))
        np.testing.assert_array_equal(actual.astype(int), reference.astype(int) - 16)
        self.assertEqual(info['black_percent'], 0)
        stage = AlgorithmStage('background_soc')
        self.assertEqual(stage.parameters, DEFAULT_TONE_MAPPING_PARAMETERS['background_soc'])

    def test_image_uvc_controls_reset_preview_and_saved_manifest(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        app = QApplication.instance() or QApplication([])
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            defaults = DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted']
            combo = window.raw_input_mapping_combo
            self.assertEqual(combo.currentData(), 'histogram_weighted')
            self.assertTrue(hasattr(window, 'raw_pipeline_editor'))
            self.assertEqual(window.raw_pipeline_editor.configuration(), [])
            self.assertEqual(window.current_tone_mapping_parameters(),
                             DEFAULT_TONE_MAPPING_PARAMETERS['histogram_weighted'])
            self.assertEqual(combo.findData('background_adaptive'), -1)
            self.assertEqual(combo.findData('background_soc'), -1)
            self.assertEqual(window.current_tone_mapping_parameters(), defaults)
            window.tone_histogram_weighted_gain_limit.setValue(4)
            self.assertEqual(window.current_tone_mapping_parameters()['histogram_weighted_gain_limit'], 4)
            window.reset_tone_mapping_parameters()
            self.assertEqual(window.current_tone_mapping_parameters(), defaults)
            for editor in (window.raw_pipeline_editor, window.uvc_pipeline_editor):
                self.assertEqual(editor.add_algorithm_combo.findData('background_adaptive'), -1)
                self.assertGreaterEqual(editor.add_algorithm_combo.findData('background_soc'), 0)
                editor.set_stages([AlgorithmStage('background_soc')])
                self.assertFalse(editor.parameter_rows[editor.stage_large_scale_gain].isHidden())
                editor.stage_large_scale_gain.setValue(3.5)
                saved = json.loads(json.dumps(editor.configuration()))
                editor.set_stages(saved)
                self.assertEqual(editor.configuration(), saved)
                editor.reset_selected_step()
                self.assertEqual(editor.configuration()[0]['parameters'], DEFAULT_TONE_MAPPING_PARAMETERS['background_soc'])
                editor.stage_large_scale_gain.setValue(4)
                editor.reset_all_parameters()
                self.assertEqual(editor.configuration()[0]['parameters'], DEFAULT_TONE_MAPPING_PARAMETERS['background_soc'])
                editor.set_stages([AlgorithmStage('gamma')])
                self.assertTrue(editor.parameter_rows[editor.stage_large_scale_gain].isHidden())
            window.raw_pipeline_editor.set_stages([])
            source = np.tile(np.arange(2260, 2290, dtype=np.uint16), (40, 1))
            window.raw_algorithm_info = dict(value_max=16383, bit_depth=14, value_name='RAW DN', source_type='raw',
                                             width=30, height=40)
            with patch.object(window, 'make_output', side_effect=AssertionError('Preview wrote files')):
                preview, _, _ = window.prepare_raw_pipeline_input(source)
            expected, *_ = apply_tone_mapping(source, 'histogram_weighted', 16383)
            np.testing.assert_array_equal(preview, expected)
            import tempfile
            from pathlib import Path
            from PIL import Image
            module = 'thermal_toolkit.features.image_algorithm.page.'
            with tempfile.TemporaryDirectory() as folder:
                destination = Path(folder)
                with patch.object(window, 'load_analysis_source', return_value=(source, window.raw_algorithm_info)), \
                     patch.object(window, 'make_output', return_value=destination), \
                     patch(module + 'save_histogram_excel'), patch(module + 'save_quality_excel'):
                    window.run_raw_algorithm()
                manifest = json.loads((destination / 'pipeline.json').read_text(encoding='utf-8'))
                self.assertEqual(manifest['tone_mapping']['parameters'], defaults)
                np.testing.assert_array_equal(np.asarray(Image.open(destination / 'tone_mapped_histogram_weighted.png')), expected)
        finally:
            window.close()
            app.processEvents()


if __name__ == '__main__':
    unittest.main()
