import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from thermal_toolkit.algorithms import weighted_aci
from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8
from thermal_toolkit.algorithms.tone_mapping import apply_tone_mapping
from thermal_toolkit.reports.histogram_weighted import save_histogram_weighted_intervals


class WeightedHistogramBinsTests(unittest.TestCase):
    def setUp(self):
        aci = patch.object(weighted_aci, "ACTIVE_WEIGHTED_ACI", {"enabled": False})
        aci.start()
        self.addCleanup(aci.stop)

    def test_groups_build_a_curve_applied_to_native_dn(self):
        raw = np.array([[8000, 8005, 8015, 8017, 8024, 8032, 8034, 8044, 8047]], dtype=np.uint16)
        saved = raw.copy()
        data = {}
        mapped, info = histogram_weighted_mapping_native_u8(
            raw, 16383, clip_limit=0, bright_weight=2, bright_percentile=50,
            histogram_bins=1024, lut_data=data,
        )
        # Counts 3, 2, 4 yield weights 5 and 6; the right interval is bright.
        expected = np.rint(np.interp(raw, [8000, 8023.5, 8047], [0, 255 * 5 / 17, 255]))
        np.testing.assert_array_equal(mapped, expected)
        np.testing.assert_array_equal(raw, saved)
        np.testing.assert_array_equal(data["histogram"][500:503], [3, 2, 4])
        self.assertEqual(len(data["histogram"]), 1024)
        self.assertEqual(len(data["lut"]), 16384)
        self.assertEqual(info["bright_threshold_dn"], 8023.5)
        self.assertLess(int(mapped[0, 0]), int(mapped[0, 1]))

    def test_one_occupied_bin_and_y8(self):
        raw = np.array([[8001, 8006, 8014]], dtype=np.uint16)
        mapped, info = histogram_weighted_mapping_native_u8(raw, 16383, histogram_bins=1024)
        self.assertTrue(info["single_bin_linear_fallback"])
        np.testing.assert_array_equal(mapped, [[0, 98, 255]])
        flat, _ = histogram_weighted_mapping_native_u8(raw[:, :1], 16383, histogram_bins=1024)
        np.testing.assert_array_equal(flat, [[0]])

        y8 = np.arange(256, dtype=np.uint8).reshape(16, 16)
        native, _ = histogram_weighted_mapping_native_u8(y8, 255)
        grouped, info = histogram_weighted_mapping_native_u8(y8, 255, histogram_bins=1024)
        self.assertEqual(info["histogram_bins"], 256)
        np.testing.assert_array_equal(grouped, native)

    def test_interval_export_uses_the_same_lut(self):
        raw = np.array([[8001, 8004, 8015, 8021, 8030, 8090]], dtype=np.uint16)
        mapped, _, info, params = apply_tone_mapping(
            raw, "histogram_weighted", 16383, {"histogram_weighted_bins": 1024},
        )
        self.assertEqual(info["gain_anchor_dn"], 8015)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "intervals.csv"
            save_histogram_weighted_intervals(path, raw, 16383, params)
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = {int(row["dn_start"]): row for row in csv.DictReader(stream)
                        if 8001 <= int(row["dn_start"]) <= 8090}
        for dn, gray in zip(raw.ravel(), mapped.ravel()):
            self.assertEqual(int(rows[dn]["histogram_bins"]), 1024)
            self.assertEqual(int(rows[dn]["histogram_bin_width_dn"]), 16)
            self.assertEqual(int(rows[dn]["final_output_start"]), gray)
