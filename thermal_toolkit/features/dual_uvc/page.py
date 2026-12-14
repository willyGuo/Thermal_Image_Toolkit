"""Two to four independent UVC cameras, capture and recording."""
from datetime import datetime
from functools import lru_cache
import json
import re
import time
import numpy as np
from thermal_toolkit.algorithms.mapping import raw_to_display_u8, uvc_to_gray
from thermal_toolkit.core.constants import DEFAULT_UVC_CAPTURE_MODE, DEFAULT_UVC_FPS, DUAL_UVC_IMAGE_NAME_OPTIONS, UVC_RECONNECT_SECONDS
from thermal_toolkit.core.opencv import cv2
from thermal_toolkit.core.qt import QFormLayout, QGridLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QTimer, QVBoxLayout, QWidget, Qt
from thermal_toolkit.io.export import save_png, save_rgb_png
from thermal_toolkit.ui.widgets.groups import CollapsibleGroupBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from thermal_toolkit.ui.widgets.preview import PreviewLabel
from thermal_toolkit.uvc.buffer import LatestFrameBuffer
from thermal_toolkit.uvc.capture import UvcCaptureThread
from thermal_toolkit.uvc.recording import UvcRecordingThread


class DualUvcPageMixin:
    CAMERA_KEYS = ('a', 'b', 'c', 'd')

    def dual_uvc_get(self, field, key):
        return getattr(self, f'dual_uvc_{field}_{key}')

    def dual_uvc_set(self, field, key, value):
        setattr(self, f'dual_uvc_{field}_{key}', value)

    def dual_uvc_active_keys(self):
        return self.CAMERA_KEYS[:int(self.dual_uvc_count.currentData())]

    def dual_uvc_workers(self):
        return tuple(self.dual_uvc_get('worker', key) for key in self.CAMERA_KEYS)

    def build_dual_uvc_page(self):
        p, f = self._form_page()
        self.dual_uvc_note = QLabel('Select 2 to 4 cameras with different CAMERA_INDEX values. Each camera has its own capture thread. Capture and recording use the latest frames; cameras are not hardware synchronized.')
        self.dual_uvc_note.setWordWrap(True)
        f.addRow(self.dual_uvc_note)
        self.dual_uvc_count = FocusWheelComboBox()
        for count in (2, 3, 4):
            self.dual_uvc_count.addItem(str(count), count)
        f.addRow('Camera Count', self.dual_uvc_count)
        for index, key in enumerate(self.CAMERA_KEYS):
            group = CollapsibleGroupBox(f'UVC Camera {key.upper()}')
            group.setObjectName('dualUvcCameraGroup')
            form = QFormLayout(group)
            form.setContentsMargins(12, 34, 12, 12)
            combo = FocusWheelComboBox()
            for name, tag in DUAL_UVC_IMAGE_NAME_OPTIONS:
                combo.addItem(name, tag)
            combo.addItem('Custom...', 'custom')
            combo.setCurrentIndex(min(index, len(DUAL_UVC_IMAGE_NAME_OPTIONS) - 1))
            custom = QLineEdit()
            custom.setPlaceholderText(f'Enter a name (default: Image {key.upper()})')
            custom.setMaxLength(80)
            field = QWidget()
            layout = QVBoxLayout(field)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(combo)
            layout.addWidget(custom)
            camera = FocusWheelComboBox()
            status = QLabel(f'Camera {key.upper()} stopped')
            status.setWordWrap(True)
            form.addRow('Image Name', field)
            form.addRow('CAMERA_INDEX', camera)
            form.addRow('Status', status)
            for name, widget in (('group', group), ('image_name', combo), ('custom_name', custom), ('camera', camera), ('status', status)):
                self.dual_uvc_set(name, key, widget)
            f.addRow(group)
            camera.currentIndexChanged.connect(self.dual_uvc_setting_changed)
            combo.currentIndexChanged.connect(self.dual_uvc_image_name_changed)
            custom.textChanged.connect(self.dual_uvc_image_name_changed)
        for key, parent in (('c', self.preview_original_container), ('d', self.preview_result_container)):
            container = QWidget()
            layout = QVBoxLayout(container)
            layout.setContentsMargins(0, 0, 0, 0)
            caption = QLabel()
            caption.setAlignment(Qt.AlignCenter)
            caption.setStyleSheet(self.preview_original_caption.styleSheet())
            preview = PreviewLabel(f'Camera {key.upper()}')
            preview.setMinimumSize(180, 100)
            preview.double_clicked.connect(self.open_uvc_video_window)
            layout.addWidget(caption)
            layout.addWidget(preview, 1)
            parent.layout().addWidget(container, 1)
            self.dual_uvc_set('preview_container', key, container)
            self.dual_uvc_set('preview_caption', key, caption)
            self.dual_uvc_set('preview', key, preview)
        controls = QWidget()
        layout = QGridLayout(controls)
        layout.setContentsMargins(0, 0, 0, 0)
        for attr, text, callback, row, col, span in (
            ('start', 'Start Cameras', self.start_dual_uvc_cameras, 0, 0, 1),
            ('stop', 'Stop Cameras', self.stop_dual_uvc_cameras, 0, 1, 1),
            ('capture', 'Capture Pair', self.capture_dual_uvc_pair, 1, 0, 2),
            ('record_start', 'Start Recording', self.start_dual_uvc_recording, 2, 0, 1),
            ('record_stop', 'Stop Recording', self.stop_dual_uvc_recording, 2, 1, 1),
            ('refresh', 'Refresh Cameras', self.refresh_camera_devices, 3, 0, 2),
        ):
            button = QPushButton(text)
            if attr in ('start', 'record_start'):
                button.setObjectName('startButton')
            elif attr in ('stop', 'record_stop'):
                button.setObjectName('stopButton')
            elif attr == 'capture':
                button.setObjectName('captureButton')
            button.clicked.connect(callback)
            setattr(self, f'dual_uvc_{attr}_btn', button)
            layout.addWidget(button, row, col, 1, span)
        layout.addWidget(self.create_uvc_preview_on_top_checkbox(), 4, 0, 1, 2)
        f.insertRow(2, controls)
        self.stack.addWidget(p)
        self.dual_uvc_count.currentIndexChanged.connect(self.dual_uvc_count_changed)
        self.resolution_combo.currentIndexChanged.connect(self.dual_uvc_setting_changed)
        self.dual_uvc_count_changed()

    def dual_uvc_image_names(self):
        names = []
        for key in self.dual_uvc_active_keys():
            combo = self.dual_uvc_get('image_name', key)
            custom = self.dual_uvc_get('custom_name', key)
            names.append((custom.text().strip() or f'Image {key.upper()}') if combo.currentData() == 'custom' else combo.currentText())
        return tuple(names)

    def dual_uvc_image_file_tags(self):
        tags, used = [], set()
        for key, name in zip(self.dual_uvc_active_keys(), self.dual_uvc_image_names()):
            tag = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .') or f'Image {key.upper()}'
            # Windows file names are case insensitive; preserve every camera output.
            candidate = tag
            while candidate.casefold() in used:
                candidate += f'_{key.upper()}'
            used.add(candidate.casefold())
            tags.append(candidate)
        return tuple(tags)

    def dual_uvc_count_changed(self, _index=None):
        active = self.dual_uvc_active_keys()
        for key in self.CAMERA_KEYS:
            self.dual_uvc_get('group', key).setVisible(key in active)
        self.dual_uvc_capture_btn.setText('Capture Pair' if len(active) == 2 else 'Capture All')
        self.dual_uvc_image_name_changed()
        self.update_dual_uvc_button_states()
        self.dual_uvc_setting_changed()

    def update_dual_uvc_preview_layout(self):
        visible = self.current_function_index() == len(self.FUNCTIONS) - 3
        size = (180, 100) if visible and len(self.dual_uvc_active_keys()) > 2 else (360, 200)
        self.preview_original.setMinimumSize(*size)
        self.preview_result.setMinimumSize(*size)
        for key in ('c', 'd'):
            self.dual_uvc_get('preview_container', key).setVisible(visible and key in self.dual_uvc_active_keys())

    def dual_uvc_image_name_changed(self, _index=None):
        for key in self.CAMERA_KEYS:
            self.dual_uvc_get('custom_name', key).setVisible(self.dual_uvc_get('image_name', key).currentData() == 'custom')
        for key, name in zip(self.dual_uvc_active_keys(), self.dual_uvc_image_names()):
            self.dual_uvc_get('group', key).setTitle(f'UVC Camera {key.upper()} - {name}')
            if self.dual_uvc_get('worker', key) is None and key not in self.dual_uvc_reconnect_ids:
                self.dual_uvc_get('status', key).setText(f'{name} (Camera {key.upper()}) stopped')
            if key in ('c', 'd'):
                self.dual_uvc_get('preview', key).set_title(name)
                self.dual_uvc_get('preview_caption', key).setText(name)
        if self.current_function_index() == len(self.FUNCTIONS) - 3:
            for preview, caption, name in zip((self.preview_original, self.preview_result), (self.preview_original_caption, self.preview_result_caption), self.dual_uvc_image_names()):
                preview.set_title(name)
                caption.setText(name)
        self.update_dual_uvc_preview_layout()
        self.update_uvc_video_window('Dual UVC Compare')

    def dual_uvc_setting_changed(self, _index=None):
        if not self.dual_uvc_reconnect_ids and any(worker is not None for worker in self.dual_uvc_workers()):
            self.start_dual_uvc_cameras()

    def dual_uvc_frames(self):
        return tuple(self.dual_uvc_get('frame', key) for key in self.dual_uvc_active_keys())

    def dual_uvc_frames_ready(self):
        if self.dual_uvc_reconnect_ids:
            return False
        return all(self.dual_uvc_get('worker', key) is not None and self.dual_uvc_get('frame', key) is not None for key in self.dual_uvc_active_keys())

    def update_dual_uvc_button_states(self):
        reconnecting = bool(self.dual_uvc_reconnect_ids)
        running = reconnecting or any(worker is not None for worker in self.dual_uvc_workers())
        ready = self.dual_uvc_frames_ready()
        recording = self.dual_uvc_recording_worker is not None
        self.dual_uvc_count.setEnabled(not running and not recording)
        self.dual_uvc_refresh_btn.setEnabled(not recording)
        for key in self.CAMERA_KEYS:
            self.dual_uvc_get('camera', key).setEnabled(not recording and not reconnecting)
            for field in ('image_name', 'custom_name'):
                self.dual_uvc_get(field, key).setEnabled(not recording)
        self.dual_uvc_start_btn.setEnabled(not running and not recording)
        self.dual_uvc_stop_btn.setEnabled(running)
        self.dual_uvc_capture_btn.setEnabled(ready)
        self.dual_uvc_record_start_btn.setEnabled(ready and not recording)
        self.dual_uvc_record_stop_btn.setEnabled(recording and self.dual_uvc_recording_stop_reason is None)

    def start_dual_uvc_cameras(self, _checked=False):
        if self._closing:
            return
        if cv2 is None:
            QMessageBox.critical(self, 'Camera Error', 'OpenCV not installed. pip install opencv-python')
            return
        keys = self.dual_uvc_active_keys()
        infos = [self.selected_camera_info(self.dual_uvc_get('camera', key)) for key in keys]
        if any(info['index'] is None for info in infos):
            QMessageBox.warning(self, 'Camera Disconnected', 'Select a connected camera for every active slot.')
            return
        if len({info['index'] for info in infos}) != len(infos):
            self.stop_dual_uvc_cameras(log_message=False)
            QMessageBox.warning(self, 'Duplicate Camera Index', 'All active cameras must use different CAMERA_INDEX values.')
            return
        if not self.stop_dual_uvc_cameras(log_message=False):
            self.dual_uvc_restart_when_stopped = True
            self.log.append('Previous UVC threads are still stopping; cameras will restart afterward.')
            return
        self.dual_uvc_restart_when_stopped = False
        for preview in (self.preview_original, self.preview_result, self.dual_uvc_preview_c, self.dual_uvc_preview_d):
            preview.set_array(None)
        self.dual_uvc_display_timer.start()
        self.log.append(f'Starting UVC comparison: {len(keys)} cameras')
        for key, info in zip(keys, infos):
            self.open_dual_uvc_camera(key, info)
        self.update_dual_uvc_button_states()

    def reset_dual_uvc_stream(self, key):
        self.dual_uvc_get('buffer', key).clear()
        for field, value in (('frame', None), ('buffer_sequence', 0), ('frame_time', 0.0),
                             ('actual_fps', 0.0), ('output_fps', 0.0)):
            self.dual_uvc_set(field, key, value)
        self.dual_uvc_get('fps_counter', key).reset()

    def open_dual_uvc_camera(self, key, info):
        self.reset_dual_uvc_stream(key)
        worker = UvcCaptureThread(
            info['index'], self.width, self.height, int(DEFAULT_UVC_FPS), UVC_RECONNECT_SECONDS,
            self, frame_consumer=self.dual_uvc_get('buffer', key).submit,
            capture_mode=DEFAULT_UVC_CAPTURE_MODE, camera_device_id=info['device_id'], camera_name=info['name'],
        )
        worker.camera_opened.connect(self.handle_dual_uvc_camera_opened)
        worker.status_changed.connect(self.handle_dual_uvc_status)
        worker.stream_interrupted.connect(self.handle_dual_uvc_stream_interrupted)
        worker.finished.connect(self.handle_dual_uvc_worker_finished)
        worker.finished.connect(worker.deleteLater)
        self.dual_uvc_set('worker', key, worker)
        self.dual_uvc_get('status', key).setText(f'Opening {info["name"]} (Camera {key.upper()}, index {info["index"]})...')
        worker.start()

    def reconnect_dual_uvc_camera(self, key, info):
        if self.dual_uvc_get('worker', key) is not None:
            return
        self.open_dual_uvc_camera(key, info)

    def stop_dual_uvc_cameras(self, _checked=False, log_message=True, wait_ms=2000):
        self.dual_uvc_restart_when_stopped = False
        for key in self.dual_uvc_reconnect_ids:
            self.dual_uvc_set('waiting_frame', key, None)
        self.dual_uvc_reconnect_ids.clear()
        self.close_uvc_video_window('Dual UVC Compare')
        self.dual_uvc_display_timer.stop()
        recording_stopped = self.stop_dual_uvc_recording(
            reason='UVC cameras stopped', log_message=log_message, wait_ms=wait_ms)
        workers = self.dual_uvc_workers()
        for worker in workers:
            if worker is not None:
                worker.stop()
        all_stopped = True
        for key, worker in zip(self.CAMERA_KEYS, workers):
            if worker is not None:
                if worker.wait(wait_ms):
                    if self.dual_uvc_get('worker', key) is worker:
                        self.dual_uvc_set('worker', key, None)
                else:
                    all_stopped = False
        if not all_stopped:
            for field in ('start', 'stop', 'capture', 'record_start', 'record_stop'):
                getattr(self, f'dual_uvc_{field}_btn').setEnabled(False)
            self.log.append('UVC capture threads are still stopping.')
            return False
        for key, name in zip(self.dual_uvc_active_keys(), self.dual_uvc_image_names()):
            self.dual_uvc_set('actual_fps', key, 0.0)
            self.dual_uvc_get('status', key).setText(f'{name} (Camera {key.upper()}) stopped')
        self.update_dual_uvc_button_states()
        if any(worker is not None for worker in workers) and log_message:
            self.log.append('UVC cameras stopped')
        return recording_stopped

    def dual_uvc_sender_key(self):
        worker = self.sender()
        return next((key for key in self.CAMERA_KEYS if worker is not None and worker is self.dual_uvc_get('worker', key)), None)

    def handle_dual_uvc_camera_opened(self, camera_index, width, height, fps):
        key = self.dual_uvc_sender_key()
        if key is None:
            return
        self.dual_uvc_set('actual_fps', key, float(fps))
        self.dual_uvc_get('status', key).setText(f'Camera {key.upper()}: index {camera_index}, {width}x{height}, reported {fps:.1f} FPS')

    def handle_dual_uvc_status(self, message):
        key = self.dual_uvc_sender_key()
        if key is not None:
            self.dual_uvc_get('status', key).setText(message)

    def handle_dual_uvc_stream_interrupted(self, message):
        key = self.dual_uvc_sender_key()
        if self._closing or key is None or not self.dual_uvc_display_timer.isActive():
            return
        device_id = self.stable_camera_id(self.sender())
        self.dual_uvc_reconnect_ids[key] = device_id
        status = 'Waiting to reconnect' if device_id else 'Disconnected - restart cameras'
        self.dual_uvc_get('status', key).setText(f'Camera {key.upper()}: {status}')
        self.log.append(f'Camera {key.upper()}: {message} {status}')

        # The placeholder is only for display. Captures and recordings require
        # fresh frames from every slot, including the one being reopened.
        frame = self.dual_uvc_get('frame', key)
        shape = frame.shape if frame is not None else (self.height, self.width)
        tile = self.dual_uvc_waiting_tile(shape, status)
        self.dual_uvc_set('waiting_frame', key, tile)
        # A late delivery from an unplugged device belongs to the old buffer.
        self.dual_uvc_set('buffer', key, LatestFrameBuffer())
        self.reset_dual_uvc_stream(key)
        if self.current_function_index() == self.FUNCTIONS.index('Dual UVC Compare'):
            self.dual_uvc_preview_for_key(key).set_array(tile)
            if key == 'a':
                self.current_original = None
            elif key == 'b':
                self.current_result = None
        if self.dual_uvc_recording_stop_reason is None:
            self.stop_dual_uvc_recording(reason=f'Camera {key.upper()} stream interrupted', wait_ms=0)
        self.update_dual_uvc_button_states()
        self.update_uvc_video_window('Dual UVC Compare')

    def dual_uvc_preview_frame(self, key):
        return self.dual_uvc_get('waiting_frame' if key in self.dual_uvc_reconnect_ids else 'frame', key)

    @staticmethod
    @lru_cache(maxsize=4)
    def dual_uvc_waiting_tile(shape, status):
        tile = np.zeros(shape, dtype=np.uint8)
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = min(0.75, shape[1] * 0.85 / cv2.getTextSize(status, font, 1, 1)[0][0])
        width, height = cv2.getTextSize(status, font, scale, 1)[0]
        cv2.putText(tile, status, ((shape[1] - width) // 2, (shape[0] + height) // 2),
                    font, scale, 210, 1, cv2.LINE_AA)
        tile.setflags(write=False)
        return tile

    def consume_dual_uvc_latest_frames(self):
        updated = False
        for key in self.dual_uvc_active_keys():
            frame, sequence, timestamp = self.dual_uvc_get('buffer', key).take_latest(
                self.dual_uvc_get('buffer_sequence', key)
            )
            if frame is not None and self.dual_uvc_get('worker', key) is not None:
                self.dual_uvc_set('buffer_sequence', key, sequence)
                self.handle_dual_uvc_frame(key, frame, timestamp, submit_recording=False)
                updated = True
        if updated:
            self.submit_dual_uvc_recording_pair()
            self.update_uvc_video_window('Dual UVC Compare')

    def dual_uvc_preview_for_key(self, key):
        if key == 'a':
            return self.preview_original
        if key == 'b':
            return self.preview_result
        return self.dual_uvc_get('preview', key)

    def handle_dual_uvc_frame(self, key, frame, frame_time=None, submit_recording=True):
        if key not in self.dual_uvc_active_keys():
            return
        if key in self.dual_uvc_reconnect_ids:
            del self.dual_uvc_reconnect_ids[key]
            self.dual_uvc_set('waiting_frame', key, None)
            self.log.append(f'Camera {key.upper()} reconnected')
        gray = uvc_to_gray(frame)
        display = gray.copy() if gray.dtype == np.uint8 else raw_to_display_u8(gray, self.raw_max)
        if self.app_settings['camera_mirror'].get(f'camera_{key}', False):
            display = np.ascontiguousarray(display[:, ::-1])
        now = time.perf_counter() if frame_time is None else float(frame_time)
        self.dual_uvc_set('frame', key, display)
        self.dual_uvc_set('frame_time', key, now)
        self.dual_uvc_set('output_fps', key, self.dual_uvc_get('fps_counter', key).frame(now))
        self.dual_uvc_get('status', key).setText(f'Camera {key.upper()} {display.shape[1]}x{display.shape[0]} | Output FPS {self.dual_uvc_get("output_fps", key):.1f}')
        if self.current_function_index() == len(self.FUNCTIONS) - 3:
            self.dual_uvc_preview_for_key(key).set_array(display)
            if key == 'a':
                self.current_original = display
            elif key == 'b':
                self.current_result = display
        if submit_recording:
            self.submit_dual_uvc_recording_pair()
            self.update_uvc_video_window('Dual UVC Compare')
        self.update_dual_uvc_button_states()

    def submit_dual_uvc_recording_pair(self):
        worker = self.dual_uvc_recording_worker
        if worker is not None and worker.isRunning() and self.dual_uvc_frames_ready():
            worker.submit_frames(self.dual_uvc_frames(), time.perf_counter())

    def handle_dual_uvc_worker_finished(self):
        key = self.dual_uvc_sender_key()
        if key is None:
            return
        self.dual_uvc_set('worker', key, None)
        if key in self.dual_uvc_reconnect_ids:
            return
        self.dual_uvc_get('status', key).setText(f'Camera {key.upper()} stopped')
        self.stop_dual_uvc_recording(reason='A UVC capture thread finished', wait_ms=0)
        self.update_dual_uvc_button_states()
        if not self.dual_uvc_reconnect_ids and all(worker is None for worker in self.dual_uvc_workers()):
            self.close_uvc_video_window('Dual UVC Compare')
            self.dual_uvc_display_timer.stop()
            if self.dual_uvc_restart_when_stopped:
                self.dual_uvc_restart_when_stopped = False
                QTimer.singleShot(0, self.start_dual_uvc_cameras)

    def dual_uvc_labels(self):
        return self.dual_uvc_image_names()

    def dual_uvc_overview_filename(self):
        tags = self.dual_uvc_image_file_tags()
        # Four custom names may exceed the Windows filename component limit.
        limit = (240 - 4 * (len(tags) - 1)) // len(tags)
        return '_vs_'.join(tag[:limit] for tag in tags) + '.png'

    def save_dual_uvc_overview(self, path):
        if not self.dual_uvc_frames_ready():
            raise ValueError('All active UVC frames are required for overview.')
        canvas = UvcRecordingThread.compose_multi_frame(self.dual_uvc_frames(), self.dual_uvc_labels())
        save_rgb_png(path, cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))

    def dual_uvc_camera_manifest(self):
        result = {'camera_count': len(self.dual_uvc_active_keys())}
        for key, name, tag, frame in zip(self.dual_uvc_active_keys(), self.dual_uvc_image_names(), self.dual_uvc_image_file_tags(), self.dual_uvc_frames()):
            info = self.selected_camera_info(self.dual_uvc_get('camera', key))
            result[f'camera_{key}'] = {'image_name': name, 'image_name_file_tag': tag, 'camera_index': info['index'], 'camera_name': info['name'], 'camera_device_id': info['device_id'], 'capture_mode': DEFAULT_UVC_CAPTURE_MODE, 'selected_capture_mode': getattr(self.dual_uvc_get('worker', key), 'selected_capture_mode', None), 'requested_fps': int(DEFAULT_UVC_FPS), 'reported_fps': round(self.dual_uvc_get('actual_fps', key), 3), 'resolution': {'width': int(frame.shape[1]), 'height': int(frame.shape[0])}}
        times = [self.dual_uvc_get('frame_time', key) for key in self.dual_uvc_active_keys()]
        result['software_pair_delta_ms'] = round((max(times) - min(times)) * 1000.0, 3)
        return result

    def capture_dual_uvc_pair(self):
        if not self.dual_uvc_frames_ready():
            QMessageBox.information(self, 'No UVC Frames', 'Start all selected cameras and wait for their frames.')
            return
        out = self.make_output('dual_uvc_compare')
        tags = self.dual_uvc_image_file_tags()
        manifest = {'format_version': 2, 'mode': 'dual_uvc_compare', 'captured_at': datetime.now().astimezone().isoformat(timespec='seconds'), 'pairing': 'latest-frame software pairing; not hardware synchronized', **self.dual_uvc_camera_manifest()}
        for key, tag, frame in zip(self.dual_uvc_active_keys(), tags, self.dual_uvc_frames()):
            path = out / f'camera_{tag}.png'
            save_png(path, frame)
            manifest[f'camera_{key}_output'] = path.name
            self.log.append(f'Saved UVC Camera {key.upper()}: {path}')
        overview = out / self.dual_uvc_overview_filename()
        self.save_dual_uvc_overview(overview)
        manifest['overview_output'] = overview.name
        with open(out / 'capture.json', 'w', encoding='utf-8') as destination:
            json.dump(manifest, destination, ensure_ascii=False, indent=2)
        with open(out / 'capture_summary.txt', 'w', encoding='utf-8') as summary:
            summary.write(f"Captured: {manifest['captured_at']}\n")
            for key in self.dual_uvc_active_keys():
                camera = manifest[f'camera_{key}']
                summary.write(f"{camera['image_name']}: {camera['camera_name']}, index {camera['camera_index']}, {camera['resolution']['width']}x{camera['resolution']['height']}, requested {camera['capture_mode']}, selected {camera['selected_capture_mode']}\n")
            summary.write(f"Software pair delta: {manifest['software_pair_delta_ms']:.3f} ms\n")
            summary.write(f'Overview: {overview.name}\n')
        self.log.append(f'Saved UVC overview: {overview}')
