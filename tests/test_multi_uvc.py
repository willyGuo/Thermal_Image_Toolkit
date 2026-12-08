"""Multi-camera capture/export/lifecycle and real AVI encoder regression tests."""
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
import numpy as np

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PyQt5.QtTest import QSignalSpy, QTest
from thermal_toolkit.core.qt import QApplication, QThread, pyqtSignal
from thermal_toolkit.core.opencv import cv2
from thermal_toolkit.ui.main_window import ThermalRawToolkit
from thermal_toolkit.uvc.processing import UvcProcessingThread
from thermal_toolkit.uvc.recording import UvcRecordingThread, UvcViewerRecordingThread


class FakeCapture(QThread):
    frame_seen = pyqtSignal(float)
    camera_opened = pyqtSignal(int, int, int, float)
    status_changed = pyqtSignal(str)
    stream_interrupted = pyqtSignal(str)

    def __init__(self, index, width, height, fps, reconnect, parent, **kwargs):
        super().__init__(parent)
        self.index = index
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

    def update_camera_device(self, index, name=None):
        self.updated = (index, name)

    @staticmethod
    def _capture_mode_name(mode):
        return mode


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

    def test_single_uvc_histogram_keeps_stream_after_video_popout_closes(self):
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
        w.open_uvc_histogram_window()
        popout = w.uvc_video_windows['Single UVC Statistic']
        histogram = w.viewer_uvc_histogram_window
        w.change_page(w.FUNCTIONS.index('Serial Terminal'))
        self.minimize_main_with_popouts(popout, histogram)
        old_histogram = histogram._pixmap.cacheKey()
        w.viewer_uvc_last_analysis_time = 0.0
        worker.consumer(np.full((60, 80), 141, np.uint8))
        w.consume_uvc_viewer_latest_frame()
        self.assertEqual(popout._pixmap.toImage().pixelColor(0, 0).red(), 141)
        self.assertNotEqual(histogram._pixmap.cacheKey(), old_histogram)
        popout.close()
        self.app.processEvents()
        self.assertIs(w.viewer_uvc_worker, worker)
        self.assertTrue(w.viewer_uvc_histogram_window.isVisible())
        w.viewer_uvc_histogram_window.close()
        self.app.processEvents()
        self.assertIsNone(w.viewer_uvc_worker)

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
