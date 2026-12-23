"""Acceptance checks for the static mask, independent of Virtual COM transport."""
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
from openpyxl import load_workbook

from thermal_toolkit.core.settings import validated_toolkit_settings
from thermal_toolkit.features.bpr.calibration_run import run_static_calibration
from thermal_toolkit.features.bpr.coordinates import load_bpr_sie_coordinates
from thermal_toolkit.features.bpr.static_calibration import point_statistics, static_bad_pixels
from thermal_toolkit.features.nuc.calibration import build_masked_nt533_nuc_pair


class StaticBprTests(unittest.TestCase):
    def test_response_boundaries_and_polarity(self):
        low = np.full((1, 8), 1000.)
        for sign in (-1, 1):
            high = low + sign * np.array([70, 140, 69, 141, 80, 0, -100, 100])
            result = static_bad_pixels(low, high, None, {})
            self.assertEqual(result["response_reference_dn"], sign * 100)
            self.assertEqual(result["mask"].tolist(), [[False, False, True, True, False, True, True, False]])

    def test_rails_fractional_means_and_population_noise(self):
        for raw_max, dead, saturated in ((4095, 25, 4070), (16383, 100, 16283)):
            low = np.full((2, 8), 1000.)
            low[0, :4] = dead, dead + .25, saturated - 100, saturated - 100.25
            high = low + 100
            std = np.ones_like(low)
            std[0, 4:6] = 4.5, 4.51
            high[0, 5] += 7
            result = static_bad_pixels(low, high, std, {}, raw_max=raw_max)
            self.assertEqual(result["response_reference_dn"], 100)
            self.assertEqual(result["noise_limit_dn"], 4.5)
            self.assertEqual(np.flatnonzero(result["mask"]).tolist(), [0, 2, 5])
            self.assertEqual(np.flatnonzero(result["masks"]["Temporal Noise"]).tolist(), [5])

    def test_integer_accumulators_and_floating_point_means(self):
        frames = np.full((64, 2, 2), 65535, dtype=np.uint16)
        frames[0, 0, 0] -= 1
        frames[:, 0, 1] = 0
        total = frames.sum(0, dtype=np.uint32)
        squares = np.square(frames, dtype=np.uint64).sum(0)
        mean, std = point_statistics(total, squares, len(frames))
        np.testing.assert_array_equal(mean, frames.mean(0))
        np.testing.assert_allclose(std, frames.std(0))
        self.assertIsNone(point_statistics(total, None, 64)[1])

    def test_invalid_samples_and_no_usable_pixels(self):
        a = np.full((4, 4), 1000.)
        for low, high, std in ((a, a, None), (a, a + 3100, None), (a, a + 100, -a),
                               (a, a + 100, a[0]), (a * 0, a, None), (a, a * np.nan, None)):
            with self.assertRaises(ValueError):
                static_bad_pixels(low, high, std, {})
        with self.assertRaises(ValueError):
            static_bad_pixels(a, a + 100, None, {"saturated_dn": 25})
        for n, m in ((1, 1), (2, 3), (65, 65)):
            with self.assertRaisesRegex(ValueError, "equal Low and High"):
                run_static_calibration([None]*n, [None]*m, 4, 4, 4095, {}, self.fail)

    def test_static_overflow_produces_report_without_a_truncated_table(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            low = np.full((80, 120), 1000, dtype="<u2")
            high = low + 100
            high.flat[:4096] = 1000
            low.tofile(out / "low.raw")
            high.tofile(out / "high.raw")
            run_static_calibration([out / "low.raw"] * 2, [out / "high.raw"] * 2,
                                   120, 80, 4095, {}, lambda: out)
            self.assertFalse((out / "dpc_table.bin").exists())
            report = json.loads((out / "calibration_summary.json").read_text())
            self.assertEqual(report["union_count"], 4096)
            self.assertFalse(report["dpc_table_generated"])
            self.assertIn("4,095", report["dpc_table_skip_reason"])

    def test_settings_are_separate_and_restore_invalid_rails(self):
        values = validated_toolkit_settings({
            "static_bad_pixel_calibration": {"noise_factor": 3.75, "dead_dn": 111, "saturated_dn": 110},
            "terminal_bpr_calibration": {"dead_dn": 30, "average_frames": 16, "window": 7},
            "terminal_nuc_calibration": {"average_frames": 50},
        })
        static = values["static_bad_pixel_calibration"]
        online = values["terminal_bpr_calibration"]
        self.assertEqual((static["noise_factor"], static["dead_dn"], static["saturated_dn"]), (3.75, 25, 4070))
        self.assertEqual((online["dead_dn"], online["noise_factor"], online["average_frames"]), (30, 4.5, 16))
        self.assertEqual(values["terminal_nuc_calibration"]["average_frames"], 50)

    def test_same_frames_give_same_tables_and_comparison_is_report_only(self):
        low = np.full((4, 480, 640), 1000, dtype="<u2")
        low[::2] -= 2
        low[:, 0, 0] = 25
        low[:, 0, 1] = (25, 25, 25, 26)
        low[:, 1, 5] = (990, 1010, 990, 1010)
        low[:, 80, 120] += 300  # Constant offset, legacy DC hit only.
        high = low + 100
        high[:, 1, 2] = 4070
        high[:, 1, 3] -= 50
        high[:, 1, 4] += 50
        high[:, 4, 4] = (1000, 1120, 1120, 1156)  # Only frame 0 has an abnormal slope.
        expected = [(0, 0), (2, 1), (3, 1), (4, 1), (5, 1)]
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            files = []
            for prefix, frames in (("low", low), ("high", high)):
                paths = [out / f"{prefix}{i}.raw" for i in range(len(frames))]
                for frame, path in zip(frames, paths):
                    frame.tofile(path)
                files.append(paths)
            run_static_calibration(*files, 640, 480, 4095, {}, lambda: out)
            dpc = out / "dpc_table.bin"
            self.assertEqual(load_bpr_sie_coordinates(dpc)[0], expected)
            report = json.loads((out / "calibration_summary.json").read_text())
            self.assertEqual(report["union_count"], len(expected))
            self.assertGreater(report["legacy_comparison"]["legacy_only"], 0)
            book = load_workbook(out / "bad_pixel_coordinates.xlsx", read_only=True)
            try:
                self.assertEqual(book.sheetnames, ["Summary", "Static mask", "Legacy comparison"])
                self.assertEqual([row[:2] for row in list(book["Static mask"].values)[1:]], expected)
                self.assertIn((120, 80), [row[:2] for row in book["Legacy comparison"].values])
            finally:
                book.close()
            args = low.mean(0), high.mean(0), low.std(0), {}
            kb, n = build_masked_nt533_nuc_pair(*args)
            joint, m = build_masked_nt533_nuc_pair(*args, include_bpr=True)
            self.assertEqual((n, m), (len(expected), len(expected)))
            self.assertEqual(joint, kb + dpc.read_bytes())
            k, b = np.frombuffer(kb, "<i2").reshape(2, 480, 640)
            for x, y in expected:
                self.assertEqual((k[y, x], b[y, x]), (128, 0))
            self.assertNotEqual(b[80, 120], 0)
