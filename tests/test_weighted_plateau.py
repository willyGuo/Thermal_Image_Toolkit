"""Paper-equation fixtures, independent rational oracle, reports and UI wiring."""

import csv
from fractions import Fraction
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.parameters import DEFAULT_TONE_MAPPING_PARAMETERS
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.algorithms.weighted_plateau import weighted_plateau_u8
from thermal_toolkit.reports.weighted_plateau import save_weighted_plateau_intervals


def source_from_counts(counts, gap=1, offset=0):
    return np.repeat(np.arange(len(counts)) * gap + offset, counts).reshape(1, -1)


def reference_lut(source, maximum, window):
    """Scalar Fraction implementation of the published equations."""
    counts = [int(np.count_nonzero(source == dn)) for dn in range(maximum + 1)]
    nonzero = [v for v in counts if v]
    radius = window // 2
    peaks = [nonzero[i] for i in range(radius, len(nonzero) - radius)
             if all(nonzero[i] >= nonzero[j] for j in range(i-radius, i+radius+1))]
    upper = Fraction(sum(peaks), len(peaks)) if peaks else Fraction(max(nonzero))
    lower = min(source.size, upper * len(nonzero)) / (maximum + 1)
    modified = [max(lower, min(Fraction(v), upper)) if v else Fraction(0) for v in counts]
    total, cumulative = sum(modified), Fraction(0)
    native = []
    for count in modified:
        cumulative += count
        native.append(min(maximum, int((maximum + 1) * cumulative / total)))
    return upper, lower, native, [min(255, v * 256 // (maximum + 1)) for v in native]


class WeightedPlateauTests(unittest.TestCase):
    def test_hand_computed_peak_thresholds_and_inclusive_cdf(self):
        # Two complete-window peaks: 9 and 7; Upper=8, Lower=28/256.
        source = source_from_counts([1, 2, 9, 3, 1, 2, 7, 2, 1], gap=2, offset=100)
        data = {}
        result, info = weighted_plateau_u8(source, 255, interval_data=data)
        self.assertEqual(info['local_peak_count'], 2)
        self.assertEqual(info['upper_plateau_count'], 8)
        self.assertEqual(info['lower_plateau_count'], 28 / 256)
        self.assertEqual(info['peak_fallback'], 'none')
        self.assertEqual(info['clipped_histogram_count'], 1)
        self.assertEqual(info['processed_histogram_total'], 27)
        self.assertEqual(data['lut'][100:117:2].tolist(), [9, 28, 104, 132, 142, 161, 227, 246, 255])
        self.assertFalse(np.any(data['processed_histogram'][101:116:2]))
        np.testing.assert_array_equal(result, data['lut'][source])
        # The first populated gray is positive: no old zero-prefix interval mapping.
        self.assertEqual(int(result.min()), 9)

    def test_lower_floor_uses_upper_times_L_branch_and_keeps_fractions(self):
        source = source_from_counts([1000, 1, 1, 9, 1, 1, 7, 1, 1])
        data = {}
        _, info = weighted_plateau_u8(source, 15, interval_data=data)
        self.assertEqual(info['upper_plateau_count'], 8)
        self.assertEqual(info['lower_plateau_count'], 4.5)
        self.assertEqual(data['processed_histogram'][:9].tolist(), [8, 4.5, 4.5, 8, 4.5, 4.5, 7, 4.5, 4.5])
        self.assertEqual(info['processed_histogram_total'], 50)

    def test_fractional_upper_matches_independent_oracle_in_all_raw_domains(self):
        source = source_from_counts([1, 2, 10, 3, 1, 2, 7, 2, 1], gap=3, offset=12)
        for maximum in (255, 1023, 16383, 65535):
            with self.subTest(maximum=maximum):
                upper, lower, native, display = reference_lut(source, maximum, 5)
                data = {}
                _, info = weighted_plateau_u8(source, maximum, interval_data=data)
                self.assertEqual(info['upper_plateau_count'], float(upper))
                self.assertEqual(info['upper_plateau_count'], 8.5)
                self.assertEqual(info['lower_plateau_count'], float(lower))
                np.testing.assert_array_equal(data['native_lut'], native)
                np.testing.assert_array_equal(data['lut'], display)
                self.assertTrue(np.all(np.diff(data['lut'].astype(int)) >= 0))

    def test_tied_peaks_follow_equation_four_and_endpoint_peaks_are_excluded(self):
        _, info = weighted_plateau_u8(source_from_counts([2] * 7), 255)
        self.assertEqual(info['local_peak_count'], 3)
        self.assertEqual(info['upper_plateau_count'], 2)
        # No padding or endpoint inclusion: the huge first bin is not a peak.
        _, info = weighted_plateau_u8(source_from_counts([100, 1, 1, 9, 1, 1]), 255)
        self.assertEqual(info['upper_plateau_count'], 9)

    def test_missing_peaks_and_constant_input_are_explicit(self):
        for counts in ([1, 2, 3], [1, 2, 3, 4, 5, 6], [8]):
            source = source_from_counts(counts, offset=100)
            _, info = weighted_plateau_u8(source, 16383)
            self.assertEqual(info['peak_fallback'], 'global_peak')
            self.assertEqual(info['local_peak_count'], 0)
            self.assertEqual(info['upper_plateau_count'], max(counts))
        for dn in (0, 8000, 16383):
            result, _ = weighted_plateau_u8(np.full((3, 7), dn), 16383)
            self.assertTrue(np.all(result == 255))

    def test_window_changes_peaks_and_configured_domain_controls_lower(self):
        source = source_from_counts([1, 4, 2, 9, 1, 3, 2, 7, 1])
        outputs = []
        for window in (3, 5, 7):
            upper, lower, native, display = reference_lut(source, 255, window)
            data = {}
            result, info = weighted_plateau_u8(source, 255, plateau_window=window, interval_data=data)
            self.assertEqual(info['upper_plateau_count'], float(upper))
            np.testing.assert_array_equal(data['lut'], display)
            outputs.append(result)
        self.assertFalse(np.array_equal(outputs[0], outputs[1]))
        _, a = weighted_plateau_u8(source, 255)
        _, b = weighted_plateau_u8(source, 16383)
        self.assertEqual(a['lower_plateau_count'] / b['lower_plateau_count'], 64)

    def test_invalid_inputs(self):
        for window in (0, 2, 4, 102, 3.5):
            with self.assertRaises(ValueError):
                weighted_plateau_u8(np.ones((2, 2)), 255, plateau_window=window)
        for source in (np.empty((0, 0)), np.ones(5), np.array([[np.nan]]), np.array([[np.inf]])):
            with self.assertRaises(ValueError):
                weighted_plateau_u8(source, 255)
        for maximum in (0, 65536, 255.5):
            with self.assertRaises(ValueError):
                weighted_plateau_u8(np.ones((2, 2)), maximum)

    def test_tone_defaults_legacy_snapshot_and_automatic_clip_independence(self):
        source = source_from_counts([1, 2, 9, 3, 1, 2, 7, 2, 1], offset=100)
        options = dict(plateau_upper=99, plateau_lower=1, plateau_gain_limit=0.1,
                       plateau_bright_weight=2, plateau_bright_percentile=0,
                       plateau_weight_mode='adjacent', plateau_redistribute=True,
                       plateau_mode='weighted', plateau_low_percentile=1, plateau_high_percentile=99)
        expected, _ = weighted_plateau_u8(source, 255)
        with patch.dict(weighted_aci.ACTIVE_WEIGHTED_ACI, enabled=True):
            result, details, info, used = apply_tone_mapping(source, 'weighted_plateau', 255, options)
        np.testing.assert_array_equal(result, expected)
        self.assertEqual(used, {'plateau_window': 5})
        self.assertIn('ADPHE 2012', details)
        self.assertEqual(info['algorithm'], 'ADPHE_2012')
        replay, *_ = apply_tone_mapping(source, 'weighted_plateau', 255, json.loads(json.dumps(used)))
        np.testing.assert_array_equal(replay, result)

    def test_csv_covers_every_dn_and_both_luts(self):
        source = source_from_counts([1, 2, 10, 3, 1, 2, 7, 2, 1], gap=2, offset=100)
        data = {}
        weighted_plateau_u8(source, 255, interval_data=data)
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / 'adphe.csv'
            save_weighted_plateau_intervals(destination, source, 255, {'plateau_upper': 99})
            with destination.open(encoding='utf-8-sig', newline='') as stream:
                rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 256)
        for i, row in enumerate(rows):
            self.assertEqual(int(row['dn']), i)
            self.assertEqual(float(row['plateau_count']), data['processed_histogram'][i])
            self.assertEqual(float(row['cdf']), data['cdf'][i])
            self.assertEqual(int(row['native_output']), data['native_lut'][i])
            self.assertEqual(int(row['output_u8']), data['lut'][i])
        self.assertNotIn('bright_multiplier', rows[0])
        self.assertNotIn('gain_limit_gray_per_dn', rows[0])


class WeightedPlateauUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from thermal_toolkit.core.qt import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_controls_reset_and_side_effect_free_native_preview(self):
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        with patch.object(ThermalRawToolkit, 'refresh_camera_devices'):
            window = ThermalRawToolkit()
        try:
            combo = window.raw_input_mapping_combo
            combo.setCurrentIndex(combo.findData('weighted_plateau'))
            window.sync_image_input_mapping()
            self.assertIn('ADPHE 2012', combo.currentText())
            self.assertEqual(window.current_tone_mapping_parameters(), {'plateau_window': 5})
            self.assertFalse(hasattr(window, 'tone_plateau_upper'))
            self.assertFalse(hasattr(window, 'tone_plateau_gain_limit'))
            self.assertFalse(window.tone_plateau_window.keyboardTracking())
            window.tone_plateau_window.setValue(7)
            combo.setCurrentIndex(combo.findData('percentile'))
            combo.setCurrentIndex(combo.findData('weighted_plateau'))
            self.assertEqual(window.current_tone_mapping_parameters(), {'plateau_window': 7})
            window.reset_tone_mapping_parameters()
            self.assertEqual(window.current_tone_mapping_parameters(), DEFAULT_TONE_MAPPING_PARAMETERS['weighted_plateau'])
            window.raw_algorithm_info = dict(bit_depth=14, value_max=16383, value_name='RAW DN', source_type='raw')
            source = source_from_counts([1, 2, 9, 3, 1, 2, 7, 2, 1], offset=8000)
            original = source.copy()
            with patch.object(window, 'make_output', side_effect=AssertionError('Preview wrote output')):
                result, maximum, _ = window.prepare_raw_pipeline_input(source)
            expected, *_ = apply_tone_mapping(source, 'weighted_plateau', 16383)
            np.testing.assert_array_equal(result, expected)
            np.testing.assert_array_equal(source, original)
            self.assertEqual(maximum, 255)
            self.assertEqual(window.raw_tone_mapping_parameters, {'plateau_window': 5})
            self.assertEqual(window.raw_tone_mapping_calculated['input_levels'], 16384)
            self.assertIn('Inclusive CDF', window.tone_mapping_calculated.text())
        finally:
            window.close()
            self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
