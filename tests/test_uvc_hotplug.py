"""Exercise the real capture loop with scripted camera handles and no hardware."""
import unittest
from threading import Event
from unittest.mock import Mock, patch

import numpy as np

from thermal_toolkit.core.constants import CAMERA_INDEX_OPTIONS
from thermal_toolkit.core.opencv import cv2
from thermal_toolkit.uvc.capture import UvcCaptureThread
from thermal_toolkit.uvc.devices import CameraEnumerationThread, enumerate_camera_devices


def fake_camera(worker, *reads):
    camera = Mock()
    camera.isOpened.return_value = True
    camera.get.side_effect = lambda prop: (
        cv2.VideoWriter_fourcc(*'MJPG') if prop == cv2.CAP_PROP_FOURCC else 30
    )
    steps = iter(reads)

    def read():
        value = next(steps, worker.stop)
        if callable(value):
            value = value()
        if value is None:
            return False, None
        return True, np.full((2, 2), value, np.uint8)

    camera.read.side_effect = read
    return camera


class CaptureHotplugTests(unittest.TestCase):
    def setUp(self):
        self.frames = []
        self.interruptions = []
        self.worker = UvcCaptureThread(
            2, 2, 2, 30, 5.0, camera_device_id='usb-b',
            frame_consumer=lambda frame: self.frames.append(int(frame[0, 0])),
        )
        self.worker.stream_interrupted.connect(self.interruptions.append)

    def test_streaming_handle_survives_renumbering(self):
        def renumber():
            self.worker.update_camera_device(1, 'Thermal')
            return 20

        camera = fake_camera(self.worker, 10, renumber, 30)
        with patch.object(self.worker, '_open_capture', return_value=camera) as open_camera:
            self.worker.run()
        open_camera.assert_called_once()
        self.assertEqual(self.worker.camera_index, 1)
        self.assertEqual(self.frames, [10, 20, 30])
        self.assertEqual(self.interruptions, [])
        camera.release.assert_called_once()

    def test_renumbering_during_open_and_first_read_discards_stale_handles(self):
        def renumber():
            self.worker.update_camera_device(0)
            return 20

        cameras = [fake_camera(self.worker, 30), fake_camera(self.worker, renumber),
                   fake_camera(self.worker, 10)]
        attempts = []

        def open_camera(mode, index):
            attempts.append(index)
            if index == 2:
                self.worker.update_camera_device(1)
            return cameras[index]

        with patch.object(self.worker, '_open_capture', open_camera):
            self.worker.run()
        self.assertEqual(attempts, [2, 1, 0])
        cameras[2].read.assert_not_called()
        for camera in cameras:
            camera.release.assert_called_once()
        self.assertEqual(self.frames, [30])
        self.assertEqual(self.interruptions, [])

    def test_removal_is_not_masked_by_fast_replug(self):
        def replug():
            self.worker.update_camera_device(None)
            self.worker.update_camera_device(2)
            return 20

        self.assert_interrupted_once(replug)

    def test_removal_invalidates_preview_before_blocked_read_returns(self):
        entered, release = Event(), Event()

        def slow_read():
            entered.set()
            release.wait(3)
            return 20

        camera = fake_camera(self.worker, 10, slow_read)
        with patch.object(self.worker, '_open_capture', return_value=camera):
            self.worker.start()
            try:
                self.assertTrue(entered.wait(1))
                self.worker.update_camera_device(None)
                self.assertEqual(len(self.interruptions), 1)
                camera.release.assert_not_called()
            finally:
                release.set()
                self.assertTrue(self.worker.wait(2000))
        camera.release.assert_called_once()
        self.assertEqual(self.frames, [10])
        self.assertEqual(len(self.interruptions), 1)

    def test_forced_reconnect_interrupts_established_stream(self):
        self.assert_interrupted_once(self.worker.force_reconnect)

    def test_persistent_read_errors_interrupt_established_stream(self):
        with patch('thermal_toolkit.uvc.capture.time.perf_counter', side_effect=[1.0, 2.0, 7.0]):
            self.assert_interrupted_once(None, None)

    def assert_interrupted_once(self, *reads):
        camera = fake_camera(self.worker, 10, *reads)
        with patch.object(self.worker, '_open_capture', return_value=camera) as open_camera:
            self.worker.run()
        self.assertEqual(self.frames, [10])
        self.assertEqual(len(self.interruptions), 1)
        open_camera.assert_called_once()
        camera.release.assert_called_once()


class CameraEnumerationTests(unittest.TestCase):
    def test_scan_failure_is_not_a_device_list_change(self):
        with patch('thermal_toolkit.uvc.devices.QCameraInfo') as info:
            info.availableCameras.side_effect = RuntimeError('scan failed')
            scan = CameraEnumerationThread(enumerate_camera_devices)
            scan.run()
        self.assertIsNone(scan.devices)
        self.assertEqual(scan.error_message, 'scan failed')

    def test_index_fallback_when_qt_multimedia_unavailable(self):
        with patch('thermal_toolkit.uvc.devices.QCameraInfo', None):
            devices = enumerate_camera_devices()
        self.assertEqual([device['device_id'] for device in devices],
                         [f'camera-index:{index}' for index in CAMERA_INDEX_OPTIONS])


if __name__ == '__main__':
    unittest.main()
