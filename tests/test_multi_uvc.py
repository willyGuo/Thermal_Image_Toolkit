"""Multi-camera capture/export/lifecycle and real AVI encoder regression tests."""
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch
import numpy as np

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtTest import QSignalSpy, QTest
from thermal_toolkit.core.qt import QApplication, QCheckBox, QThread, QTimer, Qt, pyqtSignal
from thermal_toolkit.core.opencv import cv2
from thermal_toolkit.analysis.statistics import gray_image_analysis
from thermal_toolkit.ui.main_window import ThermalRawToolkit
from thermal_toolkit.uvc.buffer import LatestFrameBuffer
from thermal_toolkit.uvc.processing import UvcProcessingThread
from thermal_toolkit.uvc.recording import UvcRecordingThread, UvcViewerRecordingThread
from thermal_toolkit.uvc.fps import PreviewFpsCounter


class FakeCapture(QThread):
    frame_seen = pyqtSignal(float)
    camera_opened = pyqtSignal(int, int, int, float)
    status_changed = pyqtSignal(str)
    stream_interrupted = pyqtSignal(str)

    def __init__(self, index, width, height, fps, reconnect_seconds, parent, **kwargs):
        super().__init__(parent)
        self.index = index
        self.fps = fps
        self.consumer = kwargs['frame_consumer']
        self.camera_name = kwargs['camera_name']
        self.camera_device_id = kwargs['camera_device_id']
        self.selected_capture_mode = 'mock'
        self.running = False
        self.allow_stop = True
        self.updated = None

    def start(self):
        self.running = True
        self.camera_opened.emit(self.index, 80, 60, 20.0 + self.index)

    def stop(self):
        if self.allow_stop:
            self.running = False

    def wait(self, _timeout):
        return not self.running

    def isRunning(self):
        return self.running

    def interrupt_stream(self):
        self.running = False
        self.stream_interrupted.emit('USB camera disconnected')
        self.finished.emit()

    def update_camera_device(self, index, name=None):
        self.updated = (index, name)

    @staticmethod
    def _capture_mode_name(mode):
        return mode


class LatestFrameBufferTests(unittest.TestCase):
    def test_shared_frame_survives_producer_reuse_and_replacement(self):
        mailbox = LatestFrameBuffer()
        source = np.full((60, 80, 3), 31, np.uint8)
        mailbox.submit(source)
        first, sequence, _ = mailbox.take_latest(0, copy=False)
        same, _, _ = mailbox.take_latest(0, copy=False)
        self.assertIs(first, same)
        self.assertFalse(first.flags.writeable)
        self.assertFalse(np.shares_memory(first, source))
        self.assertIsNone(mailbox.take_latest(sequence, copy=False)[0])

        source.fill(141)
        mailbox.submit(source)
        latest, new_sequence, _ = mailbox.take_latest(sequence, copy=False)
        self.assertEqual(new_sequence, sequence + 1)
        self.assertTrue(np.all(latest == 141))
        self.assertTrue(np.all(first == 31))
        public_copy, _, _ = mailbox.take_latest(sequence)
        public_copy.fill(0)
        self.assertTrue(np.all(latest == 141))


class MultiUvcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.devices = [dict(index=i, name=f'Test {i}', device_id=f'id-{i}') for i in range(4)]
        self.enumerator = patch('thermal_toolkit.ui.camera_controls.enumerate_camera_devices', return_value=self.devices)
        self.enumerator.start()
        self.capture = patch('thermal_toolkit.features.dual_uvc.page.UvcCaptureThread', FakeCapture)
        self.capture.start()
        self.window = ThermalRawToolkit()
        self.window.camera_refresh_timer.stop()
        self.window.app_settings['camera_mirror'] = {}
        self.window.change_page(len(self.window.FUNCTIONS) - 3)
        self.temp = tempfile.TemporaryDirectory()
        self.window.make_output = lambda mode: Path(self.temp.name)

    def tearDown(self):
        for worker in self.window.dual_uvc_workers():
            if worker is not None:
                worker.allow_stop = True
        self.window.stop_dual_uvc_cameras(log_message=False)
        self.window.close()
        self.capture.stop()
        self.enumerator.stop()
        self.temp.cleanup()

    def start_frames(self, count):
        w = self.window
        w.dual_uvc_count.setCurrentIndex(count - 2)
        w.start_dual_uvc_cameras()
        self.assertEqual(sum(worker is not None for worker in w.dual_uvc_workers()), count)
        frames = []
        for index, key in enumerate(w.dual_uvc_active_keys()):
            frame = np.full((60 + index * 3, 80 + index * 5), 30 + index * 40, np.uint8)
            frames.append(frame)
            w.dual_uvc_get('worker', key).consumer(frame)
        w.consume_dual_uvc_latest_frames()
        self.assertTrue(w.dual_uvc_frames_ready())
        return frames

    def minimize_main_with_popouts(self, *popouts):
        self.window.showMinimized()
        self.app.processEvents()
        self.assertTrue(self.window.isMinimized())
        for popout in popouts:
            self.assertIsNone(popout.parentWidget())
            self.assertIsNone(popout.windowHandle().transientParent())
            self.assertTrue(popout.isVisible())
            self.assertFalse(popout.isMinimized())

    def wait_for_camera_refresh(self):
        for _ in range(200):
            if self.window._camera_refresh_worker is None:
                return
            QTest.qWait(10)
        self.fail('Background camera enumeration did not finish')

    def test_periodic_camera_scan_is_nonblocking_coalesced_and_applied_on_gui(self):
        w = self.window
        self.start_frames(2)
        capture = w.dual_uvc_workers()[0]
        entered, release = Event(), Event()
        new_devices = [dict(device, index=4 if device['device_id'] == capture.camera_device_id else device['index'])
                       for device in self.devices]
        scan_threads, apply_threads = [], []
        original_apply = w.apply_camera_devices

        def scan():
            scan_threads.append(QThread.currentThread())
            entered.set()
            release.wait(3)
            return new_devices

        def apply(devices, log_changes=True):
            apply_threads.append(QThread.currentThread())
            original_apply(devices, log_changes)

        with patch('thermal_toolkit.ui.camera_controls.enumerate_camera_devices', side_effect=scan) as enumerate_mock, \
                patch.object(w, 'apply_camera_devices', side_effect=apply):
            try:
                w.refresh_camera_devices_async()
                self.assertTrue(entered.wait(1))
                worker = w._camera_refresh_worker
                for _ in range(5):
                    w.refresh_camera_devices_async()
                w.refresh_camera_devices()  # Share the active scan, including manual refresh.
                self.assertIs(w._camera_refresh_worker, worker)
                gui_events = []
                QTimer.singleShot(0, lambda: gui_events.append(True))
                QTest.qWait(10)
                self.assertEqual(gui_events, [True])
                self.assertEqual(enumerate_mock.call_count, 1)
                self.assertEqual(w.camera_devices, self.devices)
            finally:
                release.set()
                self.wait_for_camera_refresh()
        self.assertEqual(len(scan_threads), 1)
        self.assertNotEqual(scan_threads[0], self.app.thread())
        self.assertEqual(apply_threads, [self.app.thread()])
        self.assertEqual(capture.updated, (4, capture.camera_name))
        self.assertEqual(w.dual_uvc_get('camera', 'a').currentData(), 4)

    def test_camera_scan_failure_retains_devices_and_next_scan_recovers(self):
        w = self.window
        with patch('thermal_toolkit.ui.camera_controls.enumerate_camera_devices', side_effect=RuntimeError('scan failed')):
            w.refresh_camera_devices_async()
            self.wait_for_camera_refresh()
        self.assertEqual(w.camera_devices, self.devices)
        self.assertIn('Camera refresh failed: scan failed', w.log.toPlainText())
        replacement = [dict(index=0, name='Replacement', device_id='replacement')]
        with patch('thermal_toolkit.ui.camera_controls.enumerate_camera_devices', return_value=replacement):
            w.refresh_camera_devices_async()
            self.wait_for_camera_refresh()
        self.assertEqual(w.camera_devices, replacement)

    def test_close_keeps_window_alive_for_pending_camera_scan_without_applying_result(self):
        w = self.window
        w.show()
        entered, release = Event(), Event()

        def scan():
            entered.set()
            release.wait(3)
            return []

        with patch('thermal_toolkit.ui.camera_controls.enumerate_camera_devices', side_effect=scan), \
                patch.object(w, 'apply_camera_devices', wraps=w.apply_camera_devices) as apply:
            try:
                w.refresh_camera_devices_async()
                self.assertTrue(entered.wait(1))
                w.close()
                self.assertTrue(w._closing)
                self.assertTrue(w.isVisible())
                self.assertFalse(w.camera_refresh_timer.isActive())
                self.assertIsNotNone(w._camera_refresh_worker)
                w.refresh_camera_devices_async()
            finally:
                release.set()
                self.wait_for_camera_refresh()
            apply.assert_not_called()
        self.assertEqual(w.camera_devices, self.devices)
        w.close()
        self.assertFalse(w.isVisible())

    def test_single_uvc_wakes_gui_once_per_burst_and_drops_pending_wake_after_stop(self):
        w = self.window
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        gui_threads = []

        def consume():
            gui_threads.append(QThread.currentThread())
            w.consume_uvc_viewer_latest_frame()

        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture), \
                patch.object(w.viewer_uvc_notifications, '_consume', side_effect=consume) as wake:
            w.start_uvc_viewer()
            worker = w.viewer_uvc_worker

            def send_burst():
                for value in (31, 79, 141):
                    worker.consumer(np.full((60, 80), value, np.uint8))

            producer = Thread(target=send_burst)
            producer.start()
            producer.join(2.0)
            self.assertFalse(producer.is_alive())
            self.assertIsNone(w.viewer_uvc_frame)
            self.app.processEvents()
            wake.assert_called_once_with()
            self.assertEqual(gui_threads, [w.thread()])
            self.assertEqual(w.viewer_uvc_buffer_sequence, 3)
            self.assertTrue(np.all(w.viewer_uvc_frame == 141))

            worker.consumer(np.full((60, 80), 91, np.uint8))
            self.assertTrue(w.stop_uvc_viewer(log_message=False))
            self.app.processEvents()
            wake.assert_called_once_with()
            self.assertTrue(np.all(w.viewer_uvc_frame == 141))

            w.start_uvc_viewer()
            w.viewer_uvc_worker.consumer(np.full((60, 80), 179, np.uint8))
            self.app.processEvents()
            self.assertEqual(wake.call_count, 2)
            self.assertEqual(w.viewer_uvc_buffer_sequence, 1)
            self.assertTrue(np.all(w.viewer_uvc_frame == 179))

    def wait_for_dual_display_tick(self):
        timer = self.window.dual_uvc_display_timer
        self.assertTrue(timer.isActive())
        self.assertTrue(QSignalSpy(timer.timeout).wait(1000))

    def test_dual_uvc_timer_reads_latest_frame_per_camera_and_stops(self):
        w = self.window
        w.dual_uvc_count.setCurrentIndex(2)
        self.assertFalse(w.dual_uvc_display_timer.isActive())
        w.start_dual_uvc_cameras()
        self.assertEqual(w.dual_uvc_display_timer.interval(), 10)
        values = (31, 79, 141, 179)
        for key, value in zip(w.CAMERA_KEYS, values):
            worker = w.dual_uvc_get('worker', key)
            worker.consumer(np.full((60, 80), 0, np.uint8))
            worker.consumer(np.full((60, 80), value, np.uint8))
        self.assertEqual(w.dual_uvc_frames(), (None,) * 4)
        self.wait_for_dual_display_tick()
        self.assertEqual(
            [w.dual_uvc_get('buffer_sequence', key) for key in w.CAMERA_KEYS], [2] * 4
        )
        self.assertEqual([int(frame[0, 0]) for frame in w.dual_uvc_frames()], list(values))
        with patch.object(w, 'handle_dual_uvc_frame') as render:
            self.wait_for_dual_display_tick()
            render.assert_not_called()
        w.stop_dual_uvc_cameras()
        self.assertFalse(w.dual_uvc_display_timer.isActive())

    def test_single_uvc_renders_video_and_histogram_once_and_restores_each(self):
        w = self.window
        w.show()
        function = 'Single UVC Statistic'
        w.change_page(w.FUNCTIONS.index(function))
        w.app_settings['camera_mirror']['camera_a'] = False
        w.viewer_uvc_histogram_group.set_expanded(True)
        w.viewer_uvc_show_fps_check.setChecked(False)
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        worker = w.viewer_uvc_worker

        def send(value):
            w.viewer_uvc_last_analysis_time = 0.0
            worker.consumer(np.full((60, 80), value, np.uint8))
            w.consume_uvc_viewer_latest_frame()

        send(30)
        w.open_uvc_histogram_window()
        histogram = w.viewer_uvc_histogram_window
        inline_chart = w.viewer_uvc_histogram_preview
        chart_updates = QSignalSpy(inline_chart.image_changed)
        send(71)
        self.assertEqual(len(chart_updates), 0)
        self.assertEqual(w.preview_result._pixmap.toImage().pixelColor(0, 36).red(), 71)
        w.open_uvc_video_window()
        popout = w.uvc_video_windows[function]
        self.assertTrue(w.uvc_detached_notice.isVisible())
        updates = QSignalSpy(w.preview_result.image_changed)
        send(112)
        self.assertEqual(len(updates), 0)
        self.assertEqual(len(chart_updates), 0)
        self.assertEqual(w.viewer_uvc_stats['mean'], 112)
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 112)
        histogram.close()
        self.app.processEvents()
        self.assertIsNotNone(inline_chart._pixmap)
        self.assertFalse(w.preview_result.isVisible())
        popout.showMinimized()
        self.app.processEvents()
        self.assertTrue(w.preview_result.isVisible())
        self.assertEqual(w.preview_result._pixmap.toImage().pixelColor(0, 36).red(), 112)
        send(126)
        self.assertEqual(w.preview_result._pixmap.toImage().pixelColor(0, 36).red(), 126)
        w.preview_result.double_clicked.emit()
        self.app.processEvents()
        self.assertFalse(popout.isMinimized())
        self.assertFalse(w.preview_result.isVisible())
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 126)
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        w.change_page(w.FUNCTIONS.index(function))
        self.assertTrue(w.uvc_detached_notice.isVisible())
        send(169)
        popout.close()
        self.app.processEvents()
        self.assertTrue(w.preview_result.isVisible())
        self.assertEqual(w.preview_result._pixmap.toImage().pixelColor(0, 36).red(), 169)
        self.assertIs(w.viewer_uvc_worker, worker)

    def test_minimized_single_uvc_skips_main_render_but_keeps_latest_and_detached_video(self):
        w = self.window
        w.show()
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        worker = w.viewer_uvc_worker
        worker.consumer(np.full((60, 80), 31, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        w.open_uvc_video_window()
        popout = w.uvc_video_windows['Single UVC Statistic']
        self.minimize_main_with_popouts(popout)
        w.viewer_uvc_last_analysis_time = 0.0
        with patch.object(w.preview_result, 'set_array', wraps=w.preview_result.set_array) as main_render, \
                patch('thermal_toolkit.features.single_uvc.page.render_gray_histogram_rgb') as histogram_render:
            worker.consumer(np.full((60, 80), 141, np.uint8))
            w.consume_uvc_viewer_latest_frame()
            main_render.assert_not_called()
            histogram_render.assert_not_called()
        self.assertTrue(np.all(w.current_result == 141))
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 141)
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        other_result = object()
        w.current_result = other_result
        worker.consumer(np.full((60, 80), 179, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        self.assertIs(w.current_result, other_result)
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 179)

    def test_minimized_detached_uvc_resumes_with_latest_frame_while_recording(self):
        w = self.window
        function = 'Single UVC Statistic'
        w.show()
        w.change_page(w.FUNCTIONS.index(function))
        w.app_settings['camera_mirror']['camera_a'] = False
        w.viewer_uvc_show_fps_check.setChecked(False)
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        camera = w.viewer_uvc_worker
        camera.consumer(np.full((60, 80), 31, np.uint8))
        self.app.processEvents()
        w.open_uvc_video_window()
        popout = w.uvc_video_windows[function]
        w.start_uvc_viewer_recording()
        recorder = w.viewer_uvc_recording_worker
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        popout.showMinimized()
        self.app.processEvents()
        self.assertTrue(popout.isMinimized())

        with patch.object(popout, 'set_frame', wraps=popout.set_frame) as render, \
                patch.object(recorder, 'submit', wraps=recorder.submit) as record:
            camera.consumer(np.full((60, 80), 141, np.uint8))
            self.app.processEvents()
            render.assert_not_called()
            record.assert_called_once()
            self.assertEqual(int(record.call_args.args[0][0, 0]), 141)
            self.assertIs(w.viewer_uvc_worker, camera)
            self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 31)

            popout.showNormal()
            self.app.processEvents()
            render.assert_called_once()
            self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 141)
        self.assertTrue(w.stop_uvc_viewer_recording())

    def test_collapsed_histogram_skips_render_until_detached_histogram_opens(self):
        w = self.window
        w.show()
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        w.viewer_uvc_histogram_group.set_expanded(False)
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        from thermal_toolkit.reports.histogram import render_gray_histogram_rgb
        with patch('thermal_toolkit.features.single_uvc.page.render_gray_histogram_rgb', wraps=render_gray_histogram_rgb) as render:
            w.viewer_uvc_worker.consumer(np.full((60, 80), 31, np.uint8))
            w.consume_uvc_viewer_latest_frame()
            render.assert_not_called()
            self.assertIsNone(w.viewer_uvc_histogram_rgb)
            self.assertEqual(w.viewer_uvc_stats['mean'], 31)
            w.open_uvc_histogram_window()
            self.assertEqual(render.call_count, 1)
            histogram = w.viewer_uvc_histogram_window
            old_image = histogram._pixmap.cacheKey()
            w.viewer_uvc_last_analysis_time = 0.0
            w.viewer_uvc_worker.consumer(np.full((60, 80), 141, np.uint8))
            w.consume_uvc_viewer_latest_frame()
            self.assertEqual(render.call_count, 2)
            self.assertNotEqual(histogram._pixmap.cacheKey(), old_image)
            self.assertIsNone(w.viewer_uvc_histogram_preview._pixmap)

    def test_hidden_histogram_exports_current_capture_and_recording_analyses(self):
        w = self.window
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        worker = w.viewer_uvc_worker
        worker.consumer(np.full((60, 80), 31, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        self.assertIsNone(w.viewer_uvc_histogram_rgb)
        w.capture_uvc_viewer()
        out = Path(self.temp.name)
        capture = json.loads((out / 'capture.json').read_text(encoding='utf-8'))
        self.assertEqual(capture['gray_analysis']['mean'], 31)
        self.assertTrue((out / 'gray_histogram.png').is_file())
        worker.consumer(np.full((60, 80), 91, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        w.start_uvc_viewer_recording()
        self.assertEqual(w.viewer_uvc_stats['mean'], 91)
        worker.consumer(np.full((60, 80), 151, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        self.assertTrue(w.stop_uvc_viewer_recording())
        manifest = json.loads((out / 'recording.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['gray_analysis_at_start']['mean'], 91)
        self.assertEqual(manifest['gray_analysis_at_stop']['mean'], 151)
        self.assertTrue((out / manifest['histogram_at_start_output']).is_file())
        self.assertTrue((out / manifest['histogram_at_stop_output']).is_file())
        self.assertEqual(np.argmax(w.viewer_uvc_histogram), 151)

    def test_single_uvc_status_counts_mailbox_gaps_and_resets_on_reconnect_and_restart(self):
        w = self.window
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        expected_preview = PreviewFpsCounter()
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
            worker = w.viewer_uvc_worker
            for sequence in range(1, 122):
                timestamp = 1000.0 + (sequence - 1) / 60
                with patch('thermal_toolkit.uvc.buffer.time.perf_counter', return_value=timestamp):
                    worker.consumer(np.full((60, 80), 31, np.uint8))
                if sequence % 6:
                    w.consume_uvc_viewer_latest_frame()
                    expected_preview.frame(timestamp)
            flow = w.viewer_uvc_flow_counter
            self.assertAlmostEqual(flow.received_fps, 60.0)
            self.assertEqual(flow.gui_skipped_frames, 20)
            self.assertEqual(w.viewer_uvc_output_fps, expected_preview.value)
            self.assertIn('RX 60.0 FPS', w.viewer_uvc_status.text())
            self.assertIn('GUI skipped 20 / 2.00s (10.0/s)', w.viewer_uvc_status.text())
            self.assertIn(f'Preview {expected_preview.value:.1f} FPS', w.viewer_uvc_status.text())
            self.assertIn('not camera or USB drops', w.viewer_uvc_status.toolTip())

            w.open_uvc_video_window()
            w.viewer_uvc_reconnect_device_id = worker.camera_device_id
            with patch('thermal_toolkit.uvc.buffer.time.perf_counter', return_value=1002.1):
                worker.consumer(np.full((60, 80), 141, np.uint8))
            w.consume_uvc_viewer_latest_frame()
            self.assertIsNone(w.viewer_uvc_reconnect_device_id)
            self.assertEqual(flow.window_seconds, 0.0)
            self.assertEqual(flow.gui_skipped_frames, 0)
            self.assertIn('RX -- FPS', w.viewer_uvc_status.text())
            with patch('thermal_toolkit.uvc.buffer.time.perf_counter', return_value=1002.6):
                worker.consumer(np.full((60, 80), 151, np.uint8))
            w.consume_uvc_viewer_latest_frame()
            self.assertGreater(flow.window_seconds, 0.0)
            self.assertTrue(w.stop_uvc_viewer(log_message=False))
            w.start_uvc_viewer()
            self.assertEqual(flow.window_seconds, 0.0)
            self.assertEqual(flow.gui_skipped_frames, 0)

    def test_two_three_four_capture_preserves_all_source_pixels(self):
        w = self.window
        for count in (2, 3, 4):
            with self.subTest(count=count):
                frames = self.start_frames(count)
                self.assertFalse(w.dual_uvc_count.isEnabled())
                w.capture_dual_uvc_pair()
                manifest = json.loads((Path(self.temp.name) / 'capture.json').read_text(encoding='utf-8'))
                self.assertEqual(manifest['camera_count'], count)
                self.assertEqual(manifest['overview_output'], '_vs_'.join(w.dual_uvc_image_file_tags()) + '.png')
                overview = cv2.imread(str(Path(self.temp.name) / manifest['overview_output']))
                width = max(frame.shape[1] for frame in frames)
                height = max(frame.shape[0] for frame in frames) + 36
                for index, (key, frame) in enumerate(zip(w.dual_uvc_active_keys(), frames)):
                    original = cv2.imread(str(Path(self.temp.name) / manifest[f'camera_{key}_output']), cv2.IMREAD_GRAYSCALE)
                    np.testing.assert_array_equal(original, frame)
                    x, y = index % 2 * width, index // 2 * height + 36
                    np.testing.assert_array_equal(overview[y:y + frame.shape[0], x:x + frame.shape[1], 0], frame)
                self.assertEqual(w.dual_uvc_preview_container_c.isHidden(), count < 3)
                self.assertEqual(w.dual_uvc_preview_container_d.isHidden(), count < 4)
                w.stop_dual_uvc_cameras()

    def test_multi_uvc_redraws_titles_on_full_canvas_and_refreshes_name(self):
        compose = UvcRecordingThread.compose_multi_frame
        frames = (np.full((51, 133), 31, np.uint8), np.full((63, 151), 141, np.uint8))
        labels = ('Camera A \u5de6', 'Camera B \u53f3')
        changed = ('Renamed \u5de6', labels[1])
        width = frames[1].shape[1]
        backgrounds = np.zeros((36, 2 * width, 3), np.uint8)
        expected = UvcRecordingThread._draw_labels(
            backgrounds, ((0, 0, width, labels[0]), (width, 0, width, labels[1]))
        )
        expected_renamed = UvcRecordingThread._draw_labels(
            backgrounds, ((0, 0, width, changed[0]), (width, 0, width, changed[1]))
        )
        with patch.object(UvcRecordingThread, '_draw_labels',
                          wraps=UvcRecordingThread._draw_labels) as draw:
            first = compose(frames, labels)
            np.testing.assert_array_equal(first[:36], expected)
            self.assertEqual(draw.call_count, 1)
            self.assertEqual(draw.call_args.args[0].shape, first.shape)
            first[:36] = 0
            repeated = compose(frames, labels)
            np.testing.assert_array_equal(repeated[:36], expected)
            self.assertEqual(draw.call_count, 2)
            renamed = compose(frames, changed)
            np.testing.assert_array_equal(renamed[:36], expected_renamed)
            self.assertEqual(draw.call_count, 3)

    def test_duplicate_camera_rejected_and_duplicate_names_do_not_overwrite(self):
        w = self.window
        w.dual_uvc_camera_b.setCurrentIndex(w.dual_uvc_camera_a.currentIndex())
        with patch('thermal_toolkit.features.dual_uvc.page.QMessageBox.warning') as warning:
            w.start_dual_uvc_cameras()
        warning.assert_called_once()
        self.assertTrue(all(worker is None for worker in w.dual_uvc_workers()))
        w.dual_uvc_camera_b.setCurrentIndex(0)
        self.start_frames(4)
        for key in w.CAMERA_KEYS:
            combo = w.dual_uvc_get('image_name', key)
            combo.setCurrentIndex(combo.findData('custom'))
            w.dual_uvc_get('custom_name', key).setText('same/name')
        tags = w.dual_uvc_image_file_tags()
        self.assertEqual(len(set(tag.casefold() for tag in tags)), 4)
        self.assertTrue(all('/' not in tag for tag in tags))
        w.capture_dual_uvc_pair()
        self.assertEqual(len(list(Path(self.temp.name).glob('camera_*.png'))), 4)

    def test_four_camera_recording_summary_and_control_lock(self):
        w = self.window
        self.start_frames(4)
        w.start_dual_uvc_recording()
        self.assertEqual(w.dual_uvc_recording_manifest['camera_count'], 4)
        self.assertEqual(w.dual_uvc_recording_manifest['recording_fps'], 20.0)
        for key in w.CAMERA_KEYS:
            self.assertFalse(w.dual_uvc_get('camera', key).isEnabled())
            self.assertFalse(w.dual_uvc_get('image_name', key).isEnabled())
        self.assertTrue(w.stop_dual_uvc_recording())
        manifest = json.loads((Path(self.temp.name) / 'recording.json').read_text())
        self.assertTrue(manifest['success'], manifest.get('error'))
        summary = (Path(self.temp.name) / 'recording_summary.txt').read_text()
        self.assertIn('Camera D: Hikvision', summary)
        for key in w.CAMERA_KEYS:
            self.assertTrue(w.dual_uvc_get('image_name', key).isEnabled())

    def test_camera_c_d_refresh_stop_and_page_switch(self):
        w = self.window
        self.start_frames(4)
        workers = w.dual_uvc_workers()
        self.devices.pop()
        w.refresh_camera_devices()
        self.assertEqual(workers[3].updated, (None, None))
        self.assertEqual(workers[2].updated, (2, 'Test 2'))
        w.change_page(0)
        self.assertTrue(all(worker is None for worker in w.dual_uvc_workers()))
        self.assertTrue(all(not worker.running for worker in workers))
        self.assertTrue(w.dual_uvc_preview_container_c.isHidden())
        self.assertTrue(w.dual_uvc_preview_container_d.isHidden())

    def test_cameras_added_one_at_a_time_get_distinct_idle_slots(self):
        w = self.window
        for count in range(1, 5):
            w.apply_camera_devices([dict(d, name='Thermal') for d in self.devices[:count]])
            ids = [w.camera_combo_device_id(w.dual_uvc_get('camera', k)) for k in w.CAMERA_KEYS[:count]]
            self.assertEqual(set(ids), {f'id-{i}' for i in range(count)})

    def test_dual_popout_keeps_rendering_while_one_camera_is_still_opening(self):
        w = self.window
        w.show()
        w.start_dual_uvc_cameras()
        a, b = w.dual_uvc_workers()[:2]
        a.consumer(np.full((60, 80), 21, np.uint8))
        self.wait_for_dual_display_tick()
        w.open_uvc_video_window()
        popout = w.uvc_video_windows['Dual UVC Compare']
        a.consumer(np.full((60, 80), 99, np.uint8))
        self.wait_for_dual_display_tick()
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 99)
        self.assertEqual(popout._pixmap.toImage().pixelColor(80, 36).red(), 0)
        self.assertFalse(w.dual_uvc_capture_btn.isEnabled())
        b.consumer(np.full((60, 80), 111, np.uint8))
        self.wait_for_dual_display_tick()
        self.assertEqual(popout._pixmap.toImage().pixelColor(80, 36).red(), 111)
        self.assertTrue(w.dual_uvc_capture_btn.isEnabled())

    def test_late_interrupt_after_stop_does_not_reopen_dual_camera(self):
        w = self.window
        self.start_frames(2)
        old = w.dual_uvc_worker_a
        old.allow_stop = False
        self.assertFalse(w.stop_dual_uvc_cameras(wait_ms=0))
        old.interrupt_stream()
        w.refresh_camera_devices()
        self.assertFalse(any(w.dual_uvc_workers()))
        self.assertTrue(w.dual_uvc_start_btn.isEnabled())

    def test_dual_reconnects_only_missing_slots_and_keeps_grid_live(self):
        w = self.window
        w.show()
        self.devices[:] = [dict(d, name='Thermal') for d in self.devices]
        w.refresh_camera_devices()
        frames = self.start_frames(4)
        a, b, c, d = w.dual_uvc_workers()
        w.open_uvc_video_window()
        popout = w.uvc_video_windows['Dual UVC Compare']
        w.start_dual_uvc_recording()
        recording = w.dual_uvc_recording_worker
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        sentinel = object()
        w.current_result = sentinel
        self.minimize_main_with_popouts(popout)
        tile_width = max(f.shape[1] for f in frames)
        tile_height = max(f.shape[0] for f in frames) + 36

        def pixels():
            image = popout._pixmap.toImage()
            return [image.pixelColor(x, y + 36).red()
                    for y in (0, tile_height) for x in (0, tile_width)]

        # A same-name replacement takes A's old index. D moves into C's.
        self.devices[:] = [dict(index=i, name='Thermal', device_id=device_id)
                           for i, device_id in enumerate((b.camera_device_id, 'other', d.camera_device_id))]
        w.refresh_camera_devices()
        self.assertIsNone(w.dual_uvc_camera_a.currentData())
        self.assertIsNone(w.dual_uvc_camera_c.currentData())
        self.assertEqual(d.updated, (2, 'Thermal'))
        a.consumer(np.full_like(frames[0], 250))  # queued before the interruption
        a.interrupt_stream()
        c.interrupt_stream()
        self.assertTrue(recording.wait(3000))
        self.app.processEvents()
        self.assertIsNone(w.dual_uvc_recording_worker)
        manifest = json.loads((Path(self.temp.name) / 'recording.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['stop_reason'], 'Camera A stream interrupted')
        self.assertTrue(popout.isVisible())
        self.assertFalse(w.dual_uvc_capture_btn.isEnabled())
        self.assertFalse(w.dual_uvc_record_start_btn.isEnabled())
        self.assertTrue(w.dual_uvc_stop_btn.isEnabled())
        w.refresh_camera_devices()
        self.assertEqual(w.dual_uvc_workers(), (None, b, None, d))
        b.consumer(np.full_like(frames[1], 111))
        d.consumer(np.full_like(frames[3], 133))
        self.wait_for_dual_display_tick()
        self.assertEqual(pixels(), [0, 111, 0, 133])
        self.assertIsNone(w.dual_uvc_frame_a)
        self.assertIsNone(w.dual_uvc_frame_c)

        for key, original, value, expected in (
            ('c', c, 166, [0, 111, 166, 133]),
            ('a', a, 177, [177, 111, 166, 133]),
        ):
            index = len(self.devices)
            self.devices.append(dict(index=index, name='Thermal', device_id=original.camera_device_id))
            w.refresh_camera_devices()
            worker = w.dual_uvc_get('worker', key)
            self.assertEqual(worker.index, index)
            self.assertEqual(w.dual_uvc_get('camera', key).currentData(), index)
            original.consumer(np.full_like(frames[0], 255))  # delayed delivery from the old handle
            self.wait_for_dual_display_tick()
            self.assertFalse(w.dual_uvc_frames_ready())
            self.assertFalse(w.dual_uvc_capture_btn.isEnabled())
            worker.consumer(np.full_like(frames[w.CAMERA_KEYS.index(key)], value))
            self.wait_for_dual_display_tick()
            self.assertEqual(pixels(), expected)
            self.assertEqual(w.dual_uvc_get('output_fps', key), 0)
        self.assertIs(w.dual_uvc_worker_b, b)
        self.assertIs(w.dual_uvc_worker_d, d)
        self.assertIs(w.current_result, sentinel)
        self.assertTrue(w.dual_uvc_capture_btn.isEnabled())
        self.assertTrue(w.dual_uvc_record_start_btn.isEnabled())
        self.assertIsNone(w.dual_uvc_recording_worker)
        manifest = w.dual_uvc_camera_manifest()
        for key, original in zip(w.CAMERA_KEYS, (a, b, c, d)):
            self.assertEqual(manifest[f'camera_{key}']['camera_device_id'], original.camera_device_id)
        popout.close()
        self.app.processEvents()
        self.assertFalse(any(w.dual_uvc_workers()))

    def test_all_dual_cameras_can_return_or_be_cancelled_while_waiting(self):
        w = self.window
        w.show()
        self.start_frames(2)
        w.open_uvc_video_window()
        popout = w.uvc_video_windows['Dual UVC Compare']
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        for action in ('replug', 'stop', 'close'):
            with self.subTest(action=action):
                if not popout.isVisible():
                    w.change_page(w.FUNCTIONS.index('Dual UVC Compare'))
                    self.start_frames(2)
                    w.open_uvc_video_window()
                    w.change_page(w.FUNCTIONS.index('Serial Terminal'))
                a, b = w.dual_uvc_workers()[:2]
                w.apply_camera_devices([])
                a.interrupt_stream()
                b.interrupt_stream()
                self.app.processEvents()
                self.assertFalse(any(w.dual_uvc_workers()))
                self.assertTrue(popout.isVisible())
                self.assertTrue(w.dual_uvc_stop_btn.isEnabled())
                self.assertFalse(w.dual_uvc_start_btn.isEnabled())
                if action == 'stop':
                    w.dual_uvc_stop_btn.click()
                if action == 'close':
                    popout.close()
                    self.app.processEvents()
                w.refresh_camera_devices()
                if action == 'replug':
                    for old, new in zip((a, b), w.dual_uvc_workers()):
                        self.assertEqual(new.camera_device_id, old.camera_device_id)
                        new.consumer(np.full((60, 80), 87, np.uint8))
                    self.wait_for_dual_display_tick()
                    self.assertTrue(w.dual_uvc_frames_ready())
                    self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 87)
                else:
                    self.assertFalse(popout.isVisible())
                    self.assertFalse(any(w.dual_uvc_workers()))
                    self.assertTrue(w.dual_uvc_start_btn.isEnabled())

    def test_four_camera_popout_and_main_preview_both_render_latest(self):
        w = self.window
        w.show()
        self.start_frames(4)
        w.open_uvc_video_window()
        panels = (w.preview_original, w.preview_result, w.dual_uvc_preview_c, w.dual_uvc_preview_d)
        updates = [QSignalSpy(panel.image_changed) for panel in panels]
        values = (61, 88, 102, 178)
        for worker, value in zip(w.dual_uvc_workers(), values):
            worker.consumer(np.full((60, 80), value, np.uint8))
        popout = w.uvc_video_windows['Dual UVC Compare']
        with patch.object(popout, 'set_frame', wraps=popout.set_frame) as render:
            self.wait_for_dual_display_tick()
            render.assert_called_once()
        self.assertEqual([len(spy) for spy in updates], [1] * 4)
        self.assertTrue(w.preview_area.isVisible())
        self.assertTrue(popout.isVisible())
        for i, (panel, value) in enumerate(zip(panels, values)):
            self.assertEqual(panel._pixmap.toImage().pixelColor(0, 36).red(), value)
            self.assertEqual(popout._pixmap.toImage().pixelColor((i % 2) * 80, (i // 2) * 96 + 36).red(), value)
        self.assertTrue(np.all(w.current_result == values[1]))
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        w.change_page(w.FUNCTIONS.index('Dual UVC Compare'))
        self.assertTrue(w.preview_area.isVisible())
        self.assertTrue(popout.isVisible())
        popout.close()
        self.app.processEvents()
        for panel, value in zip(panels, values):
            self.assertTrue(panel.isVisible())
            self.assertEqual(panel._pixmap.toImage().pixelColor(0, 36).red(), value)

    def test_dual_uvc_popout_keeps_playing_until_closed_off_page(self):
        w = self.window
        w.show()
        self.start_frames(2)
        workers = w.dual_uvc_workers()
        w.open_uvc_video_window()
        popout = w.uvc_video_windows['Dual UVC Compare']
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        self.minimize_main_with_popouts(popout)
        self.assertEqual(w.dual_uvc_workers(), workers)
        workers[0].consumer(np.full((60, 80), 159, np.uint8))
        w.consume_dual_uvc_latest_frames()
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 159)
        popout.close()
        self.app.processEvents()
        self.assertTrue(all(worker is None for worker in w.dual_uvc_workers()))

    def test_uvc_preview_on_top_applies_to_open_and_new_windows(self):
        w = self.window
        w.show()
        single_function = 'Single UVC Statistic'
        dual_function = 'Dual UVC Compare'
        checks = {}
        for function in (single_function, dual_function, 'UVC Algorithm Compare'):
            page = w.stack.widget(w.FUNCTIONS.index(function))
            checks[function] = next(box for box in page.findChildren(QCheckBox)
                                    if box.text() == 'Keep Preview on Top')
        single_check = checks[single_function]
        single_layout = single_check.parentWidget().layout()
        fps_row, _, _, _ = single_layout.getItemPosition(single_layout.indexOf(w.viewer_uvc_show_fps_check))
        top_row, _, _, _ = single_layout.getItemPosition(single_layout.indexOf(single_check))
        self.assertEqual(top_row, fps_row + 1)

        self.start_frames(2)
        w.open_uvc_video_window()
        dual = w.uvc_video_windows[dual_function]
        dual_check = checks[dual_function]
        closed = QSignalSpy(dual.closed)
        top = Qt.WindowStaysOnTopHint
        self.assertTrue(dual_check.isVisible())
        self.assertTrue(all(checkbox.isChecked() for checkbox in checks.values()))
        self.assertTrue(dual.windowFlags() & top)

        self.app.processEvents()
        geometry = dual.geometry()
        dual.showMaximized()
        dual_check.click()
        self.assertTrue(all(not checkbox.isChecked() for checkbox in checks.values()))
        self.assertTrue(dual.isMaximized())
        self.assertFalse(dual.windowFlags() & top)
        dual.showNormal()
        self.app.processEvents()
        self.assertEqual(dual.geometry(), geometry)
        self.assertTrue(w.function_actions[w.current_function_index()].isChecked())
        dual_check.click()
        self.assertTrue(dual.windowFlags() & top)

        w.change_page(w.FUNCTIONS.index(single_function))
        self.assertTrue(single_check.isVisible())
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        worker = w.viewer_uvc_worker
        worker.consumer(np.full((60, 80), 31, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        w.open_uvc_video_window()
        w.open_uvc_histogram_window()
        single = w.uvc_video_windows[single_function]
        histogram = w.viewer_uvc_histogram_window
        self.minimize_main_with_popouts(dual, single, histogram)
        self.assertTrue(single.windowFlags() & top)
        self.assertTrue(histogram.windowFlags() & top)

        histogram.hide()
        single.showMinimized()
        w.showNormal()
        single_check.click()
        self.app.processEvents()
        self.assertTrue(all(not checkbox.isChecked() for checkbox in checks.values()))
        self.assertFalse(histogram.isVisible())
        self.assertTrue(single.isMinimized())
        self.assertTrue(dual.isVisible())
        self.assertTrue(all(not window.windowFlags() & top for window in (dual, single, histogram)))
        self.assertEqual(len(closed), 0)
        self.assertIs(w.viewer_uvc_worker, worker)

    def test_single_uvc_histogram_keeps_stream_after_video_popout_closes(self):
        w = self.window
        w.show()
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        self.assertTrue(w.viewer_uvc_show_fps_check.isChecked())
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        worker = w.viewer_uvc_worker
        worker.consumer(np.full((60, 80), 31, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        w.open_uvc_video_window()
        w.open_uvc_histogram_window()
        popout = w.uvc_video_windows['Single UVC Statistic']
        histogram = w.viewer_uvc_histogram_window
        worker.consumer(np.full((60, 80), 132, np.uint8))
        with patch.object(w, 'uvc_viewer_display_frame', wraps=w.uvc_viewer_display_frame) as render:
            w.consume_uvc_viewer_latest_frame()
            render.assert_called_once_with()
        self.assertFalse(w.preview_result.isVisible())
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 132)
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        self.minimize_main_with_popouts(popout, histogram)
        old_histogram = histogram._pixmap.cacheKey()
        w.viewer_uvc_last_analysis_time = 0.0
        worker.consumer(np.full((60, 80), 141, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 141)
        self.assertNotEqual(histogram._pixmap.cacheKey(), old_histogram)
        popout.close()
        self.app.processEvents()
        self.assertIs(w.viewer_uvc_worker, worker)
        self.assertTrue(w.viewer_uvc_histogram_window.isVisible())
        w.viewer_uvc_histogram_window.close()
        self.app.processEvents()
        self.assertIsNone(w.viewer_uvc_worker)

    def test_gray_statistics_match_numpy_pixel_statistics(self):
        rng = np.random.default_rng(533)
        samples = (
            np.array([[37]], dtype=np.uint8),
            np.full((3, 4), 255, dtype=np.uint8),
            np.array([[0, 20, 40, 255]], dtype=np.uint8),
            rng.integers(0, 256, (53, 62), dtype=np.uint8)[:, ::-2],
            np.array([[-15.2, 10.5, 127.2, 255.9, 1000.0]]),
        )
        for sample in samples:
            with self.subTest(shape=sample.shape, dtype=sample.dtype):
                stats, histogram = gray_image_analysis(sample)
                gray = np.clip(sample, 0, 255).astype(np.uint8).ravel()
                np.testing.assert_array_equal(histogram, np.bincount(gray, minlength=256))
                np.testing.assert_allclose(
                    [stats[key] for key in ('p1', 'p5', 'median', 'p95', 'p99')],
                    np.percentile(gray, [1, 5, 50, 95, 99]),
                )
                np.testing.assert_allclose(
                    [stats[key] for key in ('min', 'max', 'mean', 'std')],
                    [gray.min(), gray.max(), gray.mean(), gray.std()],
                )

    def test_single_uvc_recording_selects_fps_without_manual_setting(self):
        w = self.window
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
        self.assertIsNone(w.viewer_uvc_worker.fps)
        w.viewer_uvc_worker.consumer(np.full((60, 80), 31, np.uint8))
        w.consume_uvc_viewer_latest_frame()

        for reported, measured, expected in ((60.0, 39.5, 60.0), (0.0, 39.5, 39.5), (0.0, 0.0, 30.0)):
            with self.subTest(reported=reported, measured=measured):
                out = Path(self.temp.name) / str(expected)
                out.mkdir()
                w.make_output = lambda _mode: out
                w.viewer_uvc_actual_fps = reported
                w.viewer_uvc_output_fps = measured
                w.start_uvc_viewer_recording()
                self.assertTrue(w.stop_uvc_viewer_recording())
                manifest = json.loads((out / 'recording.json').read_text(encoding='utf-8'))
                self.assertEqual(manifest['recording_fps'], expected)
                self.assertEqual(manifest['reported_camera_fps'], reported)
                self.assertNotIn('requested_fps', manifest)
                self.assertTrue((out / manifest['received_fps_output']).is_file())
                video = cv2.VideoCapture(str(out / manifest['recording_output']))
                try:
                    self.assertAlmostEqual(video.get(cv2.CAP_PROP_FPS), expected, places=2)
                finally:
                    video.release()

    def test_single_uvc_reconnects_detached_windows_to_same_camera(self):
        w = self.window
        w.show()
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
            original = w.viewer_uvc_worker
            original.consumer(np.full((60, 80), 31, np.uint8))
            w.consume_uvc_viewer_latest_frame()
            w.open_uvc_video_window()
            w.open_uvc_histogram_window()
            popout = w.uvc_video_windows['Single UVC Statistic']
            histogram = w.viewer_uvc_histogram_window
            w.start_uvc_viewer_recording()
            recording = w.viewer_uvc_recording_worker
            w.change_page(w.FUNCTIONS.index('Serial Terminal'))
            other_page_result = object()
            w.current_result = other_page_result

            self.devices[original.index] = dict(index=original.index, name=original.camera_name, device_id='other-id')
            w.refresh_camera_devices()
            self.assertEqual(original.updated, (None, None))
            original.consumer(np.full((60, 80), 91, np.uint8))
            original.interrupt_stream()
            self.assertTrue(recording.wait(3000))
            self.app.processEvents()
            self.assertIsNone(w.viewer_uvc_recording_worker)
            manifest = json.loads((Path(self.temp.name) / 'recording.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['stop_reason'], 'Single UVC Statistic stream interrupted')
            self.assertTrue((Path(self.temp.name) / manifest['recording_output']).is_file())
            for window in (popout, histogram):
                self.assertTrue(window.isVisible())
                self.assertIn('Waiting to reconnect', window.image_label.text())
                self.assertIsNone(window._pixmap)
            self.assertTrue(w.viewer_uvc_stop_btn.isEnabled())
            self.assertFalse(w.viewer_uvc_capture_btn.isEnabled())

            w.refresh_camera_devices()
            self.assertIsNone(w.viewer_uvc_worker)
            new_index = len(self.devices)
            self.devices.append(dict(index=new_index, name=original.camera_name, device_id=original.camera_device_id))
            w.refresh_camera_devices_async()
            self.wait_for_camera_refresh()
            reconnected = w.viewer_uvc_worker
            self.assertIsNot(reconnected, original)
            self.assertEqual(reconnected.index, new_index)
            self.assertEqual(w.viewer_uvc_camera_combo.currentData(), new_index)
            reconnected.consumer(np.full((60, 80), 141, np.uint8))
            self.app.processEvents()
            self.assertIsNone(w.viewer_uvc_reconnect_device_id)
            self.assertIs(w.current_result, other_page_result)
            self.assertIs(w.uvc_video_windows['Single UVC Statistic'], popout)
            self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 141)
            self.assertIsNotNone(histogram._pixmap)
            self.assertIsNone(w.viewer_uvc_recording_worker)

    def test_single_fast_replug_before_interruption_keeps_selection_and_manifest(self):
        w = self.window
        w.show()
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
            old = w.viewer_uvc_worker
            old.consumer(np.full((60, 80), 21, np.uint8))
            self.app.processEvents()
            w.open_uvc_video_window()
            self.devices[old.index] = dict(index=old.index, name=old.camera_name, device_id='other')
            w.refresh_camera_devices()
            self.assertIsNone(w.viewer_uvc_camera_combo.currentData())
            self.devices.append(dict(index=4, name=old.camera_name, device_id=old.camera_device_id))
            w.refresh_camera_devices()
            old.interrupt_stream()
            w.refresh_camera_devices()  # same device signature as the preceding scan
            self.assertEqual(w.viewer_uvc_worker.index, 4)
            w.viewer_uvc_worker.consumer(np.full((60, 80), 111, np.uint8))
            self.app.processEvents()
            manifest = w.uvc_viewer_camera_manifest()
            self.assertEqual(manifest['camera_device_id'], old.camera_device_id)
            self.assertEqual(manifest['camera_index'], 4)
            popout = w.uvc_video_windows['Single UVC Statistic']
            self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 111)

    def test_single_histogram_only_reconnect_does_not_redisplay_old_frame(self):
        w = self.window
        w.show()
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_viewer()
            original = w.viewer_uvc_worker
            original.consumer(np.full((60, 80), 144, np.uint8))
            self.app.processEvents()
            w.open_uvc_histogram_window()
            original.interrupt_stream()
            w.viewer_uvc_show_fps_check.click()
            self.assertIsNone(w.preview_result._pixmap)
            self.assertIsNone(w.viewer_uvc_histogram_window._pixmap)
            w.refresh_camera_devices()
            w.viewer_uvc_worker.consumer(np.full((60, 80), 33, np.uint8))
            self.app.processEvents()
            self.assertEqual(w.preview_result._pixmap.toImage().pixelColor(0, 36).red(), 33)
            self.assertIsNotNone(w.viewer_uvc_histogram_window._pixmap)

    def test_single_uvc_can_cancel_pending_reconnect(self):
        w = self.window
        w.show()
        w.change_page(w.FUNCTIONS.index('Single UVC Statistic'))
        w.app_settings['camera_mirror']['camera_a'] = False
        with patch('thermal_toolkit.features.single_uvc.page.UvcCaptureThread', FakeCapture):
            for cancel in ('close', 'stop'):
                with self.subTest(cancel=cancel):
                    w.start_uvc_viewer()
                    original = w.viewer_uvc_worker
                    original.consumer(np.full((60, 80), 31, np.uint8))
                    w.consume_uvc_viewer_latest_frame()
                    w.open_uvc_video_window()
                    popout = w.uvc_video_windows['Single UVC Statistic']
                    original.interrupt_stream()
                    self.assertEqual(w.viewer_uvc_reconnect_device_id, original.camera_device_id)
                    if cancel == 'close':
                        popout.close()
                        self.app.processEvents()
                    else:
                        w.refresh_camera_devices()
                        self.assertIsNotNone(w.viewer_uvc_worker)
                        w.viewer_uvc_stop_btn.click()
                    w.refresh_camera_devices()
                    self.assertIsNone(w.viewer_uvc_reconnect_device_id)
                    self.assertIsNone(w.viewer_uvc_worker)
                    self.assertFalse(popout.isVisible())

    def test_algorithm_reconnects_on_same_signature_and_drops_old_results(self):
        w = self.window
        w.show()
        function = 'UVC Algorithm Compare'
        w.change_page(w.FUNCTIONS.index(function))
        w.uvc_pipeline_editor.set_stages([{'algorithm': 'gamma'}])
        with patch('thermal_toolkit.features.uvc_algorithm.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_camera()
            old = w.uvc_worker
            processed = QSignalSpy(w.uvc_processing_worker.frame_processed)
            old.consumer(np.full((60, 80), 35, np.uint8))
            self.assertTrue(processed.wait(2000))
            w.open_uvc_video_window()
            popout = w.uvc_video_windows[function]
            w.change_page(w.FUNCTIONS.index('Single Image Statistics'))
            sentinel = object()
            w.current_result = sentinel
            self.devices[old.index] = dict(index=old.index, name=old.camera_name, device_id='other')
            w.refresh_camera_devices()
            old.interrupt_stream()
            self.assertTrue(popout.isVisible())
            self.assertIn('Waiting to reconnect', popout.image_label.text())
            self.assertFalse(w.uvc_capture_btn.isEnabled())
            w.refresh_camera_devices()
            self.assertIsNone(w.uvc_worker)
            self.devices.append(dict(index=4, name=old.camera_name, device_id=old.camera_device_id))
            w.refresh_camera_devices()
            self.assertEqual(w.uvc_worker.index, 4)
            self.assertEqual(w.uvc_camera_combo.currentData(), 4)
            w.uvc_processing_worker.frame_processed.emit(processed[0][0])
            self.assertIsNone(popout._pixmap)
            self.assertFalse(w.uvc_capture_btn.isEnabled())
            processed = QSignalSpy(w.uvc_processing_worker.frame_processed)
            w.uvc_worker.consumer(np.full((60, 80), 145, np.uint8))
            self.assertTrue(processed.wait(2000))
            self.assertTrue(w.uvc_capture_btn.isEnabled())
            self.assertIs(w.current_result, sentinel)
            self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 145)
            w.uvc_worker.interrupt_stream()
            w.refresh_camera_devices()  # same ID and index
            self.assertIsNotNone(w.uvc_worker)
            popout.close()
            self.app.processEvents()
            w.refresh_camera_devices()
            self.assertIsNone(w.uvc_worker)
            self.assertIsNone(w.uvc_processing_worker)

    def test_algorithm_popout_updates_without_replacing_other_page_preview(self):
        w = self.window
        w.show()
        function_name = 'UVC Algorithm Compare'
        w.change_page(w.FUNCTIONS.index(function_name))
        w.uvc_pipeline_editor.set_stages([{'algorithm': 'gamma'}])
        with patch('thermal_toolkit.features.uvc_algorithm.page.UvcCaptureThread', FakeCapture):
            w.start_uvc_camera()
            worker = w.uvc_worker
            processed = QSignalSpy(w.uvc_processing_worker.frame_processed)
            worker.consumer(np.full((60, 80), 43, np.uint8))
            self.assertTrue(processed.wait(2000))
            w.open_uvc_video_window()
            popout = w.uvc_video_windows[function_name]
            original_updates = QSignalSpy(w.preview_original.image_changed)
            result_updates = QSignalSpy(w.preview_result.image_changed)
            worker.consumer(np.full((60, 80), 97, np.uint8))
            self.assertTrue(processed.wait(2000))
            self.assertEqual((len(original_updates), len(result_updates)), (0, 0))
            self.assertTrue(np.all(w.current_original == 97))
            self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 97)
            popout.close()
            self.app.processEvents()
            self.assertEqual(w.preview_original._pixmap.toImage().pixelColor(0, 36).red(), 97)
            self.assertEqual(w.preview_result._pixmap.toImage().pixelColor(0, 36).red(),
                             int(w.current_result[36, 0]))
            w.open_uvc_video_window()
            w.change_page(w.FUNCTIONS.index('Single Image Statistics'))
            self.minimize_main_with_popouts(popout)
            other_result = np.full((60, 80), 73, np.uint8)
            w.preview_result.set_array(other_result)
            w.current_result = other_result
            worker.consumer(np.full((60, 80), 121, np.uint8))
            self.assertTrue(processed.wait(2000))
            self.assertEqual(popout._pixmap.toImage().pixelColor(0, 36).red(), 121)
            self.assertIs(w.current_result, other_result)
            self.assertIs(w.uvc_worker, worker)
            popout.close()
            self.app.processEvents()
            self.assertIsNone(w.uvc_worker)
            self.assertIsNone(w.uvc_processing_worker)

    def test_close_waits_for_capture_and_processing_threads(self):
        w = self.window
        w.show()
        self.start_frames(2)
        capture = w.dual_uvc_workers()[0]
        capture.allow_stop = False
        processing_started = Event()
        allow_finish = Event()

        def process(*args, **kwargs):
            processing_started.set()
            allow_finish.wait(2)
            return {"revision": -1}

        with patch("thermal_toolkit.uvc.processing.process_uvc_pipeline_frame", process):
            worker = UvcProcessingThread(w)
            w.uvc_processing_worker = worker
            worker.start()
            worker.submit(np.zeros((2, 2), np.uint8), {"revision": -1})
            try:
                self.assertTrue(processing_started.wait(2))
                self.assertFalse(w.close())
                self.assertTrue(w.isVisible())
                self.assertIs(w.uvc_processing_worker, worker)
                self.assertIn(capture, w.dual_uvc_workers())
                capture.allow_stop = True
                self.assertFalse(w.close())
                self.assertTrue(w.isVisible())
                self.assertIs(w.uvc_processing_worker, worker)
            finally:
                capture.allow_stop = True
                allow_finish.set()
                worker.wait(2000)
            QTest.qWait(650)
            self.assertFalse(w.isVisible())
            self.assertIsNone(w.uvc_processing_worker)
            self.assertTrue(all(worker is None for worker in w.dual_uvc_workers()))

    def test_processing_revision_isolates_in_flight_cache_updates(self):
        started = Event()
        release = Event()
        worker = UvcProcessingThread()
        observations = []

        def process(frame, config, clahe_cache, fieldscale_states):
            observations.append((config["revision"], dict(clahe_cache), dict(fieldscale_states)))
            if config["revision"] == 1:
                started.set()
                release.wait(2)
            clahe_cache["last"] = config["revision"]
            fieldscale_states["last"] = config["revision"]
            return {"revision": config["revision"]}

        with patch("thermal_toolkit.uvc.processing.process_uvc_pipeline_frame", process):
            completed = QSignalSpy(worker.frame_processed)
            frame = np.zeros((2, 2), np.uint8)
            worker.set_config({"revision": 1})
            worker.start()
            worker.submit_frame(frame)
            try:
                self.assertTrue(started.wait(2))
                worker.set_config({"revision": 2})
                worker.submit_frame(frame)
                release.set()
                while len(completed) < 2:
                    self.assertTrue(completed.wait(2000))
                worker.submit_frame(frame)
                self.assertTrue(completed.wait(2000))
            finally:
                release.set()
                worker.stop()
                worker.wait(2000)
        self.assertEqual(observations, [(1, {}, {}), (2, {}, {}), (2, {"last": 2}, {"last": 2})])

    def test_waiting_for_camera_d_blocks_restart_until_finished(self):
        w = self.window
        self.start_frames(4)
        worker = w.dual_uvc_worker_d
        worker.allow_stop = False
        self.assertFalse(w.stop_dual_uvc_cameras(wait_ms=0))
        self.assertIs(w.dual_uvc_worker_d, worker)
        self.assertFalse(w.dual_uvc_start_btn.isEnabled())
        worker.allow_stop = True
        self.assertTrue(w.stop_dual_uvc_cameras(wait_ms=0))
        self.assertTrue(all(worker is None for worker in w.dual_uvc_workers()))

    def test_mirror_c_d_settings_round_trip_and_frame_behavior(self):
        from thermal_toolkit.core.settings import default_toolkit_settings, load_toolkit_settings, save_toolkit_settings
        from thermal_toolkit.ui.settings_dialog import ToolkitSettingsDialog
        settings = default_toolkit_settings()
        dialog = ToolkitSettingsDialog(settings)
        dialog.camera_c_mirror_check.setChecked(True)
        dialog.camera_d_mirror_check.setChecked(True)
        settings = dialog.current_settings()
        path = Path(self.temp.name) / 'settings.json'
        with patch('thermal_toolkit.core.settings.toolkit_settings_path', return_value=path):
            save_toolkit_settings(settings)
            restored = load_toolkit_settings()
        self.assertTrue(restored['camera_mirror']['camera_c'])
        self.assertTrue(restored['camera_mirror']['camera_d'])
        self.start_frames(4)
        self.window.app_settings = restored
        frame = np.arange(80 * 60, dtype=np.uint8).reshape(60, 80)
        for key in ('c', 'd'):
            self.window.handle_dual_uvc_frame(key, frame)
            np.testing.assert_array_equal(self.window.dual_uvc_get('frame', key), frame[:, ::-1])
        dialog.close()

    def test_four_long_custom_names_fit_windows_filename_limit(self):
        w = self.window
        self.start_frames(4)
        for key in w.CAMERA_KEYS:
            combo = w.dual_uvc_get('image_name', key)
            combo.setCurrentIndex(combo.findData('custom'))
            w.dual_uvc_get('custom_name', key).setText(key * 80)
        self.assertLessEqual(len(w.dual_uvc_overview_filename()), 244)
        w.capture_dual_uvc_pair()
        manifest = json.loads((Path(self.temp.name) / 'capture.json').read_text())
        self.assertTrue((Path(self.temp.name) / manifest['overview_output']).is_file())

    def test_closing_stops_all_four_cameras(self):
        w = self.window
        w.show()
        self.start_frames(4)
        workers = w.dual_uvc_workers()
        w.open_uvc_video_window()
        popout = w.uvc_video_windows['Dual UVC Compare']
        self.minimize_main_with_popouts(popout)
        w.close()
        self.assertFalse(popout.isVisible())
        self.assertTrue(all(not worker.running for worker in workers))
        w.close()
        self.assertTrue(all(worker is None for worker in w.dual_uvc_workers()))

    def test_real_encoder_single_pair_and_four_camera_paths(self):
        frames = [np.full((60, 80), value, np.uint8) for value in (30, 80, 130, 180)]
        for mode in ('single', 'pair', 'multi'):
            with self.subTest(mode=mode):
                path = Path(self.temp.name) / f'{mode}.avi'
                if mode == 'single':
                    worker = UvcViewerRecordingThread(path, 10)
                    worker.submit(frames[0], 1.0)
                    expected_size = (80, 60)
                elif mode == 'pair':
                    worker = UvcRecordingThread(path, 10)
                    worker.submit(frames[0], frames[1], 1.0)
                    expected_size = (160, 60)
                else:
                    worker = UvcRecordingThread(path, 10, labels=('A', 'B', 'C', 'D'))
                    worker.submit_frames(frames, 1.0)
                    expected_size = (160, 192)
                worker.stop(1.2)
                worker.run()
                self.assertIsNone(worker.error_message)
                self.assertEqual(worker.result_summary['written_frames'], 3)
                video = cv2.VideoCapture(str(path))
                try:
                    ok, decoded = video.read()
                    self.assertTrue(ok)
                    self.assertEqual((decoded.shape[1], decoded.shape[0]), expected_size)
                finally:
                    video.release()


if __name__ == '__main__':
    unittest.main()
