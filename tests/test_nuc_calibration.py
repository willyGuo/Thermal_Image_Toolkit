import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import numpy as np

from thermal_toolkit.core.qt import QApplication, QFormLayout, QStackedWidget, QWidget
from thermal_toolkit.features.nuc.calibration import (
    apply_novatek_nuc, build_novatek_nuc_tables, build_nt533_nuc_pair, apply_nt533_nuc_x8,
    build_masked_nt533_nuc_pair,
)
from thermal_toolkit.features.nuc.calculation_page import NucCalculationPageMixin
from thermal_toolkit.io.raw import load_analysis_image


class NucTablesTests(unittest.TestCase):
    def test_nt533_mask_excludes_bad_pixels_from_gain_and_midpoint(self):
        mask = np.ones((480, 640), dtype=bool)
        mask.flat[:2] = False
        low = np.full(mask.shape, 65535, dtype="<u2")
        high = np.zeros_like(low)
        low.flat[:2] = [1000, 1200]
        high.flat[:2] = [1150, 1450]
        pair = build_nt533_nuc_pair(low.tobytes(), high.tobytes(), bad_pixel_mask=mask)
        k = np.frombuffer(pair, "<u2", count=low.size)
        b = np.frombuffer(pair, "<i2", offset=low.nbytes)
        self.assertIn(k[0], (170, 171))
        self.assertIn(k[1], (102, 103))
        np.testing.assert_array_equal((np.array([1075, 1325]) * k[:2] >> 4) + b[:2], 1200 * 8)
        self.assertTrue(np.all(k[2:] == 128))
        self.assertTrue(np.all(b[2:] == 0))
        mask[:] = True
        with self.assertRaisesRegex(ValueError, "No usable pixels"):
            build_nt533_nuc_pair(low.tobytes(), high.tobytes(), bad_pixel_mask=mask)

    def test_nt533_single_frame_mask_preserves_correctable_dc_and_excludes_invalid_slopes(self):
        low = np.full((480, 640), 1000, dtype="<u2")
        high = low + 100
        low[0, 0], high[0, 0] = 1900, 2000  # DC only
        high[0, 20] = 1010  # would overflow Q7
        high[0, 40] = 1000
        high[0, 60] = 900
        pair, count = build_masked_nt533_nuc_pair(low.tobytes(), high.tobytes(), None, {})
        self.assertEqual(count, 3)
        offsets = np.frombuffer(pair, "<i2", offset=low.nbytes)
        self.assertEqual(offsets[0], -7200)  # correct the stable offset with NUC
        np.testing.assert_array_equal(offsets[[20, 40, 60]], 0)
        np.testing.assert_array_equal(np.frombuffer(pair, "<u2", count=low.size)[[20, 40, 60]], 128)
        with self.assertRaisesRegex(ValueError, "Median response is zero"):
            build_masked_nt533_nuc_pair(low.tobytes(), low.tobytes(), None, {})

    def test_joint_calibration_rejects_dpc_overflow_without_truncating(self):
        low = np.full((480, 640), 1000, dtype="<u2")
        high = low + 100
        high[::8, ::8] = 1000  # 4,800 zero-response points
        with self.assertRaisesRegex(ValueError, "4,095"):
            build_masked_nt533_nuc_pair(low, high, np.ones_like(low), {}, include_bpr=True)

    def test_nt533_q7_compensates_at_each_pixel_midpoint(self):
        # Mean response is 501.5 DN. The first pixel's ideal gain is 1.003
        # and offset is -6. Both adjacent integers must occur in each group.
        low = np.full(640 * 480, 2000, dtype="<u2")
        high = np.resize(np.array([2500, 2503], dtype="<u2"), low.size)
        payload = build_nt533_nuc_pair(low.tobytes(), high.tobytes())
        k = np.frombuffer(payload, dtype="<u2", count=low.size)
        b = np.frombuffer(payload, dtype="<i2", offset=low.nbytes)
        self.assertEqual(set(k[::2]), {128, 129})
        self.assertEqual(set(k[1::2]), {127, 128})
        self.assertAlmostEqual(k[::2].mean(), 128 * 501.5 / 500, delta=0.005)
        self.assertAlmostEqual(k[1::2].mean(), 128 * 501.5 / 503, delta=0.005)
        # The frame midpoint 2250.75 is represented exactly in eighths.
        midpoint_product = ((low.astype(np.int64) + high) * k) >> 5
        np.testing.assert_array_equal(midpoint_product + b, 18006)
        self.assertTrue(np.all(b[::2][k[::2] == 128] == 6))
        self.assertEqual(build_nt533_nuc_pair(low.tobytes(), high.tobytes()), payload)
        self.assertEqual(build_nt533_nuc_pair(high.tobytes(), low.tobytes()), payload)

    def test_nt533_q7_ties_preserve_fractional_means(self):
        low = np.resize(np.array([1000, 1001], dtype="<u2"), 640 * 480)
        payload = build_nt533_nuc_pair(low.tobytes(), (low + 128).astype("<u2").tobytes())
        k = np.frombuffer(payload, dtype="<u2", count=low.size)
        b = np.frombuffer(payload, dtype="<i2", offset=low.nbytes)
        self.assertTrue(np.all(k == 128))
        np.testing.assert_array_equal(b, np.resize([4, -4], low.size))

        low.fill(1000)
        high = low + np.resize(np.array([128, 129], dtype="<u2"), low.size)
        payload = build_nt533_nuc_pair(low.tobytes(), high.astype("<u2").tobytes())
        k = np.frombuffer(payload, "<u2", count=low.size)
        b = np.frombuffer(payload, "<i2", offset=low.nbytes)
        self.assertAlmostEqual(k[::2].mean(), 128.5, delta=.005)
        np.testing.assert_array_equal((((low.astype(int) + high) * k) >> 5) + b, 8514)
        # Reversing polarity preserves the pair even for a non-unity gain.
        self.assertEqual(build_nt533_nuc_pair(high.astype("<u2").tobytes(), low.tobytes()), payload)

    def test_nt533_rejects_invalid_points_and_q7_gain_rounded_to_256(self):
        low = np.full(640 * 480, 1000, dtype="<u2")
        for delta, error in (
            ([0, 0], "same mean"),
            ([128, -1], "wrong direction"),
            ([128, 383], "Q7 range"),
        ):
            with self.subTest(delta=delta), self.assertRaisesRegex(ValueError, error):
                high = (low + np.resize(delta, low.size)).astype("<u2")
                build_nt533_nuc_pair(low.tobytes(), high.tobytes())

    def test_cannot_calibrate_an_already_scaled_plane(self):
        low = np.full(640 * 480, 18000, "<u2")
        with self.assertRaisesRegex(ValueError, "unscaled input RAW"):
            build_nt533_nuc_pair(low.tobytes(), (low + 80).tobytes())

    def test_nt533_preserves_eighths_and_saturates(self):
        raw = np.array([2240, 2240, 0, 4095, 1000], dtype="<u2")
        k = np.array([129, 129, 128, 255, 128], dtype="<u2")
        b = np.array([0, -1, -2, 32767, 0], dtype="<i2")
        np.testing.assert_array_equal(apply_nt533_nuc_x8(raw, k, b), [18060, 18059, 0, 65535, 8000])
        k[0] = 256
        with self.assertRaises(ValueError):
            apply_nt533_nuc_x8(raw, k, b)

    def test_q8_and_q14_known_gain_and_b(self):
        low = np.array([[100, 220]], dtype=np.uint16)
        high = np.array([[300, 620]], dtype=np.uint16)
        for n in (8, 14):
            k, b, valid, low_mean, high_mean = build_novatek_nuc_tables(low, high, 50, n)
            np.testing.assert_array_equal(k, [[3 * (1 << n) // 2, 3 * (1 << n) // 4]])
            np.testing.assert_array_equal(b, [[-7, 7]])
            self.assertTrue(valid.all())
            self.assertEqual((low_mean, high_mean), (160, 460))
            np.testing.assert_array_equal(apply_novatek_nuc(high, k, b, 16383, n), [[460, 459]])
        for actual, expected in zip(build_novatek_nuc_tables(low, high, 50),
                                    build_novatek_nuc_tables(low, high, 50, 8)):
            np.testing.assert_array_equal(actual, expected)

    def test_integer_reference_across_all_supported_n(self):
        low = np.array([[100, 250, 800], [600, 1000, 1500]], dtype=np.uint16)
        high = np.array([[101, 700, 1300], [900, 7000, 4000]], dtype=np.uint16)
        for n in range(16):
            k, b, valid, lo, hi = build_novatek_nuc_tables(low, high, 50, n)
            for index in np.ndindex(low.shape):
                delta = int(high[index]) - int(low[index])
                raw_k = ((hi - lo) * (1 << n)) // delta if delta > 50 else 0
                expected_valid = raw_k > 0
                expected_k = min(raw_k, 65535) if expected_valid else 1 << n
                old_b = lo - expected_k * int(low[index]) // (1 << n)
                numerator = -old_b * (1 << n)
                expected_b = (abs(numerator) + expected_k // 2) // expected_k
                expected_b *= -1 if numerator < 0 else 1
                expected_b = max(-32768, min(32767, expected_b)) if expected_valid else 0
                self.assertEqual(int(k[index]), expected_k)
                self.assertEqual(int(b[index]), expected_b)
                self.assertEqual(bool(valid[index]), expected_valid)

    def test_saturation_and_invalid_identity(self):
        low = np.array([[100, 100, 100]], dtype=np.uint16)
        high = np.array([[100, 102, 10000]], dtype=np.uint16)
        for n in (0, 8, 14, 15):
            k, b, valid, _, _ = build_novatek_nuc_tables(low, high, 1, n)
            self.assertFalse(valid[0, 0])
            self.assertEqual(int(k[0, 0]), 1 << n)
            self.assertEqual(int(b[0, 0]), 0)
            self.assertEqual(int(apply_novatek_nuc(low, k, b, 16383, n)[0, 0]), 100)
            if n >= 8:
                self.assertEqual(int(k[0, 1]), 65535)
        for n in (-1, 16, 31, 8.5):
            with self.assertRaises(ValueError):
                build_novatek_nuc_tables(low, high, 1, n)


class CalculationHarness(QWidget, NucCalculationPageMixin):
    width = height = 2
    raw_max = 16383

    def __init__(self):
        super().__init__()
        self.stack = QStackedWidget(self)
        self.preview_original = Mock()
        self.preview_result = Mock()
        self.log = Mock()
        self.build_nuc_calculation_page()

    def _form_page(self):
        page = QWidget()
        return page, QFormLayout(page)


class NucExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_nt533_uses_the_same_pair_as_live_calibration(self):
        widget = CalculationHarness()
        self.addCleanup(widget.close)
        low = np.resize(np.array([1999, 2000], "<u2"), (480, 640))
        high = np.resize(np.array([2076, 2079], "<u2"), (480, 640))
        widget._get_nuc_inputs = lambda: (low, high, [], [], [], [])
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            widget.make_output = lambda _: out
            widget.run_nuc_calculate()
            self.assertEqual((out / "K_q7.bin").read_bytes() + (out / "B_x8.bin").read_bytes(),
                             build_nt533_nuc_pair(low.tobytes(), high.tobytes()))
            counts = np.fromfile(out / "high_nuc_corrected_x8.raw", "<u2").reshape(low.shape)
            np.testing.assert_array_equal(widget.current_result, counts / 8.)

    def test_x8_analysis_keeps_all_low_bits(self):
        with tempfile.TemporaryDirectory() as directory:
            samples = np.array([18400, 18401, 18402, 18403], "<u2")
            for name in ("corrected_nuc_x8.raw", "high_nuc_corrected_x8.raw",
                         "snapshot_0001_corrected_x8_raw16_640x480.raw",
                         "frame_000123_t34ms_corrected_x8_raw16_640x480.raw",
                         "snapshot_0004_ffc_input_x8_01_raw16_640x480.raw"):
                file = Path(directory) / name
                samples.tofile(file)
                pixels, info = load_analysis_image(file, 2, 2, 12)
                self.assertEqual(info["value_max"], 32767)
                self.assertEqual(info["counts_per_dn"], 8)
                np.testing.assert_array_equal(pixels.ravel(), samples)
            normal = file.with_name("snapshot_0001_corrected_raw16_640x480.raw")
            samples.tofile(normal)
            self.assertEqual(load_analysis_image(normal, 2, 2, 12)[1]["value_max"], 4095)

    def test_selected_n_drives_export_and_preview(self):
        widget = CalculationHarness()
        self.addCleanup(widget.close)
        widget.nuc_table_format.setCurrentIndex(1)
        self.assertEqual(widget.nuc_calculate_gain_shift.value(), 8)
        self.assertFalse(widget.nuc_calculate_gain_shift.keyboardTracking())
        low = np.array([[100, 220], [100, 220]], dtype=np.uint16)
        high = np.array([[300, 620], [300, 620]], dtype=np.uint16)
        widget._get_nuc_inputs = lambda: (low, high, ["low"], ["high"], [], [])
        for n in (8, 14):
            with tempfile.TemporaryDirectory() as folder:
                out = Path(folder)
                widget.make_output = lambda _: out
                widget.nuc_calculate_gain_shift.setValue(n)
                widget.run_nuc_calculate()
                k = np.fromfile(out / "point1_K.bin", dtype="<u2").reshape(low.shape)
                b = np.fromfile(out / "point1_B.bin", dtype="<i2").reshape(low.shape)
                np.testing.assert_array_equal(k, [[3 * (1 << n) // 2, 3 * (1 << n) // 4]] * 2)
                corrected = apply_novatek_nuc(high, k, b, 16383, n)
                np.testing.assert_array_equal(widget.current_result, corrected)
                np.testing.assert_array_equal(np.fromfile(out / "high_nuc_corrected.raw", dtype="<u2").reshape(low.shape), corrected)
                self.assertIn(f"Q{n}", (out / "nuc_summary.txt").read_text(encoding="utf-8"))
                self.assertIn(f"Q{n}", widget.nuc_calculate_format.text())


if __name__ == "__main__":
    unittest.main()
