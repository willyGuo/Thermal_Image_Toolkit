"""Connect the terminal to the single-camera viewer without opening a second stream."""

import time

from .raw_points import HEIGHT, WIDTH, RawPointMarkers


class SerialUvcMixin:
    def bind_serial_uvc(self):
        panel = self.serial_uvc
        on_top = self.create_uvc_preview_on_top_checkbox()
        on_top.setFixedSize(190, 34)
        panel.header.insertWidget(panel.header.indexOf(panel.show_fps), on_top)
        fps = self.viewer_uvc_show_fps_check
        panel.show_fps.setChecked(fps.isChecked())
        panel.show_fps.setToolTip(fps.toolTip())
        panel.show_fps.toggled.connect(fps.setChecked)
        fps.toggled.connect(panel.show_fps.setChecked)
        # Enumeration rebuilds the model with signals blocked on the primary combo.
        # Only a user activation on the second combo may request a camera switch.
        panel.camera.setModel(self.viewer_uvc_camera_combo.model())
        panel.camera.activated[int].connect(self.viewer_uvc_camera_combo.setCurrentIndex)
        self.viewer_uvc_camera_combo.currentIndexChanged.connect(panel.camera.setCurrentIndex)
        panel.start_stop.clicked.connect(self.toggle_serial_camera)
        panel.capture.clicked.connect(self.capture_serial_uvc)
        panel.record.clicked.connect(self.toggle_serial_recording)
        panel.preview.double_clicked.connect(self.open_uvc_video_window)
        panel.tabs.currentChanged.connect(self.on_serial_tab_changed)
        self.serial_terminal.device.uvc_pause_changed.connect(self.on_serial_uvc_pause)

    def serial_viewer_active(self):
        return (self.serial_uvc.attached and
                self.current_function_index() == self.FUNCTIONS.index("Serial Terminal"))

    def enter_serial_view(self):
        panel = self.serial_uvc
        # Pass an inline Single UVC session across without restarting capture.
        # A detached preview from another page keeps its own lifetime until claimed.
        if self.viewer_uvc_worker is not None and not self.has_uvc_viewer_popout():
            panel.attached = True
        if self.has_uvc_viewer_popout() and not panel.attached:
            panel.tabs.setCurrentIndex(panel.CONSOLE)
        self.update_uvc_viewer_button_states()
        if panel.attached and panel.pause_reason:
            self.pause_serial_camera()
        elif panel.tabs.currentIndex() == panel.VIDEO:
            self.show_serial_frame()

    def toggle_serial_camera(self):
        if self.viewer_uvc_worker is not None or self.viewer_uvc_reconnect_device_id is not None:
            self.stop_uvc_viewer()
        elif not self.serial_uvc.pause_reason:
            self.serial_uvc.tabs.setCurrentIndex(self.serial_uvc.VIDEO)
            self.start_uvc_viewer()

    def update_serial_layout(self):
        panel = self.serial_uvc
        preview = (self.current_function_index() == self.FUNCTIONS.index("Serial Terminal")
                   and (panel.tabs.currentIndex() == panel.VIDEO or self.viewer_uvc_worker is not None
                        or self.viewer_uvc_reconnect_device_id is not None))
        self.serial_log_btn.setVisible(preview)
        self.info_area.setVisible(not preview or self.serial_log_btn.isChecked())

    def capture_serial_uvc(self):
        try:
            output = self.capture_uvc_viewer()
        except Exception as error:
            self.serial_terminal.append_record("ERROR", f"UVC capture failed: {error}")
            return
        if output:
            self.serial_terminal.append_record("UVC", f"Capture saved to {output}")

    def toggle_serial_recording(self):
        if self.viewer_uvc_recording_worker is not None:
            self.stop_uvc_viewer_recording()
        else:
            try:
                self.start_uvc_viewer_recording()
            except Exception as error:
                self.serial_terminal.append_record("ERROR", f"UVC recording failed: {error}")
                return
            if self.viewer_uvc_recording_worker is not None:
                self.serial_uvc.attached = True
                self.serial_terminal.append_record("UVC", "Recording started")

    def on_serial_tab_changed(self, index):
        panel = self.serial_uvc
        self.update_serial_layout()
        if index != panel.VIDEO or self.current_function_index() != self.FUNCTIONS.index("Serial Terminal"):
            return
        window = self.uvc_video_windows.get("Single UVC Statistic")
        if (window is not None and window.isVisible() and not window.isMinimized()
                and (panel.attached or not panel.pause_reason)):
            # Keep the detached window as the only renderer, even while reconnecting.
            self.prepare_serial_popout(window)
            window.bring_to_front()
            return
        if not panel.pause_reason and (self.viewer_uvc_worker is not None
                                       or self.viewer_uvc_reconnect_device_id is not None):
            panel.attached = True
            self.show_serial_frame()

    def show_serial_frame(self):
        if (self.viewer_uvc_worker is not None and self.viewer_uvc_frame is not None
                and self.viewer_uvc_reconnect_device_id is None and not self.serial_uvc.pause_reason):
            self.serial_uvc.preview.set_array(self.uvc_viewer_display_frame())

    def set_serial_detached(self, detached):
        panel = self.serial_uvc
        if panel.attached:
            panel.tabs.setCurrentIndex(panel.CONSOLE if detached else panel.VIDEO)

    def prepare_serial_popout(self, window):
        self.serial_uvc.attached = True
        if not hasattr(window, "raw_markers"):
            window.raw_markers = RawPointMarkers(window.image_label, self.serial_uvc.raw_points)
        window.double_click_to_close = True
        self.set_serial_detached(True)

    def sync_serial_uvc(self, running, reconnecting, ready, recording):
        panel = self.serial_uvc
        matching = (ready and panel.attached and not panel.pause_reason and self.viewer_uvc_frame is not None
                    and self.viewer_uvc_frame.shape[:2] == (HEIGHT, WIDTH))
        panel.raw_points.set_preview(bool(self.app_settings["camera_mirror"]["camera_a"]) if matching else None)
        finishing = self.viewer_uvc_recording_stop_reason is not None
        if panel.set_stream_state(running, reconnecting, ready, recording, finishing):
            self.update_serial_layout()
        if ready:
            panel.show_live_status(self.viewer_uvc_frame, self.viewer_uvc_output_fps,
                                   self.viewer_uvc_flow_counter)
        if recording:
            seconds = int(time.perf_counter() - self.viewer_uvc_recording_started_perf)
            panel.show_record_time("Finalizing..." if finishing else
                                   f"● REC  {seconds // 60:02d}:{seconds % 60:02d}")
        elif panel.stats.record_status.text():
            panel.show_record_time("")

    def on_serial_uvc_pause(self, reason):
        panel = self.serial_uvc
        if panel.pause_reason == reason:
            return
        was_paused = bool(panel.pause_reason)
        panel.pause_reason = reason or ""
        if reason and panel.attached:
            self.pause_serial_camera()
        elif was_paused and panel.attached and self.viewer_uvc_reconnect_device_id is not None:
            if reason is None:
                # Losing COM while paused does not confirm that UVC has resumed.
                self.stop_uvc_viewer(log_message=False)
            else:
                self.show_uvc_viewer_waiting("Waiting for original camera...")
                self.refresh_camera_devices_async()
        self.update_uvc_viewer_button_states()

    def pause_serial_camera(self):
        """Stop stale exports and wait for the same camera once UVC output returns."""
        worker = self.viewer_uvc_worker
        status = f"UVC Paused — {self.serial_uvc.pause_reason}"
        device_id = self.viewer_uvc_reconnect_device_id or self.stable_camera_id(worker)
        if device_id:
            self.wait_for_uvc_viewer(device_id, status, status)
            if worker is not None:
                worker.stop()
        elif worker is not None:
            # An index-only camera cannot be safely reselected automatically.
            self.stop_uvc_viewer(log_message=False)
