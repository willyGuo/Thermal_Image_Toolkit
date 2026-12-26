"""features / single_uvc / page."""
from datetime import datetime
import json
import numpy as np
import time
from thermal_toolkit.algorithms.mapping import raw_to_display_u8, uvc_to_gray
from thermal_toolkit.analysis.statistics import gray_image_analysis
from .gray_stats import GRAY_FIELDS, format_gray_statistics
from thermal_toolkit.core.constants import DEFAULT_UVC_CAPTURE_MODE, UVC_RECONNECT_SECONDS, UVC_VIEWER_ANALYSIS_INTERVAL_SECONDS
from thermal_toolkit.core.opencv import cv2
from thermal_toolkit.core.qt import QGridLayout, QLabel, QMessageBox, QPushButton, QSizePolicy, QTimer, QVBoxLayout, QWidget, Qt
from thermal_toolkit.io.export import save_png, save_rgb_png
from thermal_toolkit.reports.histogram import render_gray_histogram_rgb, save_histogram_excel
from thermal_toolkit.ui.widgets.groups import CollapsibleGroupBox, QualityScoreCheckBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from thermal_toolkit.ui.widgets.preview import PreviewLabel
from thermal_toolkit.uvc.capture import UvcCaptureThread

class SingleUvcPageMixin:
    """features / single_uvc / page behavior composed by the main window."""

    def build_single_uvc_page(self):
        p, f = self._form_page()
        self.viewer_uvc_note = QLabel('Clean UVC live view using Auto Detect. Double-click the image or Histogram to open a resizable analysis window.')
        self.viewer_uvc_note.setWordWrap(True)
        self.viewer_uvc_note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.viewer_uvc_note.setMaximumHeight(72)
        self.viewer_uvc_note.setStyleSheet('color:#c8d0d9; background:#292d33; border-left:3px solid #79afd3; border-radius:5px; padding:8px;')
        self.viewer_uvc_camera_combo = FocusWheelComboBox()
        self.viewer_uvc_start_btn = QPushButton('Start Camera')
        self.viewer_uvc_start_btn.setObjectName('startButton')
        self.viewer_uvc_start_btn.clicked.connect(self.start_uvc_viewer)
        self.viewer_uvc_stop_btn = QPushButton('Stop Camera')
        self.viewer_uvc_stop_btn.setObjectName('stopButton')
        self.viewer_uvc_stop_btn.clicked.connect(self.stop_uvc_viewer)
        self.viewer_uvc_stop_btn.setEnabled(False)
        self.viewer_uvc_capture_btn = QPushButton('Capture')
        self.viewer_uvc_capture_btn.setObjectName('captureButton')
        self.viewer_uvc_capture_btn.clicked.connect(self.capture_uvc_viewer)
        self.viewer_uvc_capture_btn.setEnabled(False)
        self.viewer_uvc_record_start_btn = QPushButton('Start Recording')
        self.viewer_uvc_record_start_btn.setObjectName('startButton')
        self.viewer_uvc_record_start_btn.clicked.connect(self.start_uvc_viewer_recording)
        self.viewer_uvc_record_start_btn.setEnabled(False)
        self.viewer_uvc_record_stop_btn = QPushButton('Stop Recording')
        self.viewer_uvc_record_stop_btn.setObjectName('stopButton')
        self.viewer_uvc_record_stop_btn.clicked.connect(self.stop_uvc_viewer_recording)
        self.viewer_uvc_record_stop_btn.setEnabled(False)
        self.viewer_uvc_refresh_btn = QPushButton('Refresh Cameras')
        self.viewer_uvc_refresh_btn.clicked.connect(self.refresh_camera_devices)
        self.viewer_uvc_show_fps_check = QualityScoreCheckBox('Show FPS')
        self.viewer_uvc_show_fps_check.setChecked(True)
        self.viewer_uvc_show_fps_check.setToolTip('Show measured preview FPS in the image, captures and recordings. Gray statistics use the image without text.')
        self.viewer_uvc_show_fps_check.toggled.connect(self.on_uvc_viewer_show_fps_changed)
        viewer_controls = QWidget()
        viewer_controls_layout = QGridLayout(viewer_controls)
        viewer_controls_layout.setContentsMargins(0, 0, 0, 0)
        viewer_controls_layout.addWidget(self.viewer_uvc_start_btn, 0, 0)
        viewer_controls_layout.addWidget(self.viewer_uvc_stop_btn, 0, 1)
        viewer_controls_layout.addWidget(self.viewer_uvc_capture_btn, 1, 0, 1, 2)
        viewer_controls_layout.addWidget(self.viewer_uvc_record_start_btn, 2, 0)
        viewer_controls_layout.addWidget(self.viewer_uvc_record_stop_btn, 2, 1)
        viewer_controls_layout.addWidget(self.viewer_uvc_refresh_btn, 3, 0, 1, 2)
        viewer_controls_layout.addWidget(self.viewer_uvc_show_fps_check, 4, 0, 1, 2)
        viewer_controls_layout.addWidget(self.create_uvc_preview_on_top_checkbox(), 5, 0, 1, 2)
        self.viewer_uvc_status = QLabel('Camera stopped')
        self.viewer_uvc_status.setWordWrap(True)
        self.viewer_uvc_status.setToolTip(
            'RX counts decoded frames delivered by capture. Preview counts consumed frames. '
            'GUI skipped counts frames replaced in the preview mailbox, not camera or USB drops. '
            'The actual rolling-window duration is shown; startup uses the available interval.')
        self.viewer_uvc_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        f.addRow(self.viewer_uvc_note)
        f.addRow('CAMERA_INDEX', self.viewer_uvc_camera_combo)
        f.addRow(viewer_controls)
        f.addRow('Status', self.viewer_uvc_status)
        self.viewer_uvc_stats_group = CollapsibleGroupBox('Live Gray Statistics (8-bit)')
        self.viewer_uvc_stats_group.setObjectName('viewerStatsCard')
        viewer_uvc_stats_layout = QGridLayout(self.viewer_uvc_stats_group)
        viewer_uvc_stats_layout.setHorizontalSpacing(10)
        viewer_uvc_stats_layout.setVerticalSpacing(7)
        self.viewer_uvc_stat_values = {}
        for index, (label_text, key) in enumerate(GRAY_FIELDS):
            row = index // 2
            column = index % 2 * 2
            name_label = QLabel(label_text)
            value_label = QLabel('--')
            value_label.setProperty('viewerStatValue', True)
            value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            value_label.setMinimumWidth(90)
            viewer_uvc_stats_layout.addWidget(name_label, row, column)
            viewer_uvc_stats_layout.addWidget(value_label, row, column + 1)
            self.viewer_uvc_stat_values[key] = value_label
        viewer_uvc_stats_note = QLabel('Updated twice per second from every displayed pixel. Clipping shows count and frame percentage; entropy is measured in bits.')
        viewer_uvc_stats_note.setWordWrap(True)
        viewer_uvc_stats_note.setStyleSheet('color:#aeb8c2; font-weight:400; padding-top:4px;')
        viewer_uvc_stats_layout.addWidget(viewer_uvc_stats_note, (len(GRAY_FIELDS) + 1) // 2, 0, 1, 4)
        f.addRow(self.viewer_uvc_stats_group)
        self.viewer_uvc_histogram_group = CollapsibleGroupBox('Live Gray Histogram + CDF')
        self.viewer_uvc_histogram_group.setObjectName('viewerStatsCard')
        viewer_uvc_histogram_layout = QVBoxLayout(self.viewer_uvc_histogram_group)
        self.viewer_uvc_histogram_preview = PreviewLabel('Live Gray Histogram')
        self.viewer_uvc_histogram_preview.setMinimumSize(320, 180)
        self.viewer_uvc_histogram_preview.setToolTip('Double-click to open a resizable and maximizable histogram window')
        self.viewer_uvc_histogram_preview.double_clicked.connect(self.open_uvc_histogram_window)
        viewer_uvc_histogram_layout.addWidget(self.viewer_uvc_histogram_preview)
        histogram_note = QLabel('Blue bars: 256-bin gray histogram. Optional yellow line: cumulative distribution (CDF), controlled by Settings > Show CDF line. Markers show P1, P50, and P99.')
        histogram_note.setWordWrap(True)
        histogram_note.setStyleSheet('color:#aeb8c2; font-weight:400; padding-top:3px;')
        viewer_uvc_histogram_layout.addWidget(histogram_note)
        f.addRow(self.viewer_uvc_histogram_group)
        self.stack.addWidget(p)
        self.viewer_uvc_camera_combo.currentIndexChanged.connect(self.switch_uvc_viewer_setting)
        self.resolution_combo.currentIndexChanged.connect(self.switch_uvc_viewer_setting)

    def uvc_viewer_display_frame(self):
        frame = self.viewer_uvc_frame
        if frame is None or not self.viewer_uvc_show_fps_check.isChecked():
            return frame
        rendered = frame.copy()
        height, width = rendered.shape[:2]
        scale = max(0.25, min(0.7, width / 750.0, height / 550.0))
        text = f'FPS: {self.viewer_uvc_output_fps:.1f}' if self.viewer_uvc_output_fps > 0 else 'FPS: --'
        font = cv2.FONT_HERSHEY_SIMPLEX
        (text_width, text_height), baseline = cv2.getTextSize(text, font, scale, 1)
        padding = max(3, round(scale * 8))
        cv2.rectangle(rendered, (0, 0), (text_width + padding * 2, text_height + baseline + padding * 2), 0, -1)
        cv2.putText(rendered, text, (padding, padding + text_height), font, scale, 255, 1, cv2.LINE_AA)
        return rendered

    def on_uvc_viewer_show_fps_changed(self, checked):
        if self.viewer_uvc_recording_worker is not None and self.viewer_uvc_recording_manifest is not None:
            self.viewer_uvc_recording_manifest.setdefault('fps_overlay_changes', []).append({
                'elapsed_seconds': round(max(0.0, time.perf_counter() - self.viewer_uvc_recording_started_perf), 3),
                'enabled': bool(checked),
            })
        if self.viewer_uvc_frame is None or self.viewer_uvc_reconnect_device_id is not None:
            return
        self.update_uvc_viewer_previews()

    def update_uvc_viewer_previews(self, recording=False):
        preview = None
        if not self.isMinimized():
            if self.serial_viewer_active() and not self.serial_uvc.pause_reason:
                preview = self.serial_uvc.preview
            elif self.current_function_index() == self.FUNCTIONS.index('Single UVC Statistic'):
                preview = self.preview_result
        inline = preview is not None and preview.isVisible()
        presented = self.uvc_viewer_display_frame() if inline or recording else None
        if inline:
            preview.set_array(presented)
        else:
            self.update_uvc_video_window('Single UVC Statistic', presented=presented)
        return presented

    def clear_uvc_viewer_analysis(self, reset_timeline=True):
        self.viewer_uvc_stats = None
        self.viewer_uvc_histogram = None
        self.viewer_uvc_histogram_rgb = None
        self.viewer_uvc_last_analysis_time = 0.0
        self.serial_uvc.set_statistics({})
        if hasattr(self, 'viewer_uvc_stat_values'):
            for value_label in self.viewer_uvc_stat_values.values():
                value_label.setText('--')
        if hasattr(self, 'viewer_uvc_histogram_preview'):
            self.viewer_uvc_histogram_preview.set_array(None)

    def update_uvc_viewer_analysis(self, image, frame_time=None, *, force_histogram=False):
        stats, histogram = gray_image_analysis(image)
        self.viewer_uvc_stats = stats
        self.viewer_uvc_histogram = histogram
        self.viewer_uvc_last_analysis_time = time.perf_counter() if frame_time is None else float(frame_time)
        values = format_gray_statistics(stats)
        for key, label in self.viewer_uvc_stat_values.items():
            label.setText(values[key])
        if self.viewer_uvc_worker is not None and self.viewer_uvc_reconnect_device_id is None:
            self.serial_uvc.set_statistics(values)
        self.refresh_uvc_histogram_cdf(force=force_histogram)

    def refresh_uvc_histogram_cdf(self, force=False):
        show_cdf = self.app_settings['timeline'].get('raw_histogram_show_cdf', False)
        self.viewer_uvc_histogram_group.setTitle('Live Gray Histogram' + (' + CDF' if show_cdf else ''))
        if self.viewer_uvc_histogram_window is not None:
            self.viewer_uvc_histogram_window.setWindowTitle(self.uvc_histogram_window_title())
        if self.viewer_uvc_stats is None or self.viewer_uvc_histogram is None:
            return
        inline_visible = (self.viewer_uvc_histogram_preview.isVisible()
                          and not self.isMinimized())
        window = self.viewer_uvc_histogram_window
        popout_visible = (window is not None and window.isVisible()
                          and not window.isMinimized())
        if not (force or inline_visible or popout_visible):
            return
        self.viewer_uvc_histogram_rgb = render_gray_histogram_rgb(
            self.viewer_uvc_histogram, self.viewer_uvc_stats, show_cdf=show_cdf)
        if popout_visible:
            self.update_uvc_histogram_window()
        elif inline_visible:
            self.viewer_uvc_histogram_preview.set_array(self.viewer_uvc_histogram_rgb)

    def uvc_histogram_window_title(self):
        show_cdf = self.app_settings['timeline'].get('raw_histogram_show_cdf', False)
        return 'Single UVC Statistic - Gray Histogram' + (' and CDF' if show_cdf else '')

    def open_uvc_histogram_window(self):
        if self.current_function_index() != self.FUNCTIONS.index('Single UVC Statistic'):
            return
        if self.viewer_uvc_reconnect_device_id is not None:
            return
        if self.viewer_uvc_stats is None or self.viewer_uvc_histogram is None:
            QMessageBox.information(self, 'No Histogram', 'Start Single UVC Statistic and wait for gray statistics first.')
            return
        if self.viewer_uvc_histogram_window is None:
            self.viewer_uvc_histogram_window = self.create_uvc_preview_window(
                'Single UVC Statistic'
            )
            self.viewer_uvc_histogram_window.display_changed.connect(self.on_uvc_histogram_display_changed)
        self.viewer_uvc_histogram_window.setWindowTitle(self.uvc_histogram_window_title())
        self.viewer_uvc_histogram_window.bring_to_front()

    def on_uvc_histogram_display_changed(self, detached):
        if self._closing:
            return
        preview = self.viewer_uvc_histogram_preview
        if detached:
            preview.set_array(None)
            preview.setText('Histogram in a separate window')
            self.refresh_uvc_histogram_cdf()
        else:
            preview.set_array(self.viewer_uvc_histogram_rgb)

    def update_uvc_histogram_window(self):
        window = self.viewer_uvc_histogram_window
        if (window is None or not window.isVisible() or self.viewer_uvc_histogram_rgb is None
                or self.viewer_uvc_reconnect_device_id is not None):
            return
        window.set_frame(cv2.cvtColor(self.viewer_uvc_histogram_rgb, cv2.COLOR_RGB2BGR))

    def close_uvc_histogram_window(self):
        if self.viewer_uvc_histogram_window is None:
            return
        self.viewer_uvc_histogram_window.hide()
        self.viewer_uvc_histogram_window.clear_frame()

    def uvc_viewer_camera_manifest(self):
        camera_info = self.selected_camera_info(self.viewer_uvc_camera_combo)
        resolution = None
        if self.viewer_uvc_frame is not None:
            resolution = {'width': int(self.viewer_uvc_frame.shape[1]), 'height': int(self.viewer_uvc_frame.shape[0])}
        return {
            'capture_mode': DEFAULT_UVC_CAPTURE_MODE,
            'selected_capture_mode': getattr(self.viewer_uvc_worker, 'selected_capture_mode', None),
            'camera_index': camera_info['index'],
            'camera_name': camera_info['name'],
            'camera_device_id': camera_info['device_id'],
            'reported_camera_fps': round(self.viewer_uvc_actual_fps, 3),
            'resolution': resolution,
        }

    @staticmethod
    def write_uvc_viewer_analysis_summary(summary, stats):
        summary.write('Gray statistics (8-bit):\n')
        summary.write(f"  Pixels / gray levels: {stats['count']:,} / {stats['unique_levels']}\n")
        summary.write(f"  Min / max: {stats['min']} / {stats['max']}\n")
        summary.write(f"  Mean / median / std: {stats['mean']:.3f} / {stats['median']:.3f} / {stats['std']:.3f}\n")
        summary.write(f"  P1 / P5 / P95 / P99: {stats['p1']:.3f} / {stats['p5']:.3f} / {stats['p95']:.3f} / {stats['p99']:.3f}\n")
        summary.write(f"  P99-P1: {stats['p99_p1']:.3f}\n")
        summary.write(f"  Entropy: {stats['entropy_bits']:.3f} bits\n")
        summary.write(f"  Zero clip: {stats['zero_count']:,} ({stats['zero_percent']:.3f}%)\n")
        summary.write(f"  255 clip: {stats['full_count']:,} ({stats['full_percent']:.3f}%)\n")
        summary.write(f"  Y<=16: {stats['limited_low_count']:,} ({stats['limited_low_percent']:.3f}%)\n")
        summary.write(f"  Y>=235: {stats['limited_high_count']:,} ({stats['limited_high_percent']:.3f}%)\n")

    def update_uvc_viewer_button_states(self):
        running = self.viewer_uvc_worker is not None
        reconnecting = self.viewer_uvc_reconnect_device_id is not None
        ready = running and not reconnecting and self.viewer_uvc_frame is not None
        recording = self.viewer_uvc_recording_worker is not None
        self.viewer_uvc_camera_combo.setEnabled(not recording and not reconnecting)
        self.viewer_uvc_start_btn.setEnabled(not running and not reconnecting)
        self.viewer_uvc_stop_btn.setEnabled(running or reconnecting)
        self.viewer_uvc_capture_btn.setEnabled(ready)
        self.viewer_uvc_record_start_btn.setEnabled(ready and (not recording))
        self.viewer_uvc_record_stop_btn.setEnabled(recording and self.viewer_uvc_recording_stop_reason is None)
        self.sync_serial_uvc(running, reconnecting, ready, recording)
        if self.current_function_index() == self.FUNCTIONS.index('Single UVC Statistic'):
            self.run_btn.setEnabled(ready)

    def capture_uvc_viewer(self, _checked=False):
        if (self.viewer_uvc_worker is None or self.viewer_uvc_frame is None
                or self.viewer_uvc_reconnect_device_id is not None):
            QMessageBox.information(self, 'No UVC Frame', 'Start Single UVC Statistic and wait for an image first.')
            return
        self.update_uvc_viewer_analysis(self.viewer_uvc_frame, force_histogram=True)
        out = self.make_output('uvc_viewer_capture')
        image_path = out / 'uvc_viewer.png'
        histogram_path = out / 'gray_histogram.png'
        excel_path = out / 'gray_analysis.xlsx'
        save_png(image_path, self.uvc_viewer_display_frame())
        save_rgb_png(histogram_path, self.viewer_uvc_histogram_rgb)
        manifest = {'format_version': 1, 'mode': 'uvc_viewer_capture', 'captured_at': datetime.now().astimezone().isoformat(timespec='seconds'), **self.uvc_viewer_camera_manifest(), 'gray_analysis': dict(self.viewer_uvc_stats), 'image_output': image_path.name, 'histogram_output': histogram_path.name, 'excel_output': excel_path.name}
        manifest.update(fps_overlay_enabled=self.viewer_uvc_show_fps_check.isChecked(), measured_preview_fps=round(self.viewer_uvc_output_fps, 3))
        with open(out / 'capture.json', 'w', encoding='utf-8') as destination:
            json.dump(manifest, destination, ensure_ascii=False, indent=2)
        with open(out / 'capture_summary.txt', 'w', encoding='utf-8') as summary:
            summary.write(f"Captured: {manifest['captured_at']}\n")
            summary.write(f"Camera: {manifest['camera_name']} (index {manifest['camera_index']})\n")
            summary.write(f"Capture mode: {manifest['capture_mode']} -> {manifest['selected_capture_mode']}\n")
            summary.write(f"Resolution: {manifest['resolution']['width']}x{manifest['resolution']['height']}\n")
            self.write_uvc_viewer_analysis_summary(summary, manifest['gray_analysis'])
            summary.write(f'Image: {image_path.name}\n')
            summary.write(f'Histogram: {histogram_path.name}\n')
            summary.write(f'Excel analysis: {excel_path.name}\n')
        save_histogram_excel(excel_path, 'Single UVC Statistic Capture Analysis', {key: value for key, value in manifest.items() if key != 'gray_analysis'}, [{'label': 'Capture', 'stats': self.viewer_uvc_stats, 'histogram': self.viewer_uvc_histogram}], value_max=255, value_name='Gray')
        self.log.append(f'Saved Single UVC Statistic capture: {image_path}')
        self.log.append(f'Saved Single UVC Statistic histogram: {histogram_path}')
        self.log.append(f'Saved Single UVC Statistic Excel analysis: {excel_path}')
        return out

    def start_uvc_viewer(self, _checked=False):
        if self._closing or (self.serial_uvc.pause_reason and
                             self.current_function_index() == self.FUNCTIONS.index('Serial Terminal')):
            return
        if cv2 is None:
            message = 'OpenCV not installed. pip install opencv-python'
            self.log.append(f'\nERROR: {message}')
            QMessageBox.critical(self, 'Camera Error', message)
            return
        if not self.stop_uvc_viewer(log_message=False):
            self.viewer_uvc_restart_when_stopped = True
            self.log.append('Previous Single UVC Statistic thread is still stopping; the camera will start automatically afterward.')
            return
        camera_info = self.selected_camera_info(self.viewer_uvc_camera_combo)
        camera_index = camera_info['index']
        if camera_index is None:
            QMessageBox.warning(self, 'Camera Disconnected', 'Select a connected camera before starting Single UVC Statistic.')
            return
        self.open_uvc_viewer(camera_info)

    def open_uvc_viewer(self, camera_info):
        camera_index = camera_info['index']
        worker = UvcCaptureThread(
            camera_index, self.width, self.height,
            fps=None,
            reconnect_seconds=UVC_RECONNECT_SECONDS,
            parent=self,
            frame_consumer=self.viewer_uvc_buffer.submit,
            capture_mode=DEFAULT_UVC_CAPTURE_MODE,
            camera_device_id=camera_info['device_id'],
            camera_name=camera_info['name'],
        )
        worker.camera_opened.connect(self.handle_uvc_viewer_camera_opened)
        worker.status_changed.connect(self.handle_uvc_viewer_status)
        worker.stream_interrupted.connect(self.handle_uvc_viewer_stream_interrupted)
        worker.finished.connect(self.handle_uvc_viewer_worker_finished)
        worker.finished.connect(worker.deleteLater)
        if self.viewer_uvc_reconnect_device_id is None:
            self.serial_uvc.attached = self.current_function_index() == self.FUNCTIONS.index('Serial Terminal')
        self.viewer_uvc_worker = worker
        self.viewer_uvc_frame = None
        self.clear_uvc_viewer_analysis()
        self.viewer_uvc_actual_fps = 0.0
        self.viewer_uvc_output_fps = 0.0
        self.viewer_uvc_fps_counter.reset()
        self.viewer_uvc_flow_counter.reset()
        self.viewer_uvc_buffer.clear()
        self.viewer_uvc_buffer_sequence = 0
        if self.current_function_index() == self.FUNCTIONS.index('Single UVC Statistic'):
            self.preview_result.set_array(None)
            self.current_result = None
        self.update_uvc_viewer_button_states()
        self.viewer_uvc_status.setText(f"Opening {camera_info['name']} (Camera {camera_index}, {DEFAULT_UVC_CAPTURE_MODE})...")
        self.viewer_uvc_notifications.start()
        self.log.append(f"Starting Single UVC Statistic: {camera_info['name']} (Camera {camera_index}, {DEFAULT_UVC_CAPTURE_MODE})")
        worker.start()

    def stop_uvc_viewer(self, _checked=False, log_message=True, wait_ms=2000):
        self.viewer_uvc_restart_when_stopped = False
        self.close_uvc_video_window('Single UVC Statistic')
        self.close_uvc_histogram_window()
        self.viewer_uvc_reconnect_device_id = None
        self.viewer_uvc_notifications.stop()
        if not self.stop_uvc_viewer_recording(reason='Single UVC Statistic camera stopped', log_message=log_message, wait_ms=wait_ms):
            return False
        worker = self.viewer_uvc_worker
        was_running = worker is not None
        if worker is not None:
            worker.stop()
            if not worker.wait(wait_ms):
                self.viewer_uvc_start_btn.setEnabled(False)
                self.viewer_uvc_stop_btn.setEnabled(False)
                self.viewer_uvc_status.setText('Single UVC Statistic capture thread is stopping...')
                return False
            if self.viewer_uvc_worker is worker:
                self.viewer_uvc_worker = None
        self.viewer_uvc_actual_fps = 0.0
        self.viewer_uvc_output_fps = 0.0
        self.serial_uvc.attached = False
        self.update_uvc_viewer_button_states()
        self.viewer_uvc_status.setText('Camera stopped')
        if was_running and log_message:
            self.log.append('Single UVC Statistic camera stopped')
        return True

    def switch_uvc_viewer_setting(self, _combo_index=None):
        if self.viewer_uvc_worker is not None and self.viewer_uvc_reconnect_device_id is None:
            self.start_uvc_viewer()

    def handle_uvc_viewer_camera_opened(self, camera_index, actual_width, actual_height, actual_fps):
        if self.sender() is not self.viewer_uvc_worker:
            return
        self.viewer_uvc_actual_fps = float(actual_fps)
        camera_name = getattr(self.viewer_uvc_worker, 'camera_name', f'Camera {camera_index}')
        self.viewer_uvc_status.setText(
            f'{camera_name} (Camera {camera_index}) opened: {actual_width}x{actual_height}, '
            f'reported {actual_fps:.1f} FPS; waiting for frame...')

    def handle_uvc_viewer_status(self, message):
        if self.sender() is self.viewer_uvc_worker:
            self.viewer_uvc_status.setText(message)

    def handle_uvc_viewer_stream_interrupted(self, message):
        worker = self.sender()
        if self._closing or worker is None or worker is not self.viewer_uvc_worker:
            return
        device_id = self.stable_camera_id(worker)
        if not device_id or not self.can_reconnect_uvc_viewer():
            self.log.append(f'Single UVC Statistic automatically stopped: {message}')
            if self.stop_uvc_viewer(log_message=False, wait_ms=0):
                self.viewer_uvc_status.setText('Camera stopped — stream interrupted')
            return

        status = f'Waiting to reconnect to {worker.camera_name}...'
        self.wait_for_uvc_viewer(device_id, status, 'Single UVC Statistic stream interrupted')
        self.log.append(f'{message} {status}')

    def wait_for_uvc_viewer(self, device_id, status, reason):
        self.viewer_uvc_reconnect_device_id = device_id
        self.viewer_uvc_notifications.stop()
        self.viewer_uvc_buffer.clear()
        self.stop_uvc_viewer_recording(reason=reason, wait_ms=0)
        if self.viewer_uvc_recording_worker is None:
            self.viewer_uvc_frame = None
        self.clear_uvc_viewer_analysis()
        self.show_uvc_viewer_waiting(status)
        self.update_uvc_viewer_button_states()

    def show_uvc_viewer_waiting(self, status):
        self.viewer_uvc_status.setText(status)
        for window in (self.uvc_video_windows.get('Single UVC Statistic'), self.viewer_uvc_histogram_window):
            if window is not None and window.isVisible():
                window.show_status_message(status)
        if self.current_function_index() == self.FUNCTIONS.index('Single UVC Statistic'):
            self.preview_result.set_array(None)
            self.current_result = None

    def can_reconnect_uvc_viewer(self):
        return self.has_uvc_viewer_popout() or self.serial_viewer_active()

    def has_uvc_viewer_popout(self):
        video = self.uvc_video_windows.get('Single UVC Statistic')
        histogram = self.viewer_uvc_histogram_window
        return any(window is not None and window.isVisible() for window in (video, histogram))

    def reconnect_uvc_viewer(self, camera_info):
        if (self.viewer_uvc_worker is not None
                or self.viewer_uvc_recording_worker is not None or not self.can_reconnect_uvc_viewer()
                or (self.serial_uvc.attached and self.serial_uvc.pause_reason)):
            return
        self.open_uvc_viewer(camera_info)

    def consume_uvc_viewer_latest_frame(self):
        if self.serial_uvc.attached and self.serial_uvc.pause_reason:
            return
        frame, sequence, frame_time = self.viewer_uvc_buffer.take_latest(
            self.viewer_uvc_buffer_sequence, copy=False
        )
        if frame is None:
            return
        if self.viewer_uvc_reconnect_device_id is not None:
            if not self.can_reconnect_uvc_viewer():
                self.stop_uvc_viewer(log_message=False)
                return
            self.viewer_uvc_reconnect_device_id = None
            self.viewer_uvc_fps_counter.reset()
            self.viewer_uvc_flow_counter.reset()
            self.log.append('Single UVC Statistic reconnected')
        self.viewer_uvc_buffer_sequence = sequence
        gray = uvc_to_gray(frame)
        display = gray if gray.dtype == np.uint8 else raw_to_display_u8(gray, self.raw_max)
        if self.app_settings['camera_mirror']['camera_a']:
            display = cv2.flip(display, 1)
        self.viewer_uvc_frame = display
        if self.viewer_uvc_last_analysis_time <= 0.0 or frame_time - self.viewer_uvc_last_analysis_time >= UVC_VIEWER_ANALYSIS_INTERVAL_SECONDS:
            self.update_uvc_viewer_analysis(display, frame_time)
        self.viewer_uvc_output_fps = self.viewer_uvc_fps_counter.frame(frame_time)
        self.viewer_uvc_flow_counter.frame(sequence, frame_time)
        if self.current_function_index() == self.FUNCTIONS.index('Single UVC Statistic'):
            self.current_result = display
        recording_worker = self.viewer_uvc_recording_worker
        recording = recording_worker is not None and recording_worker.isRunning()
        presented = self.update_uvc_viewer_previews(recording=recording)
        if recording:
            recording_worker.submit(presented, frame_time)
        self.update_uvc_viewer_button_states()
        camera_info = self.selected_camera_info(self.viewer_uvc_camera_combo)
        flow = self.viewer_uvc_flow_counter
        received_fps = f'{flow.received_fps:.1f}' if flow.window_seconds > 0 else '--'
        skipped = (f'{flow.gui_skipped_frames} / {flow.window_seconds:.2f}s '
                   f'({flow.gui_skipped_fps:.1f}/s)') if flow.window_seconds > 0 else '--'
        self.viewer_uvc_status.setText(
            f"{camera_info['name']} (Camera {camera_info['index']}) {display.shape[1]}x{display.shape[0]}"
            f" | RX {received_fps} FPS | Preview {self.viewer_uvc_output_fps:.1f} FPS | GUI skipped {skipped}")

    def handle_uvc_viewer_worker_finished(self):
        if self.sender() is not self.viewer_uvc_worker:
            return
        restart = self.viewer_uvc_restart_when_stopped
        reconnecting = self.viewer_uvc_reconnect_device_id is not None
        self.viewer_uvc_restart_when_stopped = False
        if not reconnecting:
            self.serial_uvc.attached = False
            self.close_uvc_video_window('Single UVC Statistic')
            self.close_uvc_histogram_window()
            self.stop_uvc_viewer_recording(reason='Single UVC Statistic capture thread finished', wait_ms=0)
        self.viewer_uvc_worker = None
        self.viewer_uvc_notifications.stop()
        self.viewer_uvc_actual_fps = 0.0
        self.viewer_uvc_output_fps = 0.0
        self.update_uvc_viewer_button_states()
        if reconnecting:
            return
        self.viewer_uvc_status.setText('Camera stopped')
        if restart and self.FUNCTIONS[self.current_function_index()] in ('Single UVC Statistic', 'Serial Terminal'):
            QTimer.singleShot(0, self.start_uvc_viewer)
