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
from thermal_toolkit.core.qt import QApplication, QLabel, QPushButton, Qt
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
