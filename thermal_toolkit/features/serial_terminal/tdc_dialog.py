"""Capture paired RAW and temperature samples and upload a PC-calculated TDC table."""

import math

import numpy as np
from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout

from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from thermal_toolkit.ui.widgets.operation_result import OperationResultBanner

from .cfg_upload import FileUploadClient
from .protocol import RAW_BEGIN, RAW_DATA, RAW_END
from .raw_receiver import RawTransfer
from .tdc_calibration import TDC_HEIGHT, TDC_PIXELS, TDC_RAW_BYTES, TDC_TARGETS, TDC_WIDTH, build_tdc_table


CAPTURE_COMMAND = "EXEC tdc CAPTURE"
FRAMES_PER_POINT = 4


class TdcCalibrationDialog(QDialog):
    state_changed = pyqtSignal()

    def __init__(self, send, send_raw_status, parent=None):
        super().__init__(parent)
        self.setObjectName("calibrationDialog")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setWindowTitle("Calibrate TDC (Two-Point)")
        self.setWindowModality(Qt.WindowModal)
        self.send = send
        self.send_raw_status = send_raw_status
        self.uploader = FileUploadClient(lambda command: send(command, quiet=True), self._upload_changed)
        self.available = False
        self.capture_component = False
        self.chunk = 0
        self.request_id = None
        self.point = None
        self.low = None
        self.raw = None
        self.payload = bytearray()
        self.retry_metadata = None
        self.sample_error = ""
        self.upload_cancellable = False
        self.temperature_request_id = None
        self._temperature_channel = None
        self._temperature_timer = QTimer(self)
        self._temperature_timer.setInterval(1000)
        self._temperature_timer.timeout.connect(self._poll_temperature)

        layout = QVBoxLayout(self)
        layout.setSizeConstraint(QLayout.SetFixedSize)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        self.result_banner = OperationResultBanner(self)
        layout.addWidget(self.result_banner)

        self.instruction = QLabel()
        self.instruction.setObjectName("calibrationInstruction")
        self.instruction.setMinimumWidth(440)
        self.instruction.setWordWrap(True)
        layout.addWidget(self.instruction)

        self.parameters = QGroupBox("TDC Parameters")
        self.parameters.setObjectName("calibrationParameters")
        form = QFormLayout(self.parameters)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setVerticalSpacing(6)
        self.channel = FocusWheelComboBox()
        self.channel.setAccessibleName("Component")
        self.channel.addItems(TDC_TARGETS)
        self.channel.currentTextChanged.connect(self._component_changed)
        self.temperature_title = QLabel(f"{self.channel.currentText()} Temperature")
        self.temperature_label = QLabel("—")
        self.low_label = QLabel("—")
        self.high_label = QLabel("—")
        form.addRow("Component", self.channel)
        form.addRow(self.temperature_title, self.temperature_label)
        form.addRow("Low sample", self.low_label)
        form.addRow("High sample", self.high_label)
        layout.addWidget(self.parameters)

        self.notice = QLabel()
        self.notice.setObjectName("calibrationStatus")
        self.notice.setMinimumWidth(440)
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.notice)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.capture_button = QPushButton()
        self.capture_button.setObjectName("primaryButton")
        self.close_button = QPushButton()
        for button in (self.capture_button, self.close_button):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        self.capture_button.clicked.connect(self._capture)
        self.close_button.clicked.connect(self.reject)
        layout.addLayout(buttons)
        self.refresh()

    @property
    def active(self):
        return self.point is not None or self.uploader.active

    def open_calibration(self):
        if self.available:
            self._reset_points()
            self.open()

    def showEvent(self, event):
        super().showEvent(event)
        self._temperature_timer.start()
        self._poll_temperature()

    def hideEvent(self, event):
        self._temperature_timer.stop()
        self._temperature_channel = None
        self.temperature_label.setText("—")
        super().hideEvent(event)

    def _component_changed(self, channel):
        self._temperature_channel = None
        self.temperature_title.setText(f"{channel} Temperature")
        self.temperature_label.setText("—")
        self._reset_points()
        if self._temperature_timer.isActive():
            self._temperature_timer.start()
            self._poll_temperature()

    def _poll_temperature(self):
        if not self.isVisible() or not self.available or self.active or self.temperature_request_id is not None:
            return
        channel = self.channel.currentText()
        self.temperature_request_id = self.send(f"GET {channel.lower()} temperature", quiet=True)
        self._temperature_channel = channel if self.temperature_request_id is not None else None

    def temperature_reply(self, request_id, value):
        if request_id != self.temperature_request_id:
            return False
        self.temperature_request_id = None
        if self._temperature_channel == self.channel.currentText() and self.isVisible():
            temperature = value.get("value")
            valid = value.get("ok") and type(temperature) in (int, float) and math.isfinite(temperature)
            self.temperature_label.setText(f"{temperature:.4f} °C" if valid else "Unavailable")
        self._temperature_channel = None
        return True

    def refresh(self):
        ready = self.available and not self.active
        point = self.point or ("High" if self.low is not None else "Low")
        if self.uploader.active:
            instruction = "Sending the TDC table to the device."
        else:
            instruction = (
                f"Keep the blackbody temperature fixed. Set the {self.channel.currentText()} to the "
                f"{point.lower()} temperature, then click Capture {point}."
            )
        self.instruction.setText(instruction)
        self.instruction.setVisible(self.result_banner.isHidden())
        self.notice.setVisible(bool(self.notice.text()))
        self.channel.setEnabled(ready and self.low is None)
        self.capture_button.setText(f"Capture {point}")
        self.capture_button.setEnabled(ready)
        self.close_button.setText("Cancel Calibration" if self.active or self.low is not None else "Close")
        self.close_button.setEnabled(not self.uploader.active or self.upload_cancellable)

    def _reset_points(self):
        self.low = None
        self.low_label.setText("—")
        self.high_label.setText("—")
        self.result_banner.clear()
        self.notice.clear()
        self.refresh()

    def _capture(self):
        if not self.available or self.active:
            return
        point = "High" if self.low is not None else "Low"
        if point == "Low":
            self._reset_points()
        else:
            self.high_label.setText("—")
        self.sum = np.zeros(TDC_PIXELS, dtype=np.uint32)
        self.temperatures = []
        self.point = point
        self._request_sample()

    def _request_sample(self):
        self.raw = None
        self.payload.clear()
        self.retry_metadata = None
        self.sample_error = ""
        self.notice.setText(f"Capturing {self.point.lower()} RAW {len(self.temperatures) + 1}/{FRAMES_PER_POINT}.")
        command = CAPTURE_COMMAND
        if self.capture_component:
            command = f"{command} {self.channel.currentText().upper()}"
        self.request_id = self.send(command, quiet=True)
        if self.request_id is None:
            self._finish_capture("Could not request TDC RAW from the device.")
        self.state_changed.emit()

    def receive_raw(self, frame, link_session):
        if self.sample_error:
            if frame.kind == RAW_BEGIN:
                self.send_raw_status(frame.transfer_id, "ERROR")
            return False
        try:
            if frame.kind == RAW_BEGIN:
                metadata = frame.json()
                if (self.raw is not None or metadata.get("link_session") != link_session
                        or metadata.get("kind") != "tdc" or metadata.get("stage") != "original"
                        or (metadata.get("width"), metadata.get("height"), metadata.get("container_bits"))
                        != (TDC_WIDTH, TDC_HEIGHT, 16)
                        or (self.retry_metadata is not None and metadata != self.retry_metadata)):
                    raise ValueError("Unexpected TDC RAW metadata.")
                self.raw = RawTransfer(frame, metadata, TDC_RAW_BYTES)
            else:
                if self.raw is None:
                    raise ValueError("TDC RAW packet arrived before its header.")
                if (frame.kind in (RAW_DATA, RAW_END) and frame.sequence > self.raw.sequence
                        and self.retry_raw(frame.transfer_id)):
                    return True
                self.raw.accept(frame)
                if frame.kind == RAW_DATA:
                    self.payload.extend(frame.payload)
                else:
                    self.raw = None
                    if not self.send_raw_status(frame.transfer_id, "OK"):
                        raise ValueError("Could not acknowledge the TDC RAW sample.")
        except (ValueError, MemoryError) as exc:
            self.raw_failed(str(exc) or "Could not buffer the TDC RAW sample.", frame.transfer_id)
        return False

    def retry_raw(self, transfer_id):
        if (self.raw is None or self.raw.transfer_id != transfer_id
                or self.retry_metadata is not None or self.sample_error):
            return False
        if not self.send_raw_status(transfer_id, "RETRY"):
            return False
        self.retry_metadata = self.raw.metadata
        self.raw = None
        self.payload.clear()
        return True

    def raw_failed(self, message, transfer_id=0):
        if not self.sample_error:
            self.sample_error = message
            if self.raw is not None:
                transfer_id = self.raw.transfer_id
            if transfer_id:
                self.send_raw_status(transfer_id, "ERROR")
        self.raw = None
        self.payload.clear()

    def reply(self, request_id, value):
        if self.request_id is None or request_id != self.request_id:
            return
        self.request_id = None
        channel = self.channel.currentText()
        temperature = value.get(f"{channel.lower()}_c")
        if (self.sample_error or not value.get("ok") or self.raw is not None
                or len(self.payload) != TDC_RAW_BYTES
                or type(temperature) not in (int, float) or not math.isfinite(temperature)):
            self._finish_capture(self.sample_error or value.get("error", "Incomplete RAW or temperature sample."))
            self.state_changed.emit()
            return

        self.sum += np.frombuffer(self.payload, dtype="<u2")
        self.temperatures.append(temperature)
        if len(self.temperatures) < FRAMES_PER_POINT:
            self._request_sample()
            return
        average = ((self.sum + FRAMES_PER_POINT // 2) // FRAMES_PER_POINT).astype("<u2").tobytes()
        mean = sum(self.temperatures) / FRAMES_PER_POINT
        point = self.point
        self._finish_capture("")
        text = f"{channel} {mean:.4f} °C"
        if point == "Low":
            self.low_label.setText(text)
            self.low = (average, mean)
            self.notice.setText("Low sample captured.")
        else:
            self.high_label.setText(text)
            low, low_mean = self.low
            try:
                table = build_tdc_table(low, average, low_mean, mean)
            except (ValueError, MemoryError) as exc:
                self.notice.setText(str(exc) or "Could not calculate the TDC table.")
            else:
                self.uploader.start_payload(table, TDC_TARGETS[channel], self.chunk)
        self.state_changed.emit()

    def _finish_capture(self, message):
        self.point = self.request_id = self.raw = None
        self.sum = None
        self.temperatures = []
        self.payload.clear()
        self.notice.setText(message)

    def _upload_changed(self, message, percent, busy, cancellable):
        self.upload_cancellable = cancellable
        if not busy and percent == 100:
            self.low = None
            self.notice.clear()
            self.result_banner.show_success("TDC Table Saved", message)
        else:
            self.notice.setText(message)
        self.state_changed.emit()

    def disconnected(self):
        self.available = False
        self.capture_component = False
        self.temperature_request_id = None
        self._temperature_channel = None
        self.temperature_label.setText("—")
        self.uploader.disconnected()
        self._reset_points()
        self._finish_capture("Device disconnected.")
        self.state_changed.emit()

    def reject(self):
        if self.request_id is not None:
            self.raw_failed("TDC capture cancelled.")
        elif self.uploader.active:
            self.uploader.cancel()
        else:
            self._reset_points()
            super().reject()
