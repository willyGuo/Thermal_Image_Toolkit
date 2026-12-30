"""Offscreen terminal behavior with an event-driven fake port; no hardware IO."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QObject, Qt, pyqtSignal
from PyQt5.QtSerialPort import QSerialPort
from PyQt5.QtTest import QSignalSpy, QTest
from PyQt5.QtWidgets import QPushButton
from thermal_toolkit.core.qt import QApplication
from thermal_toolkit.features.serial_terminal import page as terminal
from thermal_toolkit.features.serial_terminal.protocol import RESPONSE, encode_frame


class PortInfo:
    def __init__(self, name="COM7"):
        self.name = name

    def portName(self):
        return self.name

    def description(self):
        return "USB CDC Test Device"


class FakePort(QObject):
    readyRead = pyqtSignal()
    errorOccurred = pyqtSignal(int)
    Data8 = QSerialPort.Data8
    NoParity = QSerialPort.NoParity
    OneStop = QSerialPort.OneStop
    NoFlowControl = QSerialPort.NoFlowControl
    NoError = QSerialPort.NoError
    TimeoutError = QSerialPort.TimeoutError

    def __init__(self, parent=None):
        super().__init__(parent)
        self.opened = False
        self.allow_open = True
        self.writes = []
        self.incoming = b""
        self.pending = 0
        self.close_count = 0
        self.error_text = "Port is busy"

    def setReadBufferSize(self, size): self.buffer_size = size
    def setPortName(self, name): self.name = name
    def setBaudRate(self, baud): self.baud = baud
    def setDataBits(self, value): self.data_bits = value
    def setParity(self, value): self.parity = value
    def setStopBits(self, value): self.stop_bits = value
    def setFlowControl(self, value): self.flow = value
    def isOpen(self): return self.opened
    def errorString(self): return self.error_text
    def bytesToWrite(self): return self.pending

    def open(self, _mode):
        if not self.allow_open:
            self.errorOccurred.emit(int(QSerialPort.PermissionError))
            return False
        self.opened = True
        return True

    def close(self):
        self.opened = False
        self.close_count += 1

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data)

    def readAll(self):
        data, self.incoming = self.incoming, b""
        return data

    def feed(self, data):
        self.incoming += data
        self.readyRead.emit()


class SerialTerminalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.ports = patch.object(terminal.QSerialPortInfo, "availablePorts", return_value=[PortInfo()])
        self.ports.start()
        self.driver = patch.object(terminal, "QSerialPort", FakePort)
        self.driver.start()
        self.page = terminal.SerialTerminalPage()

    def tearDown(self):
        self.page.shutdown()
        self.page.console_widget.deleteLater()
        self.page.deleteLater()
        self.app.processEvents()
        self.driver.stop()
        self.ports.stop()

    def connect(self):
        self.page.connect_btn.click()
        self.assertTrue(self.page.port.isOpen())

    def connect_calibration(self, page, **capabilities):
        page.connect_btn.click()
        hello = dict(ok=True, protocol=1, raw_ack=True, link_session=5, device="NT533",
                     bpr_capture=True, nuc_raw_calibration=True, nuc_unpatched_raw=True, width=640, height=480,
                     sensor_bits=12, container_bits=16, table_upload=True,
                     table_targets={"dpc": "/mnt/userdata/thermal_op/dpc_table.bin",
                                    "nuc_kb_x8": "/mnt/userdata/thermal_op"})
        hello.update(capabilities)
        for request, data in (
            (1, hello), (2, dict(ok=True, settings=[])), (3, dict(ok=True, liveview=True)), (4, dict(ok=True, commands=[])),
        ):
            page.port.feed(encode_frame(RESPONSE, request, 0, 0, json.dumps(data).encode()))

    def test_weighted_clip_limit_write_and_readback_with_legacy_schema(self):
        p = self.page
        self.connect()

        def reply(request, data):
            p.port.feed(encode_frame(RESPONSE, request, 0, 0, json.dumps(data).encode()))

        reply(1, dict(ok=True, protocol=1, raw_ack=True, link_session=5, device="NT533"))
        clip = dict(key="agc_weighted_clip_limit", value="2.0", min=0, max=100, step=0.1,
                    group="Weighted", apply="frame")
        retired = [
            dict(clip, key="agc_weighted_band_weight", value="1.5", min=1, max=4),
            dict(clip, key="agc_weighted_band_low_percentile", value="90", max=99, step=1),
            dict(clip, key="agc_weighted_band_high_percentile", value="99", min=1, step=1),
        ]
        reply(2, dict(ok=True, settings=[clip, *retired]))
        reply(3, dict(ok=True, liveview=True))
        reply(4, dict(ok=True, commands=[]))
        self.assertEqual(p.device.group.currentText(), "Weighted Mapping")
        self.assertEqual(p.device.key.count(), 1)
        self.assertEqual(p.device.key.currentData(), clip["key"])
        self.assertEqual(set(p.device.schema), {clip["key"]})
        p.device.value.setValue(2.5)
        p.device.apply.click()
        self.assertEqual(p.port.writes[-1], b"@5 SET weighted_mapping clip_limit 2.5\r\n")
        reply(5, dict(ok=True, key=clip["key"], value="2.5", apply="frame"))
        self.assertFalse(p._pending)
        self.assertEqual(p.device.saved_cfg_settings(), {clip["key"]: "2.5"})
        p.device.read.click()
        self.assertEqual(p.port.writes[-1], b"@6 GET weighted_mapping clip_limit\r\n")
        reply(6, dict(ok=True, key=clip["key"], value="2.5", apply="frame"))
        self.assertEqual(p.device.value.value(), 2.5)

    def test_calibration_button_order_and_distinct_styles(self):
        buttons = self.page.device.action_buttons
        grid = buttons["BPR"].parentWidget().layout()
        commands = ("BPR", "TDC", "NUC", "NUC_BPR")
        for row, command in enumerate(commands):
            self.assertIs(grid.itemAtPosition(row, 0).widget(), buttons[command])
        self.assertEqual(tuple(buttons[key].objectName() for key in commands),
                         ("captureButton", "tdcCalibrationButton", "startButton", "nucBprCalibrationButton"))
        for command in ("EXEC ffc RUN", "EXEC ffc SHADING", terminal.FFC_RAW_COMMAND):
            self.assertEqual(buttons[command].objectName(), self.page.device.snapshot.objectName())
        self.assertEqual(self.page.tdc_dialog.objectName(), self.page.nuc_dialog.objectName())

    def test_tdc_temperature_poll_tracks_selected_component_and_capture(self):
        p = self.page
        self.connect_calibration(p, tdc_raw_calibration=True, tdc_capture_component=True,
                                 sensor_temperature=True, lens_temperature=True,
                                 table_targets={"tdc_sensor": "/tmp/tdc_sensor.bin", "tdc_lens": "/tmp/tdc_lens.bin"})
        dialog = p.tdc_dialog
        console = p.console.toPlainText()

        def reply(request, **value):
            p.port.feed(encode_frame(RESPONSE, request, 0, 0, json.dumps(value).encode()))

        p.device.action_buttons["TDC"].click()
        self.assertEqual(dialog.temperature_title.text(), "Sensor Temperature")
        self.assertEqual(p.port.writes[-1], b"@5 GET sensor temperature\r\n")
        self.assertTrue(dialog.capture_button.isEnabled())
        reply(5, ok=True, value=30.125)
        self.assertEqual(dialog.temperature_label.text(), "30.1250 °C")
        self.assertEqual(p.device.sensor_temperature.text(), "Not read")
        timer = dialog._temperature_timer
        self.assertEqual(timer.interval(), 1000)
        self.assertTrue(QSignalSpy(timer.timeout).wait(2000))
        self.assertEqual(p.port.writes[-1], b"@6 GET sensor temperature\r\n")
        timer.timeout.emit()
        self.assertEqual(len(p.port.writes), 6)

        dialog.channel.setCurrentText("Lens")
        self.assertEqual(dialog.temperature_title.text(), "Lens Temperature")
        reply(6, ok=True, value=31.5)
        self.assertEqual(dialog.temperature_label.text(), "—")
        timer.timeout.emit()
        self.assertEqual(p.port.writes[-1], b"@7 GET lens temperature\r\n")
        reply(7, ok=True, value=35.75)
        self.assertEqual(dialog.temperature_label.text(), "35.7500 °C")

        timer.timeout.emit()
        command, sent, quiet = p._pending[8]
        p._pending[8] = (command, sent - 11, quiet)
        p._check_timeouts()
        self.assertEqual(dialog.temperature_label.text(), "Unavailable")
        timer.timeout.emit()
        self.assertEqual(p.port.writes[-1], b"@9 GET lens temperature\r\n")
        dialog.capture_button.click()
        self.assertEqual(p.port.writes[-1], b"@10 EXEC tdc CAPTURE LENS\r\n")
        reply(9, ok=True, value=36)
        timer.timeout.emit()
        self.assertEqual(len(p.port.writes), 10)
        reply(10, ok=False, error="Test capture ended.")
        timer.timeout.emit()
        self.assertEqual(p.port.writes[-1], b"@11 GET lens temperature\r\n")

        dialog.close()
        self.assertFalse(timer.isActive())
        reply(11, ok=True, value=36.5)
        self.assertEqual(dialog.temperature_label.text(), "—")
        self.assertEqual(p.console.toPlainText(), console)

    def test_tone_curve_readback_renders_all_knots_and_inactive_state(self):
        p = self.page
        self.connect_calibration(p)
        self.assertTrue(p.send_command("GET liveview tone_curve"))
        self.assertEqual(p.port.writes[-1], b"@5 GET liveview tone_curve\r\n")
        reply = dict(ok=True, pipeline_id=2, enabled=True, mode=1, auto_select=0,
                     agc="weighted_mapping", revision=4294967301, manual_lut_active=True,
                     input_scale=16, normalization_offset_dn=2380, normalization_gain=32, input_yv_blend=[0] * 9,
                     manual_left=[[i * 32, i * 32] for i in range(65)],
                     manual_right=[[2048 + i * 128, min(4095, 2048 + i * 128)] for i in range(17)])
        p.port.feed(encode_frame(RESPONSE, 5, 0, 0, json.dumps(reply).encode()))
        console = p.console.toPlainText()
        self.assertIn("Tone Curve ISP API readback", console)
        self.assertIn("revision=4294967301, manual LUT active=yes", console)
        self.assertIn("RAWALL packing scale: x16", console)
        self.assertIn("Input normalization: u12=clamp((RAW12-2380)*32,0,4095)", console)
        self.assertEqual(sum(line.startswith("Left ") for line in console.splitlines()), 65)
        self.assertEqual(sum(line.startswith("Right ") for line in console.splitlines()), 17)
        self.assertRegex(console, r"Right +16 +4096 +4095")
        p.console.clear()
        self.assertTrue(p.send_command("GET liveview tone_curve"))
        reply.update(enabled=False, manual_lut_active=False, input_scale=None)
        p.port.feed(encode_frame(RESPONSE, 6, 0, 0, json.dumps(reply).encode()))
        console = p.console.toPlainText()
        self.assertIn("manual LUT active=no", console)
        self.assertNotIn("RAWALL packing scale:", console)
        self.assertNotIn("Input normalization:", console)

    def test_tdc_math_diagnostic_renders_the_device_table(self):
        p = self.page
        self.connect_calibration(p)
        self.assertTrue(p.send_command("GET tdc diagnostic"))
        self.assertEqual(p.port.writes[-1], b"@5 GET tdc diagnostic\r\n")
        datum = dict(point=6, sensor_k=1.5, lens_k=0.75, drift_dn=4.5, expected_drift_dn=4.5,
                     correction_dn=5, expected_dn=5, predicted_raw_dn=1995, **{"pass": True})
        reply = dict(ok=True, diagnostic="tdc_math", synthetic=True, reference_c=25, sensor_c=30,
                     lens_c=21, raw_in_dn=2000, passed=10, total=10, points=[datum])
        p.port.feed(encode_frame(RESPONSE, 5, 0, 0, json.dumps(reply).encode()))
        console = p.console.toPlainText()
        self.assertIn("TDC CPU math (synthetic)", console)
        self.assertRegex(console, r"6 +1\.5 +0\.75 +4\.5 +4\.5 +5 +5 +1995 +PASS")
        self.assertIn("10/10 passed", console)

        self.assertTrue(p.send_command("GET tdc diagnostic"))
        datum.update(gfx_raw_dn=1996, **{"pass": False})
        reply.update(gfx=True, passed=9)
        p.port.feed(encode_frame(RESPONSE, 6, 0, 0, json.dumps(reply).encode()))
        console = p.console.toPlainText()
        self.assertIn("TDC GFX (synthetic)", console)
        self.assertIn("GFX RAW", console)
        self.assertRegex(console, r"6 +1\.5 +0\.75 +4\.5 +4\.5 +5 +5 +1995 +1996 +FAIL")
        self.assertIn("9/10 passed", console)

    def test_default_connect_send_enter_and_disconnect(self):
        p = self.page
        self.assertEqual(p.port_combo.currentData(), "COM7")
        self.assertFalse(p.send_btn.isEnabled())
        self.connect()
        self.assertEqual((p.port.baud, p.port.data_bits, p.port.parity, p.port.stop_bits, p.port.flow),
                         (115200, QSerialPort.Data8, QSerialPort.NoParity, QSerialPort.OneStop, QSerialPort.NoFlowControl))
        self.assertFalse(p.refresh_btn.isEnabled())
        p.message_edit.setText("HELLO")
        p.send_btn.click()
        self.assertEqual(p.port.writes, [b"@1 HELLO\r\n", b"HELLO\r\n"])
        self.assertEqual(p.message_edit.text(), "")
        self.assertIn("TX  HELLO", p.console.toPlainText())
        self.assertNotIn("RX", p.console.toPlainText())
        p.message_edit.setText("QQ")
        QTest.keyClick(p.message_edit, Qt.Key_Return)
        self.assertEqual(p.port.writes[-1], b"QQ\r\n")
        p.connect_btn.click()
        self.assertFalse(p.port.isOpen())
        self.assertFalse(p.send_btn.isEnabled())
        self.assertTrue(p.refresh_btn.isEnabled())

    def test_console_history_recalls_plain_and_framed_input_without_sending(self):
        p = self.page
        self.connect()
        edit = p.message_edit
        edit.setText("溫度")
        p.send_btn.click()
        edit.setText("GET system status")
        QTest.keyClick(edit, Qt.Key_Return)
        self.assertEqual(p.port.writes, [b"@1 HELLO\r\n", "溫度\r\n".encode(), b"@2 GET system status\r\n"])

        edit.setText("draft")
        for key, expected in (
            (Qt.Key_Down, "draft"),
            (Qt.Key_Up, "GET system status"),
            (Qt.Key_Up, "溫度"),
            (Qt.Key_Up, "溫度"),
            (Qt.Key_Down, "GET system status"),
            (Qt.Key_Down, "draft"),
        ):
            QTest.keyClick(edit, key)
            self.assertEqual(edit.text(), expected)
        self.assertEqual(len(p.port.writes), 3)

        QTest.keyClick(edit, Qt.Key_Up)
        edit.setText("GET raw status")
        QTest.keyClick(edit, Qt.Key_Return)
        QTest.keyClick(edit, Qt.Key_Up)
        self.assertEqual(edit.text(), "GET raw status")
        QTest.keyClick(edit, Qt.Key_Up)
        self.assertEqual(edit.text(), "GET system status")

    def test_console_history_keeps_only_sent_input_in_the_open_session(self):
        self.connect()
        p = self.page
        edit = p.message_edit
        edit.setText("ping")
        p.send_message()
        p.send_message()  # Blank lines can be sent but do not belong to history.
        p.port.pending = p.MAX_PENDING_BYTES
        edit.setText("unsent")
        p.send_message()
        self.assertEqual(edit.text(), "unsent")
        p.clear_btn.click()
        p.disconnect_port()
        p.port.pending = 0
        self.connect()

        QTest.keyClick(edit, Qt.Key_Up)
        self.assertEqual(edit.text(), "ping")
        QTest.keyClick(edit, Qt.Key_Up)
        self.assertEqual(edit.text(), "ping")
        QTest.keyClick(edit, Qt.Key_Down)
        self.assertEqual(edit.text(), "unsent")

        new_session = terminal.SerialTerminalPage()
        try:
            new_session.connect_btn.click()
            QTest.keyClick(new_session.message_edit, Qt.Key_Up)
            self.assertEqual(new_session.message_edit.text(), "")
        finally:
            new_session.shutdown()
            new_session.console_widget.deleteLater()
            new_session.deleteLater()

    def test_fixed_crlf_unicode_queue_limit_and_empty_enter(self):
        p = self.page
        self.connect()
        p.message_edit.setText("溫度")
        p.send_message()
        self.assertEqual(p.port.writes[-1], "溫度".encode() + b"\r\n")
        p.send_message()
        self.assertEqual(p.port.writes[-1], b"\r\n")
        count = len(p.port.writes)
        p.message_edit.setText("first\nsecond")
        p.send_message()
        self.assertEqual(len(p.port.writes), count)
        self.assertIn("Enter one line", p.console.toPlainText())
        p.port.pending = p.MAX_PENDING_BYTES
        p.message_edit.setText("keep")
        p.send_message()
        self.assertEqual(len(p.port.writes), count)
        self.assertEqual(p.message_edit.text(), "keep")
        self.assertIn("queue is full", p.console.toPlainText())

    def console_highlights(self):
        self.app.processEvents()
        block = self.page.console.document().begin()
        results = []
        while block.isValid():
            for span in block.layout().formats():
                text = block.text()[span.start:span.start + span.length]
                color = span.format.foreground().color()
                results.append((text, color.name()))
            block = block.next()
        return results

    def test_console_highlights_virtual_com_reply_and_rejection(self):
        p = self.page
        self.connect_calibration(p)
        p.clear_console()
        self.assertTrue(p.send_command("GET liveview status"))
        p.port.feed(encode_frame(RESPONSE, 5, 0, 0, b'{"ok":true,"liveview":true,"dsi_error":0}'))
        self.assertEqual(self.console_highlights(), [('"ok": true', "#45f58b")])
        self.assertTrue(p.send_command("SET liveview mipi_source 5"))
        p.port.feed(encode_frame(RESPONSE, 6, 0, 0, b'{"ok":false,"error":"SETTING_REJECTED"}'))
        self.assertEqual(self.console_highlights()[-1],
                         ("ERROR  SET liveview mipi_source 5: SETTING_REJECTED", "#ff6868"))

    def test_console_colors_follow_split_replies_and_preserve_plain_text(self):
        p = self.page
        self.connect()
        p.clear_console()
        c = p.console_widget
        c.tabs.setCurrentIndex(c.VIDEO)
        for data in (b"<test> O", b"K\r\nPASS book OKAY\r\n", b'{"ok": f', b'alse}\r\n', b"FA", b"IL\r\n"):
            p.port.feed(data)
        self.assertIn("RX  <test> OK\n", p.console.toPlainText())
        self.assertEqual(self.console_highlights(), [
            ("OK", "#45f58b"), ("PASS", "#45f58b"), ('"ok": false', "#ff6868"), ("FAIL", "#ff6868")
        ])
        self.assertEqual(c.tabs.tabText(c.CONSOLE), "Console (!)")
        self.assertIn("#ff6868", c.latest.styleSheet())
        p.clear_console()
        p.append_record("EVENT", '{"ok":true, "ffc_calibration_ok":false, "dsi_error":-1}')
        p.append_received("ERR timeout read_failed No reply\nok\n")
        self.assertEqual(self.console_highlights(), [
            ('"ok":true', "#45f58b"), ('"ffc_calibration_ok":false', "#ff6868"), ('"dsi_error":-1', "#ff6868"),
            ("ERR", "#ff6868"), ("timeout", "#ff6868"), ("read_failed", "#ff6868"),
            ("No reply", "#ff6868"), ("ok", "#45f58b")
        ])
        self.assertIn("#45f58b", c.latest.styleSheet())

    def test_preview_warns_about_errors_beyond_the_visible_console_excerpt(self):
        p = self.page
        c = p.console_widget
        c.tabs.setCurrentIndex(c.VIDEO)
        p.append_record("RX", json.dumps({"ok": True, "detail": "x" * 600, "dsi_error": -1}))
        self.assertEqual(len(c.latest.text()), 512)
        self.assertNotIn("dsi_error", c.latest.text())
        self.assertIn('"dsi_error": -1', p.console.toPlainText())
        self.assertIn("#ff6868", c.latest.styleSheet())
        self.assertEqual(c.tabs.tabText(c.CONSOLE), "Console (!)")

    def test_fragmented_echo_crlf_utf8_and_plain_text(self):
        p = self.page
        self.connect()
        p.clear_console()
        for data in (b"[CDC ", b"Echo] HEL", b"LO\r", b"\nQQ\n", b"<tag>\r\n"):
            p.port.feed(data)
        text = p.console.toPlainText()
        self.assertIn("RX  [CDC Echo] HELLO\n", text)
        self.assertIn("RX  QQ\n", text)
        self.assertIn("RX  <tag>\n", text)
        self.assertEqual(text.count("RX  "), 3)
        p.clear_console()
        data = "測試".encode()
        for byte in data:
            p.port.feed(bytes([byte]))
        self.assertIn("RX  測試", p.console.toPlainText())
        self.assertNotIn("\ufffd", p.console.toPlainText())
        p.message_edit.setText("next")
        p.send_message()
        self.assertIn("測試\n", p.console.toPlainText())

    def test_open_failure_and_unplug_reset_controls(self):
        p = self.page
        p.port.allow_open = False
        p.toggle_connection()
        self.assertFalse(p.port.isOpen())
        self.assertIn("Cannot open COM7", p.status_label.text())
        self.assertFalse(p.send_btn.isEnabled())
        p.port.allow_open = True
        self.connect()
        p.port.error_text = "Device disconnected"
        p.port.errorOccurred.emit(int(QSerialPort.ResourceError))
        self.assertFalse(p.port.isOpen())
        self.assertFalse(p.send_btn.isEnabled())
        self.assertTrue(p.refresh_btn.isEnabled())
        self.assertIn("Device disconnected", p.status_label.text())

    def test_refresh_preserves_port_and_no_ports_disables_connect(self):
        p = self.page
        with patch.object(terminal.QSerialPortInfo, "availablePorts", return_value=[PortInfo("COM2"), PortInfo()]):
            p.refresh_ports()
            self.assertEqual(p.port_combo.currentData(), "COM7")
        with patch.object(terminal.QSerialPortInfo, "availablePorts", return_value=[]):
            p.refresh_ports()
            self.assertFalse(p.connect_btn.isEnabled())
            self.assertIn("No COM ports", p.status_label.text())

    def test_port_list_automatically_tracks_hotplug_and_preserves_selection(self):
        p = self.page
        self.assertTrue(p.port_refresh_timer.isActive())
        self.assertEqual(p.port_refresh_timer.interval(), 1000)
        p.port_refresh_timer.setInterval(10)
        refreshed = QSignalSpy(p.port_refresh_timer.timeout)
        with patch.object(terminal.QSerialPortInfo, "availablePorts") as ports:
            ports.return_value = [PortInfo("COM2"), PortInfo()]
            self.assertTrue(refreshed.wait(2000))
            self.assertEqual(p.port_combo.count(), 2)
            self.assertEqual(p.port_combo.currentData(), "COM7")
            ports.return_value = [PortInfo("COM2")]
            self.assertTrue(refreshed.wait(2000))
            self.assertEqual(p.port_combo.currentData(), "COM2")
            ports.return_value = []
            self.assertTrue(refreshed.wait(2000))
            self.assertEqual(p.port_combo.count(), 0)
            self.assertFalse(p.connect_btn.isEnabled())
            ports.return_value = [PortInfo()]
            self.assertTrue(refreshed.wait(2000))
            self.assertEqual(p.port_combo.currentData(), "COM7")
            self.assertTrue(p.connect_btn.isEnabled())
            self.assertNotIn("No COM ports", p.status_label.text())
        p.shutdown()
        self.assertFalse(p.port_refresh_timer.isActive())

    def test_automatic_port_refresh_avoids_rebuilding_unchanged_or_connected_list(self):
        p = self.page
        changes = []
        p.port_combo.currentIndexChanged.connect(changes.append)
        with patch.object(p.port_combo, "clear", wraps=p.port_combo.clear) as clear:
            p.port_refresh_timer.timeout.emit()
            clear.assert_not_called()
        self.assertEqual(changes, [])
        self.connect()
        with patch.object(terminal.QSerialPortInfo, "availablePorts", return_value=[]):
            p.port_refresh_timer.timeout.emit()
        self.assertEqual(p.port_combo.currentData(), "COM7")
        self.assertTrue(p.port.isOpen())

    def test_nuc_pair_file_selection_size_checks_on_legacy_device(self):
        p = self.page
        panel = p.file_transfer
        panel.type_combo.setCurrentIndex(panel.type_combo.findData("nuc_kb_x8"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "point1_K_q7.bin"
            path.write_bytes(bytes(640 * 480 * 2))
            with patch("thermal_toolkit.features.serial_terminal.file_transfer.QFileDialog.getOpenFileName",
                       return_value=(str(path), "Binary Tables (*.bin)")):
                panel.browse_btn.click()
            self.assertEqual(panel.file_edit.text(), path.name)
            self.assertEqual(panel.file_edit.toolTip(), str(path))
            self.assertFalse(panel.size_valid)
            b_path = Path(directory) / "point1_B_x8.bin"
            b_path.write_bytes(bytes(640 * 480 * 2))
            with patch("thermal_toolkit.features.serial_terminal.file_transfer.QFileDialog.getOpenFileName",
                       return_value=(str(b_path), "Binary Tables (*.bin)")):
                panel.b_browse.click()
            self.assertTrue(panel.size_valid)
            self.assertEqual(panel.b_file.text(), b_path.name)
            self.assertEqual(panel.size_label.text().count("614,400 bytes"), 2)
            self.connect()
            panel.send_btn.click()
            self.assertFalse(panel.send_btn.isEnabled())
            self.assertEqual(panel.progress.value(), 0)
            self.assertEqual(p.port.writes, [b"@1 HELLO\r\n"])
            self.assertEqual(path.stat().st_size, 614400)
            b_path.write_bytes(bytes(640 * 512 * 2))
            panel.refresh_validation()
            self.assertFalse(panel.size_valid)
            self.assertIn("614,400", panel.validation_label.text())
            panel.type_combo.setCurrentIndex(panel.type_combo.findData("dpc"))
            self.assertFalse(panel.size_valid)
            dpc_path = Path(directory) / "dpc_table.bin"
            dpc_path.write_bytes(bytes(16384))
            panel.select_file(dpc_path)
            self.assertTrue(panel.size_valid)
            with patch("thermal_toolkit.features.serial_terminal.file_transfer.QFileDialog.getOpenFileName",
                       return_value=("", "")):
                panel.browse_btn.click()
            self.assertEqual(panel.selected_path, dpc_path)

    def test_table_invalid_extension_empty_and_missing_file(self):
        panel = self.page.file_transfer
        panel.type_combo.setCurrentIndex(panel.type_combo.findData("dpc"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "table.txt"
            path.write_bytes(bytes(16384))
            panel.select_file(str(path))
            self.assertFalse(panel.size_valid)
            self.assertIn(".bin", panel.validation_label.text())
            path = Path(directory) / "table.BIN"
            path.write_bytes(b"")
            panel.select_file(str(path))
            self.assertFalse(panel.size_valid)
            self.assertIn("Size mismatch", panel.validation_label.text())
            path.write_bytes(bytes(16384))
            panel.refresh_validation()
            self.assertTrue(panel.size_valid)
            path.unlink()
            panel.refresh_validation()
            self.assertFalse(panel.size_valid)
            self.assertIn("not found", panel.validation_label.text())

    def test_terminal_bpr_settings_are_saved_independently_of_offline_settings(self):
        from thermal_toolkit.core.settings import load_toolkit_settings
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from thermal_toolkit.ui.settings_dialog import ToolkitSettingsDialog

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "toolkit_settings.json"
            legacy = {"dc_sigma": 6.0, "response_percent": 7.0, "netd_sigma": 8.0, "window": 9}
            path.write_text(json.dumps({"bad_pixel_calibration": legacy}), encoding="utf-8")
            with patch("thermal_toolkit.core.settings.toolkit_settings_path", return_value=path), patch.object(
                ThermalRawToolkit, "refresh_camera_devices"
            ):
                window = ThermalRawToolkit()
                try:
                    window.camera_refresh_timer.stop()
                    page = window.serial_terminal
                    self.connect_calibration(page)
                    dialog = page.bpr_dialog
                    page.device.action_buttons["BPR"].click()
                    section = dialog.parameters
                    fields = section.fields
                    self.assertIs(section.parentWidget(), dialog)
                    self.assertFalse(section.findChildren(QPushButton))
                    self.assertTrue(all(field.isVisible() for field in fields.values()))
                    migrated = dict(temperature_a=25.0, temperature_b=50.0, average_frames=32,
                                    dead_dn=25, saturated_dn=4070, response_low_percent=70.,
                                    response_high_percent=140., noise_factor=4.5)
                    self.assertEqual({key: field.value() for key, field in fields.items()}, migrated)
                    offline = ToolkitSettingsDialog(window.app_settings, window)
                    fields["dead_dn"].setValue(4070)
                    dialog.capture_button.click()
                    self.assertIn("greater than the dead", section.status.text())
                    self.assertEqual(dialog.phase, "confirm")
                    self.assertNotIn("terminal_bpr_calibration", json.loads(path.read_text(encoding="utf-8")))
                    fields["dead_dn"].setValue(26)
                    fields["noise_factor"].setValue(4.25)
                    fields["average_frames"].setValue(24)
                    fields["temperature_a"].setValue(31.25)
                    fields["temperature_b"].setValue(31.25)
                    dialog.capture_button.click()
                    self.assertIn("High must be greater", section.status.text())
                    self.assertEqual(dialog.phase, "confirm")
                    self.assertNotIn("terminal_bpr_calibration", json.loads(path.read_text(encoding="utf-8")))
                    fields["temperature_b"].setValue(55.5)
                    dialog.capture_button.click()
                    self.assertEqual(dialog.phase, "low")

                    saved = load_toolkit_settings()
                    terminal_params = dict(migrated, **legacy, dead_dn=26, noise_factor=4.25, average_frames=24,
                                           temperature_a=31.25, temperature_b=55.5)
                    self.assertEqual(saved["bad_pixel_calibration"], legacy)
                    self.assertEqual(saved["terminal_bpr_calibration"], terminal_params)

                    stale_settings = offline.current_settings()
                    stale_settings["bad_pixel_calibration"]["dc_sigma"] = 9.0
                    window.apply_toolkit_settings(stale_settings, announce=False)
                    saved = load_toolkit_settings()
                    self.assertEqual(saved["bad_pixel_calibration"]["dc_sigma"], 9.0)
                    self.assertEqual(saved["terminal_bpr_calibration"], terminal_params)
                    dialog.reject()
                    dialog.open_calibration((640, 480, 12))
                    self.assertEqual(dialog.parameters.saved, terminal_params)
                    self.assertEqual({key: field.value() for key, field in fields.items()},
                                     {key: terminal_params[key] for key in fields})
                    fields["dead_dn"].setValue(4070)
                    dialog.cancel_button.click()
                    self.assertFalse(dialog.isVisible())
                    self.assertEqual(load_toolkit_settings()["terminal_bpr_calibration"], terminal_params)
                    dialog.open_calibration((640, 480, 12))
                    fields["noise_factor"].setValue(5.)
                    fields["temperature_b"].setValue(57.5)
                    dialog.cancel_button.click()
                    dialog.open_calibration((640, 480, 12))
                    self.assertEqual(fields["noise_factor"].value(), 5.)
                    self.assertEqual(fields["temperature_b"].value(), 57.5)
                    self.assertEqual(load_toolkit_settings()["terminal_bpr_calibration"],
                                     dict(terminal_params, noise_factor=5., temperature_b=57.5))
                    dialog.default_button.click()
                    self.assertEqual(fields["temperature_a"].value(), 25.0)
                    self.assertEqual(fields["temperature_b"].value(), 50.0)
                    dialog.cancel_button.click()
                finally:
                    window.close()

    def test_terminal_nuc_parameters_restore_and_save_like_bpr(self):
        from thermal_toolkit.core.settings import load_toolkit_settings
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        from thermal_toolkit.ui.settings_dialog import ToolkitSettingsDialog

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "toolkit_settings.json"
            path.write_text(json.dumps({"log_font_size": 19}), encoding="utf-8")
            with patch("thermal_toolkit.core.settings.toolkit_settings_path", return_value=path), patch.object(
                ThermalRawToolkit, "refresh_camera_devices"
            ):
                window = ThermalRawToolkit()
                try:
                    window.camera_refresh_timer.stop()
                    terminal_page = window.serial_terminal
                    self.connect_calibration(terminal_page)
                    dialog = terminal_page.nuc_dialog
                    terminal_page.device.action_buttons["NUC"].click()
                    section = dialog.parameters
                    field = section.fields["average_frames"]
                    self.assertIs(section.parentWidget(), dialog)
                    self.assertIs(type(section), type(terminal_page.bpr_dialog.parameters))
                    self.assertFalse(section.findChildren(QPushButton))
                    self.assertTrue(field.isVisible())
                    self.assertEqual((field.minimum(), field.value(), field.maximum()), (1, 32, 64))

                    general_settings = ToolkitSettingsDialog(window.app_settings, window)
                    field.lineEdit().setText("7")
                    self.assertNotIn("terminal_nuc_calibration", json.loads(path.read_text(encoding="utf-8")))
                    dialog.start.click()
                    self.assertEqual(dialog._frame_count, 7)
                    self.assertEqual(terminal_page.port.writes[-1], b"@5 EXEC nuc START\r\n")
                    self.assertEqual(load_toolkit_settings()["terminal_nuc_calibration"], {"average_frames": 7})

                    window.apply_toolkit_settings(general_settings.current_settings(), announce=False)
                    self.assertEqual(load_toolkit_settings()["terminal_nuc_calibration"], {"average_frames": 7})
                    self.assertEqual(field.value(), 7)
                    denied = json.dumps({"ok": False, "error": "NUC_LIVEVIEW_REQUIRED"}).encode()
                    terminal_page.port.feed(encode_frame(RESPONSE, dialog.request_id, 0, 0, denied))

                    field.setValue(9)
                    with patch("thermal_toolkit.ui.settings.save_toolkit_settings", side_effect=OSError("Write failed")):
                        dialog.start.click()
                    self.assertIn("Could not save NUC parameters", section.status.text())
                    self.assertEqual(dialog._frame_count, 9)
                    terminal_page.port.feed(encode_frame(RESPONSE, dialog.request_id, 0, 0, denied))
                    self.assertEqual(load_toolkit_settings()["terminal_nuc_calibration"], {"average_frames": 7})
                    field.lineEdit().setText("11")
                    dialog.cancel.click()
                    self.assertFalse(dialog.isVisible())
                    dialog.open_calibration()
                    self.assertEqual(field.value(), 11)
                    self.assertEqual(load_toolkit_settings()["terminal_nuc_calibration"], {"average_frames": 11})
                finally:
                    window.close()

    def test_appearance_applies_saved_log_size_to_console_and_existing_text(self):
        from thermal_toolkit.ui.main_window import ThermalRawToolkit

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "toolkit_settings.json"
            path.write_text('{"log_font_size": 19}', encoding="utf-8")
            with patch("thermal_toolkit.core.settings.toolkit_settings_path", return_value=path), patch.object(
                ThermalRawToolkit, "refresh_camera_devices"
            ):
                window = ThermalRawToolkit()
                try:
                    window.camera_refresh_timer.stop()
                    window.show()
                    panel = window.serial_terminal.console_widget
                    window.serial_terminal.append_record("RX", "OK")
                    document = panel.console.document()
                    self.assertEqual(document.defaultFont().pixelSize(), 19)
                    history = panel.console.toPlainText()
                    window.show_toolkit_settings()
                    dialog = window.settings_dialog
                    dialog.log_font_spin.setValue(24)
                    dialog.apply_button.click()
                    self.app.processEvents()
                    self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["log_font_size"], 24)
                    for widget in (window.log, window.bpr_coordinate_info, panel.console, panel.latest):
                        self.assertEqual(widget.font().pixelSize(), 24)
                    self.assertEqual(document.defaultFont().pixelSize(), 24)
                    self.assertEqual(panel.console.toPlainText(), history)
                    self.assertEqual(document.begin().layout().formats()[0].format.foreground().color().name(), "#45f58b")
                finally:
                    window.close()

    def test_window_navigation_and_close_release_port(self):
        from thermal_toolkit.ui.main_window import ThermalRawToolkit
        with patch.object(ThermalRawToolkit, "refresh_camera_devices"):
            window = ThermalRawToolkit()
        try:
            window.camera_refresh_timer.stop()
            self.assertEqual(window.category_badge.text(), "Serial Terminal")
            self.assertTrue(window.function_title.isHidden())
            self.assertIs(window.stack.currentWidget(), window.serial_terminal)
            self.assertFalse(window.serial_terminal.port.isOpen())
            self.assertEqual(window.stack.count(), len(window.FUNCTIONS))
            self.assertEqual(len(window.PREVIEW_LAYOUTS), len(window.FUNCTIONS))
            self.assertEqual(len(window.FUNCTION_DESCRIPTIONS), len(window.FUNCTIONS))
            for index in range(len(window.FUNCTIONS)):
                window.change_page(index)
                self.assertEqual(window.stack.currentIndex(), index)
            menu = window.navigation_menu
            self.assertEqual([action.text() for action in menu.actions()],
                             ["Calibration", "Analyzer", "Image", "UVC", "Serial Terminal"])
            serial_action = menu.actions()[-1]
            self.assertIsNone(serial_action.menu())
            self.assertFalse(serial_action.isChecked())
            menu.popup(window.category_badge.mapToGlobal(window.category_badge.rect().bottomLeft()))
            QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(serial_action).center())
            self.assertTrue(serial_action.isChecked())
            self.assertIs(window.stack.currentWidget(), window.serial_terminal)
            self.assertEqual(window.category_badge.text(), "Serial Terminal")
            self.assertTrue(window.function_title.isHidden())
            self.assertEqual(window.preview_content_stack.currentWidget(), window.serial_terminal.console_widget)
            self.assertEqual(window.main_splitter.orientation(), Qt.Horizontal)
            self.assertTrue(window.run_btn.isHidden())
            self.assertTrue(window.save_current_btn.isHidden())
            self.assertFalse(window.info_area.isHidden())
            self.assertEqual(window.right_splitter.indexOf(window.info_area), 1)
            window.serial_terminal.toggle_connection()
            with tempfile.TemporaryDirectory() as directory:
                window.serial_terminal.result_saved.emit(directory)
                self.assertEqual(window.last_output_dir, directory)
                self.assertTrue(window.open_result_btn.isEnabled())
            window.change_page(window.FUNCTIONS.index("Image Algorithm Compare"))
            self.assertFalse(serial_action.isChecked())
            self.assertEqual(window.category_badge.text(), "Image")
            self.assertFalse(window.function_title.isHidden())
            self.assertEqual(window.function_title.text(), "Image Algorithm Compare")
            self.assertTrue(window.serial_terminal.port.isOpen())
            self.assertEqual(window.preview_content_stack.currentIndex(), 0)
            self.assertEqual(window.main_splitter.orientation(), Qt.Horizontal)
            self.assertFalse(window.info_area.isHidden())
            self.assertIn("Select a RAW file", window.function_description.text())
            window.close()
            self.assertFalse(window.serial_terminal.port.isOpen())
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
