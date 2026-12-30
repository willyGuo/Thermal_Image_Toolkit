"""Offscreen Serial Terminal + UVC integration, using a fake camera and COM port."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtTest import QTest
from thermal_toolkit.core.opencv import cv2
from thermal_toolkit.core.qt import QApplication, QLabel, QPushButton, QRect, Qt
from thermal_toolkit.features.serial_terminal import page as terminal
from thermal_toolkit.features.serial_terminal.protocol import RESPONSE, encode_frame
from thermal_toolkit.ui.main_window import ThermalRawToolkit
from test_multi_uvc import FakeCapture
from test_serial_terminal import FakePort, PortInfo


class SerialUvcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.devices = [dict(index=i, name="UVC", device_id=f"id{i}") for i in range(2)]
        for mock in (
            patch("thermal_toolkit.ui.camera_controls.enumerate_camera_devices", return_value=self.devices),
            patch("thermal_toolkit.features.single_uvc.page.UvcCaptureThread", FakeCapture),
            patch.object(terminal.QSerialPortInfo, "availablePorts", return_value=[PortInfo()]),
            patch.object(terminal, "QSerialPort", FakePort),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.w = w = ThermalRawToolkit()
        w.camera_refresh_timer.stop()
        w.output_root.setText(root.name)
        w.app_settings["camera_mirror"]["camera_a"] = False
        self.page = w.serial_terminal
        self.panel = w.serial_uvc
        w.show()
        self.app.processEvents()

    def tearDown(self):
        self.w.close()
        self.app.processEvents()

    def send(self, value, *, analyze=True):
        if analyze:
            self.w.viewer_uvc_last_analysis_time = 0.0
        self.w.viewer_uvc_worker.consumer(np.full((60, 80), value, np.uint8))
        self.app.processEvents()

    def start(self):
        self.panel.start_stop.click()
        self.assertEqual(self.panel.tabs.currentIndex(), self.panel.VIDEO)
        self.assertFalse(self.panel.capture.isEnabled())
        self.send(53)
        self.assertTrue(self.panel.preview.isVisible())
        return self.w.viewer_uvc_worker

    def detach(self):
        QTest.mouseDClick(self.panel.preview, Qt.LeftButton)
        self.app.processEvents()
        self.assertEqual(self.panel.tabs.currentIndex(), self.panel.CONSOLE)
        window = self.w.uvc_video_windows["Single UVC Statistic"]
        self.assertTrue(window.isVisible())
        self.assertTrue(self.panel.stats.isVisible())
        self.assertEqual(window.findChildren(QLabel), [window.image_label])
        self.assertEqual(window.image_label.geometry(), window.contentsRect())
        return window

    def test_console_sends_receives_and_tracks_full_frame_statistics_on_both_tabs(self):
        w, p, c = self.w, self.page, self.panel
        self.assertEqual(c.tabs.currentIndex(), c.CONSOLE)
        self.assertIsNone(w.viewer_uvc_worker)
        p.toggle_connection()
        camera = self.start()
        p.message_edit.setText("hello")
        p.send_btn.click()
        self.assertEqual(p.port.writes[-1], b"hello\r\n")
        p.port.feed(b"hel")
        p.port.feed(b"lo\r\n")
        self.assertIn("RX  hello", c.latest.text())
        self.assertTrue(c.latest.isVisible())
        self.assertTrue(c.stats.isVisible())
        self.assertEqual(c.stats.labels["mean"].text(), "53.000")
        self.assertEqual(c.stats.labels["std"].text(), "0.000")
        self.assertTrue(c.stats.details.isHidden())
        c.stats.more.click()
        self.assertTrue(c.stats.details.isVisible())
        self.assertEqual(len(c.stats.labels), 17)
        for key, label in c.stats.labels.items():
            self.assertEqual(label.text(), w.viewer_uvc_stat_values[key].text())
        c.stats.more.click()
        p.append_record("ERROR", "example")
        self.assertIn("!", c.tabs.tabText(c.CONSOLE))
        c.tabs.setCurrentIndex(c.CONSOLE)
        self.assertIn("RX  hello", p.console.toPlainText())
        self.assertEqual(c.tabs.tabText(c.CONSOLE), "Console")
        self.assertTrue(c.stats.isVisible())
        self.send(99)
        self.assertEqual(c.stats.labels["p99"].text(), "99.000")
        self.assertTrue(c.capture.isEnabled())
        c.tabs.setCurrentIndex(c.VIDEO)
        self.assertEqual(c.preview._pixmap.toImage().pixelColor(40, 45).red(), 99)
        self.assertIs(w.viewer_uvc_worker, camera)
        self.assertTrue(p.port.isOpen())
        self.assertTrue(w.info_area.isHidden())
        w.serial_log_btn.click()
        self.assertTrue(w.info_area.isVisible())
        c.start_stop.click()
        self.assertIsNone(c.preview._pixmap)
        self.assertEqual(c.stats.labels["mean"].text(), "--")
        self.assertTrue(p.port.isOpen())

    def test_camera_and_popup_use_the_single_uvc_fonts(self):
        camera = self.panel.camera
        reference = self.w.viewer_uvc_camera_combo
        for combo in (camera, reference):
            combo.ensurePolished()
            combo.view().ensurePolished()
        for size in (10, 28):
            with self.subTest(console_size=size):
                self.w.update_log_font_size(size)
                self.assertEqual(camera.font(), reference.font())
                self.assertEqual(camera.view().font(), reference.view().font())

    def points_reply(self, request, **fields):
        data = json.dumps(dict(ok=True, **fields)).encode()
        self.page.port.feed(encode_frame(RESPONSE, request, 0, 0, data))

    def connect_points(self, supported=True):
        self.page.connect_btn.click()
        self.points_reply(1, protocol=1, raw_ack=True, device="NT533", link_session=5,
                          width=640, height=480, raw_points=supported)
        self.points_reply(2, settings=[])
        self.points_reply(3, liveview=True, liveview_mirror=0, test_pattern=0, output_route_active=2)
        self.points_reply(4, commands=[])
        self.points_data = dict(counts_per_dn=8, min=dict(x=75, y=311, value=17202),
                                max=dict(x=448, y=120, value=22884), center=dict(x=320, y=240, value=19283))
        return self.panel.raw_points

    def test_point_read_needs_no_uvc_and_keeps_dn_precision(self):
        bar = self.connect_points()
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.status.text(), "")
        self.assertFalse(bar.timer.isActive())
        self.assertIsNone(self.w.viewer_uvc_worker)
        bar.read.click()
        self.assertEqual(self.page.port.writes[-1], b"@5 GET raw points\r\n")
        self.points_reply(5, **self.points_data)
        self.assertEqual(bar.status.text(), "")
        self.assertEqual(bar.values["center"].text(), "2410.375")
        self.assertEqual(bar.coordinates["min"].text(), "(75, 311)")
        self.assertEqual(bar.values["max"].text(), "2860.500")
        self.assertIn('"counts_per_dn": 8', self.page.console.toPlainText())
        self.page.message_edit.setText("GET raw points")
        self.page.send_btn.click()
        self.points_reply(6, **dict(self.points_data, counts_per_dn=1))
        self.assertEqual(bar.values["center"].text(), "19283.000")
        self.assertEqual(bar.rate.font(), self.w.viewer_uvc_camera_combo.font())
        self.assertEqual(bar.rate.view().font(), self.w.viewer_uvc_camera_combo.view().font())

    def test_points_live_is_quiet_bounded_and_holds_the_last_sample_on_pause(self):
        bar = self.connect_points()
        self.assertEqual(bar.timer.interval(), 200)
        for index, period in enumerate((1000, 200, 100)):
            bar.rate.setCurrentIndex(index)
            self.assertEqual(bar.timer.interval(), period)
        history = self.page.console.toPlainText()
        bar.live.click()
        self.assertTrue(bar.timer.isActive())
        self.assertEqual(bar.status.text(), "")
        self.assertFalse(self.page.device.control_pending)
        bar.timer.timeout.emit()
        self.assertEqual(list(self.page._pending), [5])
        with patch.object(self.page, "_sync_control_pending") as refresh:
            self.points_reply(5, **self.points_data)
            refresh.assert_not_called()
        last = dict(bar.points)
        self.assertEqual(last["center"], (320, 240, 2410.375))
        self.assertEqual(bar.status.text(), "")
        bar.timer.timeout.emit()
        self.assertEqual(bar.live.text(), "Pause")
        bar.live.click()
        self.assertEqual(bar.live.text(), "Live")
        self.assertEqual(bar.status.text(), "")
        self.assertEqual(bar.points, last)
        self.points_reply(6, **dict(self.points_data, counts_per_dn=1))
        self.assertEqual(bar.points, last)
        self.assertEqual(bar.values["center"].text(), "2410.375")
        self.assertFalse(bar.timer.isActive())
        bar.timer.timeout.emit()
        self.assertFalse(self.page._pending)
        self.assertEqual(self.page.console.toPlainText(), history)
        bar.live.click()
        self.points_reply(bar.request_id, **dict(self.points_data, counts_per_dn=1))
        self.assertEqual(bar.values["center"].text(), "19283.000")
        self.page.disconnect_port()
        self.assertFalse(bar.timer.isActive())
        self.assertFalse(bar.points)
        self.assertTrue(bar.isHidden())
        self.assertFalse(self.page._pending)

    def test_paused_markers_survive_new_frames_and_clear_on_both_previews(self):
        bar = self.connect_points()
        self.start()
        self.panel.show_fps.setChecked(False)
        self.assertTrue(bar.show_dn.isChecked())
        self.w.viewer_uvc_worker.consumer(np.full((480, 640), 40, np.uint8))
        self.app.processEvents()
        bar.live.click()
        self.points_reply(bar.request_id, **self.points_data)
        bar.live.click()
        frame = np.full((480, 640), 140, np.uint8)
        self.w.viewer_uvc_worker.consumer(frame)
        self.app.processEvents()
        self.assertTrue(self.panel.markers.isVisible())
        self.assertEqual(bar.coordinates["max"].text(), "(448, 120)")
        self.assertEqual(bar.values["max"].text(), "2860.500")
        np.testing.assert_array_equal(self.w.uvc_viewer_display_frame(), frame)
        window = self.detach()
        self.assertTrue(window.raw_markers.isVisible())
        history = self.page.console.toPlainText()
        writes = list(self.page.port.writes)
        bar.clear_btn.click()
        self.assertTrue(self.panel.markers.isHidden())
        self.assertTrue(window.raw_markers.isHidden())
        self.assertEqual(bar.status.text(), "")
        self.assertFalse(bar.points)
        self.assertEqual(bar.values["max"].text(), "--")
        self.assertEqual(bar.coordinates["max"].text(), "")
        self.assertTrue(bar.show_dn.isChecked())
        self.assertEqual(self.page.port.writes, writes)
        self.assertEqual(self.page.console.toPlainText(), history)
        self.assertIsNotNone(self.w.viewer_uvc_worker)
        bar.read.click()
        self.points_reply(bar.request_id, **self.points_data)
        self.assertTrue(window.raw_markers.isVisible())
        bar.clear_btn.click()
        self.assertTrue(window.raw_markers.isHidden())
        window.close()

    def test_clear_during_live_or_read_ignores_late_packets_and_allows_a_new_read(self):
        bar = self.connect_points()
        bar.live.click()
        self.points_reply(bar.request_id, **self.points_data)
        bar.timer.timeout.emit()
        late_live = bar.request_id
        bar.clear_btn.click()
        self.assertFalse(bar.live.isChecked())
        self.assertFalse(bar.timer.isActive())
        self.assertFalse(bar.points)
        bar.read.click()
        late_read = bar.request_id
        self.assertIsNotNone(late_read)
        bar.clear_btn.click()
        self.points_reply(late_live, **self.points_data)
        self.assertFalse(bar.points)
        bar.read.click()
        current = bar.request_id
        self.assertIsNotNone(current)
        self.points_reply(current, **self.points_data)
        self.points_reply(late_read, **dict(self.points_data, counts_per_dn=1))
        bar.set_blocked(True)
        bar.set_blocked(False)
        self.assertEqual(bar.values["center"].text(), "2410.375")
        self.assertEqual(bar.status.text(), "")
        self.assertFalse(self.page._pending)

    def test_points_reject_stale_invalid_and_calibration_values(self):
        bar = self.connect_points()
        bar.live.click()
        self.points_reply(5, **self.points_data)
        for bad in (dict(counts_per_dn=0), dict(counts_per_dn=True), dict(min=dict(x=640, y=2, value=0)),
                    dict(max=dict(x=0, y=1, value=65536)), dict(center=dict(x=319, y=239, value=20000))):
            bar.timer.timeout.emit()
            self.points_reply(bar.request_id, **dict(self.points_data, **bad))
            self.assertFalse(bar.points)
            self.assertEqual(bar.values["min"].text(), "--")
        bar.timer.timeout.emit()
        self.page.port.feed(encode_frame(RESPONSE, bar.request_id, 0, 0,
                                         b'{"ok":false,"error":"CALIBRATION_BUSY"}'))
        self.assertFalse(bar.points)
        self.assertEqual(bar.status.text(), "Calibration busy")
        self.assertEqual(bar.status.palette().color(bar.status.foregroundRole()).name(), "#ff6868")
        bar.timer.timeout.emit()
        request = bar.request_id
        text, sent, quiet = self.page._pending[request]
        self.page._pending[request] = (text, sent - 3, quiet)
        self.page._check_timeouts()
        self.assertEqual(bar.status.text(), "No reply")
        self.points_reply(request, **self.points_data)
        self.assertFalse(bar.points)
        self.page.device.set_capture_active(True)
        self.page._sync_control_pending()
        bar.timer.timeout.emit()
        self.assertFalse(self.page._pending)
        self.page.device.set_capture_active(False)
        self.page._sync_control_pending()
        bar.timer.timeout.emit()
        self.points_reply(bar.request_id, **self.points_data)
        self.assertTrue(bar.points)
        self.assertEqual(bar.status.text(), "")
        self.w.change_page(self.w.FUNCTIONS.index("Single Image Statistics"))
        self.assertFalse(bar.timer.isActive())
        self.assertFalse(bar.points)

    def test_legacy_hello_does_not_start_points(self):
        bar = self.connect_points(False)
        for widget in (bar.divider, bar.label, bar.rate, bar.read, bar.live, bar):
            self.assertTrue(widget.isHidden())
        self.assertFalse(bar.timer.isActive())
        self.assertFalse(self.page._pending)

    def test_raw_points_follow_cint_and_use_the_sensor_group_style(self):
        panel = self.connect_points()
        device = self.page.device
        self.assertTrue(panel.divider.isVisible())
        self.assertFalse(device.sensor_divider.isVisible())
        device.set_sensor_commands([
            "GET sensor gsk", "SET sensor gsk <0x0000-0x03FF>",
            "GET sensor cint", "SET sensor cint <0x0000-0x0005>",
        ])
        self.w.main_splitter.setSizes([540, 900])
        cint = device.sensor_rows["cint"]
        cint.input.setText("0005")
        panel.rate.setCurrentIndex(2)
        panel.read.click()
        self.points_reply(panel.request_id, **self.points_data)
        self.app.processEvents()
        self.assertTrue(device.sensor_divider.isVisible())
        self.assertLess(device.sensor_divider.y(), device.sensor_rows["gsk"].input.y())
        self.assertLess(cint.write.geometry().bottom(), panel.divider.y())
        self.assertLess(panel.divider.y(), panel.label.y())
        self.assertLess(panel.read.geometry().bottom(), panel.y())
        self.assertEqual(panel.divider.size(), device.sensor_divider.size())
        self.assertEqual(panel.divider.styleSheet(), device.sensor_divider.styleSheet())
        self.assertFalse(panel.styleSheet())
        self.assertEqual(panel.values["center"].font(), device.sensor_temperature.font())
        self.assertEqual(panel.label.text(), "DN Points")
        self.assertGreaterEqual(panel.label.width(), panel.label.sizeHint().width())
        self.assertEqual(panel.rate.currentText(), "10 Hz")
        for field, reference in ((panel.label, cint.label), (panel.rate, cint.input),
                                 (panel.read, cint.read), (panel.live, cint.write)):
            self.assertEqual(field.x(), reference.x())
            self.assertEqual(field.width(), reference.width())
            self.assertEqual(field.geometry().center().y(), panel.read.geometry().center().y())
        self.assertLess(panel.rate.geometry().right(), panel.read.x())

    def test_sensor_group_keeps_live_points_running_and_remembers_device_support(self):
        section = self.page.device.sensors_section
        section.set_expanded(False)
        panel = self.connect_points()
        self.assertIs(panel.parentWidget(), section)
        self.assertFalse(self.panel.isAncestorOf(panel))
        self.assertTrue(panel.isHidden())
        self.assertTrue(panel.rate.isHidden())
        section.set_expanded(True)
        self.assertTrue(panel.isVisible())
        self.assertTrue(panel.rate.isVisible())
        panel.live.click()
        self.points_reply(panel.request_id, **self.points_data)
        section.set_expanded(False)
        self.assertTrue(panel.timer.isActive())
        panel.timer.timeout.emit()
        self.assertIsNotNone(panel.request_id)
        self.points_reply(panel.request_id, **self.points_data)
        self.assertEqual(panel.values["center"].text(), "2410.375")
        self.page.disconnect_port()
        section.set_expanded(True)
        self.assertFalse(panel.timer.isActive())
        self.assertTrue(panel.isHidden())
        self.assertTrue(panel.rate.isHidden())

    def test_show_dn_toggles_inline_and_detached_labels_without_another_read(self):
        panel = self.connect_points()
        self.start()
        self.panel.show_fps.setChecked(False)
        frame = np.full((480, 640), 80, np.uint8)
        self.w.viewer_uvc_worker.consumer(frame)
        panel.read.click()
        self.points_reply(panel.request_id, **self.points_data)
        self.app.processEvents()
        self.assertTrue(panel.show_dn.isChecked())
        writes = list(self.page.port.writes)

        def check_overlay(label):
            self.app.processEvents()
            baseline = label.grab().toImage()
            panel.show_dn.click()
            self.assertNotEqual(label.grab().toImage(), baseline)
            panel.show_dn.click()
            self.assertEqual(label.grab().toImage(), baseline)

        check_overlay(self.panel.preview)
        check_overlay(self.detach().image_label)
        self.assertEqual(self.page.port.writes, writes)
        np.testing.assert_array_equal(self.w.uvc_viewer_display_frame(), frame)
        panel.show_dn.click()
        panel.clear_btn.click()
        self.assertFalse(panel.show_dn.isChecked())

    def test_point_labels_avoid_edges_and_coincident_markers(self):
        area = QRect(18, 30, 320, 240)
        for x, y in ((18, 30), (337, 30), (18, 269), (337, 269), (178, 150)):
            occupied = [QRect(x - 16, y - 16, 33, 33)]
            for _ in range(3):
                box = self.panel.markers._label_rect(area, x, y, 120, 30, occupied)
                self.assertIsNotNone(box)
                self.assertTrue(area.contains(box))
                self.assertFalse(any(box.intersects(other) for other in occupied))
                occupied.append(box)

    def test_points_overlay_tracks_both_mirrors_without_altering_the_uvc_frame(self):
        bar = self.connect_points()
        self.start()
        self.panel.show_fps.setChecked(False)
        bar.read.click()
        self.points_reply(bar.request_id, **self.points_data)
        self.assertFalse(self.panel.markers.isVisible())  # Different camera geometry.
        frame = np.full((480, 640), 80, np.uint8)
        for camera, host in ((0, False), (1, False), (1, True), (0, True)):
            self.w.app_settings["camera_mirror"]["camera_a"] = host
            bar.set_device_status(dict(liveview_mirror=camera, test_pattern=0, liveview=True))
            self.w.viewer_uvc_worker.consumer(frame)
            self.app.processEvents()
            label = self.panel.preview
            self.assertTrue(self.panel.markers.isVisible())
            area = label.pixmap().rect()
            area.moveCenter(label.contentsRect().center())
            x = 639-448 if bool(camera) != host else 448
            px = area.x() + int((x+.5)*area.width()/640)
            py = area.y() + int(120.5*area.height()/480)
            rendered = label.grab().toImage()
            self.assertEqual(rendered.pixelColor(px, py).name(), "#ff9189")
            self.assertEqual(rendered.pixelColor(px + 12, py + 1).name(), "#ff9189")
            self.assertEqual(bar.coordinates["max"].text(), "(448, 120)")
            np.testing.assert_array_equal(self.w.uvc_viewer_display_frame(), frame)
        self.w.resize(1024, 768)
        self.panel.stats.more.click()
        QTest.qWait(20)
        self.assertLessEqual(self.w.size().height(), 768)
        self.assertGreaterEqual(self.panel.status.width(), self.panel.status.sizeHint().width())
        self.assertTrue(self.panel.stats.details.isVisible())
        self.assertTrue(self.panel.markers.isVisible())
        self.panel.stats.more.click()
        window = self.detach()
        self.assertTrue(window.raw_markers.isVisible())
        bar.set_device_status(dict(liveview_mirror=0, test_pattern=3, liveview=True))
        self.assertFalse(window.raw_markers.isVisible())
        window.close()

    def test_tabs_reserve_space_for_bold_text_even_with_the_console_alert(self):
        self.start()
        self.w.resize(1024, 768)
        tabs = self.panel.tabs
        self.assertTrue(tabs.font().bold())
        for index in (self.panel.CONSOLE, self.panel.VIDEO):
            tabs.setCurrentIndex(index)
            if index == self.panel.VIDEO:
                self.panel.show_latest("ERROR  test")
            QTest.qWait(20)  # Let the splitter apply the updated minimum width.
            for i in range(tabs.count()):
                rect = tabs.tabRect(i)
                self.assertTrue(tabs.rect().contains(rect))
                self.assertGreaterEqual(rect.width(), tabs.fontMetrics().horizontalAdvance(tabs.tabText(i)) + 24)

    def test_header_separates_decoded_and_preview_rates_and_clears_on_stop(self):
        w, c = self.w, self.panel
        self.start()
        self.assertIn("RX --", c.status.text())
        flow = w.viewer_uvc_flow_counter
        flow.reset()
        flow.frame(1, 10.0)
        flow.frame(61, 11.0)
        w.viewer_uvc_output_fps = 35.0
        w.sync_serial_uvc(True, False, True, False)
        self.assertIn("RX 60.0", c.status.text())
        self.assertIn("Preview 35.0 FPS", c.status.text())
        self.assertIn("80×60", c.status.text())
        c.start_stop.click()
        self.assertEqual(c.status.text(), "Camera stopped")

    def test_show_fps_syncs_the_overlay_on_both_tabs_and_the_detached_preview(self):
        w, c = self.w, self.panel
        camera = self.start()
        self.assertTrue(c.show_fps.isChecked())
        self.assertTrue(c.show_fps.isVisible())
        self.assertEqual(c.preview._pixmap.toImage().pixelColor(0, 0).red(), 0)
        c.show_fps.click()
        self.assertFalse(w.viewer_uvc_show_fps_check.isChecked())
        self.assertEqual(c.preview._pixmap.toImage().pixelColor(0, 0).red(), 53)
        window = self.detach()
        self.assertTrue(c.show_fps.isVisible())
        self.assertFalse({"Pop Out", "Show Window"} & {b.text() for b in c.findChildren(QPushButton)})
        self.assertEqual(window._pixmap.toImage().pixelColor(0, 0).red(), 53)
        c.show_fps.click()
        self.assertEqual(window._pixmap.toImage().pixelColor(0, 0).red(), 0)
        w.viewer_uvc_show_fps_check.setChecked(False)
        self.assertFalse(c.show_fps.isChecked())
        self.assertEqual(window._pixmap.toImage().pixelColor(0, 0).red(), 53)
        self.assertEqual(c.stats.labels["mean"].text(), "53.000")
        self.assertIs(w.viewer_uvc_worker, camera)

    def test_capture_and_recording_continue_through_popout_and_return(self):
        w, c = self.w, self.panel
        camera = self.start()
        c.show_fps.click()
        c.capture.click()
        capture = Path(w.last_output_dir)
        self.assertTrue((capture / "uvc_viewer.png").is_file())
        self.assertEqual(cv2.imread(str(capture / "uvc_viewer.png"), cv2.IMREAD_GRAYSCALE)[0, 0], 53)
        self.assertTrue((capture / "gray_histogram.png").is_file())
        self.assertEqual(json.loads((capture / "capture.json").read_text(encoding="utf-8"))["gray_analysis"]["mean"], 53)
        c.record.click()
        recorder = w.viewer_uvc_recording_worker
        self.assertIsNotNone(recorder)
        self.assertFalse(c.camera.isEnabled())
        self.assertFalse(c.start_stop.isEnabled())
        out = Path(w.last_output_dir)
        window = self.detach()
        self.assertIn("REC", c.stats.record_status.text())
        c.show_fps.click()
        self.assertTrue(window.windowFlags() & Qt.WindowStaysOnTopHint)
        self.send(92)
        self.assertEqual(c.stats.labels["mean"].text(), "92.000")
        self.assertEqual(window._pixmap.toImage().pixelColor(30, 40).red(), 92)
        c.tabs.setCurrentIndex(c.VIDEO)
        self.assertEqual(c.tabs.currentIndex(), c.CONSOLE)
        self.assertIs(w.uvc_video_windows["Single UVC Statistic"], window)
        window.close()
        self.app.processEvents()
        self.assertTrue(c.preview.isVisible())
        self.assertEqual(c.preview._pixmap.toImage().pixelColor(30, 40).red(), 92)
        self.assertIs(w.viewer_uvc_worker, camera)
        self.assertIs(w.viewer_uvc_recording_worker, recorder)
        c.tabs.setCurrentIndex(c.CONSOLE)
        self.send(136)
        c.record.click()
        self.assertIsNone(w.viewer_uvc_recording_worker)
        info = json.loads((out / "recording.json").read_text(encoding="utf-8"))
        self.assertEqual(info["gray_analysis_at_start"]["mean"], 53)
        self.assertEqual(info["gray_analysis_at_stop"]["mean"], 136)
        self.assertFalse(info["fps_overlay_enabled_at_start"])
        self.assertEqual([event["enabled"] for event in info["fps_overlay_changes"]], [True])
        video = cv2.VideoCapture(str(out / "uvc_viewer.avi"))
        try:
            ok, frame = video.read()
            self.assertTrue(ok)
            self.assertEqual(frame.shape[:2], (60, 80))
        finally:
            video.release()
        self.assertTrue(c.camera.isEnabled())
        self.assertEqual(c.stats.record_status.text(), "")

    def test_shared_viewer_camera_choice_and_last_window_lifetime(self):
        w, c = self.w, self.panel
        target = 1 - c.camera.currentIndex()
        c.camera.setCurrentIndex(target)
        c.camera.activated[int].emit(target)
        camera = self.start()
        self.assertEqual(camera.camera_device_id, f"id{target}")
        w.change_page(w.FUNCTIONS.index("Single UVC Statistic"))
        self.assertIs(w.viewer_uvc_worker, camera)
        self.assertEqual(w.viewer_uvc_camera_combo.currentData(), target)
        self.assertEqual(w.preview_result._pixmap.toImage().pixelColor(42, 40).red(), 53)
        w.change_page(w.FUNCTIONS.index("Serial Terminal"))
        self.assertIs(w.viewer_uvc_worker, camera)
        window = self.detach()
        w.change_page(w.FUNCTIONS.index("Single Image Statistics"))
        other_result = w.current_result
        self.send(77)
        self.assertIs(w.current_result, other_result)
        self.assertEqual(window._pixmap.toImage().pixelColor(30, 40).red(), 77)
        window.close()
        self.app.processEvents()
        self.assertIsNone(w.viewer_uvc_worker)
        self.assertFalse(camera.isRunning())

    def test_dsi_status_finalizes_recording_waits_for_original_device_and_fresh_frame(self):
        w, c, p = self.w, self.panel, self.page
        p.toggle_connection()
        camera = self.start()
        window = self.detach()
        c.record.click()
        out = Path(w.last_output_dir)
        p.message_edit.setText("GET liveview status")
        p.send_btn.click()
        request = int(p.port.writes[-1].split()[0][1:])
        status = {"ok": True, "liveview": True, "output_route_active": 1}
        p.port.feed(encode_frame(RESPONSE, request, 0, 0, json.dumps(status).encode()))
        self.assertEqual(c.status.text(), "UVC Paused")
        self.assertFalse(c.capture.isEnabled())
        self.assertFalse(c.record.isEnabled())
        self.assertIsNone(c.preview._pixmap)
        self.assertIsNone(window._pixmap)
        self.assertIn("UVC Paused", window.image_label.text())
        self.assertEqual(c.stats.labels["min"].text(), "--")
        self.assertFalse(camera.isRunning())
        camera.finished.emit()
        for _ in range(100):
            if w.viewer_uvc_recording_worker is None:
                break
            QTest.qWait(20)
        self.assertIsNone(w.viewer_uvc_recording_worker)
        info = json.loads((out / "recording.json").read_text(encoding="utf-8"))
        self.assertIn("UVC Paused", info["stop_reason"])
        self.assertEqual(info["gray_analysis_at_stop"]["mean"], 53)
        self.assertIsNone(w.viewer_uvc_frame)
        self.assertEqual(c.stats.labels["mean"].text(), "--")
        w.refresh_camera_devices()
        self.assertIsNone(w.viewer_uvc_worker)
        self.devices[camera.index] = dict(index=camera.index, name="UVC", device_id="different")
        with patch.object(w, "refresh_camera_devices_async"):
            p.device.update_output_status(dict(status, output_route_active=2))
        w.refresh_camera_devices()
        self.assertIsNone(w.viewer_uvc_worker)
        self.devices.append(dict(index=4, name="UVC", device_id=camera.camera_device_id))
        w.refresh_camera_devices()
        self.assertEqual(w.viewer_uvc_worker.index, 4)
        self.assertEqual(c.camera.currentData(), 4)
        self.assertFalse(c.capture.isEnabled())
        self.send(147)
        self.assertEqual(c.stats.labels["mean"].text(), "147.000")
        self.assertTrue(c.capture.isEnabled())
        self.assertIsNone(w.viewer_uvc_recording_worker)

    def test_raw_controls_and_serial_disconnect_do_not_stop_uvc_recording(self):
        w, p, c = self.w, self.page, self.panel
        p.toggle_connection()
        hello = dict(ok=True, protocol=1, raw_ack=True, link_session=5, device="NT533")
        for request, response in enumerate((hello, dict(ok=True, settings=[]),
                                            dict(ok=True, liveview=True, output_route_active=0),
                                            dict(ok=True, commands=[])), 1):
            p.port.feed(encode_frame(RESPONSE, request, 0, 0, json.dumps(response).encode()))
        camera = self.start()
        c.record.click()
        recorder = w.viewer_uvc_recording_worker
        self.assertIsNotNone(recorder)
        p.device.record_count.setValue(7)
        p.device.start.click()
        self.assertIn(b"EXEC raw RECORD corrected 7", p.port.writes[-1])
        c.tabs.setCurrentIndex(c.CONSOLE)
        self.assertTrue(p.device.stop.isEnabled())
        p.device.stop.click()
        self.assertIn(b"EXEC raw STOP", p.port.writes[-1])
        p.disconnect_port()
        self.send(105)
        self.assertIs(w.viewer_uvc_worker, camera)
        self.assertIs(w.viewer_uvc_recording_worker, recorder)
        self.assertEqual(c.stats.labels["mean"].text(), "105.000")
        c.record.click()
        self.assertIn("Recording saved", p.console.toPlainText())

    def test_detail_values_stay_next_to_their_names_on_wide_and_narrow_views(self):
        self.start()
        stats = self.panel.stats
        stats.more.click()
        names = {label.text(): label for label in stats.details.widget().findChildren(QLabel)}
        for width in (2300, 1200):
            self.w.resize(width, 900)
            self.app.processEvents()
            for title, key in (("Pixel Count", "count"), ("P5", "p5"),
                               ("Gray Levels", "unique_levels"), ("Y <= 16", "limited_low")):
                label, value = names[title], stats.labels[key]
                self.assertEqual(value.x() - label.x() - label.width(), 14)
                self.assertEqual(value.width(), value.sizeHint().width())

    def test_main_statistics_wrap_in_a_narrow_panel_and_restore_in_one_row(self):
        self.start()
        self.send(255)
        stats = self.panel.stats
        stats.more.click()
        self.app.processEvents()
        self.assertGreaterEqual(stats.labels["mean"].font().pixelSize(), 26)
        self.assertGreaterEqual(stats.labels["zero_clip"].font().pixelSize(), 20)
        self.assertEqual(stats.labels["full_clip"].text(), "4,800 (100.000%)")
        stats.more.click()
        self.app.processEvents()
        labels = [label for label in stats.labels.values() if label.isVisible()]
        self.assertEqual(len(labels), 6)
        self.assertEqual(stats.labels["p99"].text(), "255.000")
        for width, rows in ((480, 2), (950, 1)):
            stats.setFixedWidth(width)
            QTest.qWait(20)
            self.assertEqual(len({label.y() for label in labels}), rows)
            # Qt's offscreen platform may have no fonts, only square dummy glyphs.
            if stats.labels["mean"].fontInfo().family():
                for label in labels:
                    self.assertGreaterEqual(label.width(), label.sizeHint().width())

    def test_minimize_restore_pin_and_double_click_to_dock(self):
        w, c = self.w, self.panel
        camera = self.start()
        window = self.detach()
        w.set_uvc_preview_on_top(False)
        self.assertFalse(window.windowFlags() & Qt.WindowStaysOnTopHint)
        window.showMinimized()
        self.app.processEvents()
        self.assertTrue(c.preview.isVisible())
        self.send(155)
        window.showNormal()
        self.app.processEvents()
        self.assertTrue(c.console.isVisible())
        self.assertEqual(window._pixmap.toImage().pixelColor(40, 40).red(), 155)
        QTest.mouseDClick(window.image_label, Qt.LeftButton)
        self.app.processEvents()
        self.assertTrue(c.preview.isVisible())
        self.assertFalse(window.isVisible())
        self.assertIs(w.viewer_uvc_worker, camera)

    def test_dsi_while_reopening_cancels_pending_frames_and_disconnect_does_not_resume(self):
        w, c, p = self.w, self.panel, self.page
        original = self.start()
        window = self.detach()
        original.interrupt_stream()
        w.refresh_camera_devices()
        retry = w.viewer_uvc_worker
        retry.consumer(np.full((60, 80), 29, np.uint8))
        p.device.update_output_status(dict(liveview=True, output_route_active=1))
        retry.finished.emit()
        c.tabs.setCurrentIndex(c.VIDEO)
        self.app.processEvents()
        self.assertTrue(c.console.isVisible())
        self.assertIsNone(window._pixmap)
        self.assertEqual(c.stats.labels["mean"].text(), "--")
        self.assertEqual(w.viewer_uvc_reconnect_device_id, original.camera_device_id)
        p.disconnect_port()
        w.refresh_camera_devices()
        self.assertIsNone(w.viewer_uvc_reconnect_device_id)
        self.assertIsNone(w.viewer_uvc_worker)
        self.assertTrue(c.start_stop.isEnabled())

    def test_inline_disconnect_recovery_and_stop_cancels_retry(self):
        w, c = self.w, self.panel
        camera = self.start()
        camera.interrupt_stream()
        self.assertEqual(w.viewer_uvc_reconnect_device_id, camera.camera_device_id)
        self.assertIsNone(c.preview._pixmap)
        self.assertFalse(c.capture.isEnabled())
        w.refresh_camera_devices()
        self.send(109)
        self.assertEqual(c.stats.labels["mean"].text(), "109.000")
        w.viewer_uvc_worker.interrupt_stream()
        c.start_stop.click()
        w.refresh_camera_devices()
        self.assertIsNone(w.viewer_uvc_worker)
        self.assertIsNone(w.viewer_uvc_reconnect_device_id)
