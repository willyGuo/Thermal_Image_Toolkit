import json
import os
import unittest
from unittest.mock import patch
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt5.QtWidgets import QApplication, QPushButton

from thermal_toolkit.features.serial_terminal.protocol import Frame, RAW_BEGIN, RAW_DATA, RAW_END
from thermal_toolkit.features.serial_terminal.tdc_calibration import (
    TDC_PIXELS, TDC_RAW_BYTES, TDC_TABLE_BYTES, build_tdc_table,
)
from thermal_toolkit.features.serial_terminal.tdc_dialog import TdcCalibrationDialog


class TdcCalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_signed_full_frame_little_endian_slopes(self):
        low = np.full(TDC_PIXELS, 1800, dtype="<u2")
        high = low.copy()
        high[0], high[-1] = 1815, 1795
        table = build_tdc_table(low.tobytes(), high.tobytes(), 25, 30)
        self.assertEqual(len(table), TDC_TABLE_BYTES)
        values = np.frombuffer(table, dtype="<f4")
        self.assertEqual((values[0], values[1], values[-1]), (3, 0, -1))
        with self.assertRaisesRegex(ValueError, "0.1"):
            build_tdc_table(low.tobytes(), high.tobytes(), 25, 25)

    def test_lens_workflow_uses_only_lens_temperature_and_uploads_only_lens(self):
        sent, ack = [], []

        def send(command, *, quiet=False):
            sent.append(command)
            return len(sent)

        dialog = TdcCalibrationDialog(send, lambda transfer, status: not ack.append((transfer, status)))
        dialog.state_changed.connect(dialog.refresh)
        dialog.available = True
        dialog.capture_component = True
        dialog.chunk = 256
        dialog.channel.setCurrentText("Lens")
        dialog.open_calibration()
        self.assertEqual(sent, ["GET lens temperature"])
        dialog.temperature_reply(dialog.temperature_request_id, {"ok": True, "value": 20})
        capture = dialog.capture_button
        self.assertEqual(dialog.objectName(), "calibrationDialog")
        self.assertEqual(dialog.parameters.objectName(), "calibrationParameters")
        self.assertEqual(dialog.findChildren(QPushButton, "primaryButton"), [capture])
        self.assertEqual(capture.text(), "Capture Low")
        metadata = {"kind": "tdc", "stage": "original", "link_session": 1, "session_id": 3,
                    "width": 640, "height": 480, "container_bits": 16, "format": "u16le",
                    "bytes": TDC_RAW_BYTES}

        def sample(dn, lens):
            request = dialog.request_id
            transfer = request + 100
            data = np.full(TDC_PIXELS, dn, dtype="<u2").tobytes()
            dialog.receive_raw(Frame(RAW_BEGIN, request, transfer, 0, json.dumps(metadata).encode()), 1)
            dialog.receive_raw(Frame(RAW_DATA, request, transfer, 1, data), 1)
            end = {"bytes": len(data), "crc32": zlib.crc32(data)}
            dialog.receive_raw(Frame(RAW_END, request, transfer, 2, json.dumps(end).encode()), 1)
            dialog.reply(request, {"ok": True, "sensor_c": None, "lens_c": lens})

        with patch.object(dialog.uploader, "start_payload") as upload:
            capture.click()
            self.assertFalse(capture.isEnabled())
            dialog._temperature_timer.timeout.emit()
            self.assertEqual(sent[-1], "EXEC tdc CAPTURE LENS")
            for dn in (1000, 1001, 1001, 1000):
                sample(dn, 20)
            self.assertIn("Lens 20.0000", dialog.low_label.text())
            upload.assert_not_called()
            self.assertEqual(capture.text(), "Capture High")
            self.assertTrue(capture.isEnabled())
            self.assertFalse(dialog.channel.isEnabled())
            capture.click()
            self.assertFalse(capture.isEnabled())
            for dn in (1020, 1021, 1021, 1020):
                sample(dn, 25)
            upload.assert_called_once()
            payload, target, chunk = upload.call_args.args
            self.assertEqual((target, chunk), ("tdc_lens", 256))
            np.testing.assert_array_equal(np.frombuffer(payload, dtype="<f4"), np.full(TDC_PIXELS, 4))
        dialog._upload_changed("Loaded into Liveview.", 100, False, False)
        self.assertEqual(capture.text(), "Capture Low")
        self.assertTrue(dialog.channel.isEnabled())
        self.assertFalse(dialog.result_banner.isHidden())
        self.assertIn("Loaded into Liveview", dialog.result_banner.detail.text())
        dialog.close()
        self.assertEqual(sent, ["GET lens temperature"] + ["EXEC tdc CAPTURE LENS"] * 8)
        self.assertEqual(ack, [(102 + i, "OK") for i in range(8)])


if __name__ == "__main__":
    unittest.main()
