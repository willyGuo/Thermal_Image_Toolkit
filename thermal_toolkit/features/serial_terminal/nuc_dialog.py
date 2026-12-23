"""Acquire two sets of RAW frames and compute the NT533 NUC pair on the PC."""

from threading import Thread

import numpy as np
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout

from thermal_toolkit.core.constants import NUC_AVERAGE_FRAME_RANGE
from thermal_toolkit.features.bpr.static_calibration import point_statistics
from thermal_toolkit.features.nuc.calibration import build_masked_nt533_nuc_pair
from thermal_toolkit.ui.widgets.inputs import FocusWheelSpinBox
from thermal_toolkit.ui.widgets.operation_result import OperationResultBanner

from .calibration_parameters import CalibrationParameters
from .cfg_upload import FileUploadClient, NUC_TABLE_BYTES
from .protocol import RAW_BEGIN, RAW_DATA, RAW_END
from .raw_receiver import RawTransfer


class NucCalibrationDialog(QDialog):
    state_changed = pyqtSignal()
    _processed = pyqtSignal(object, object, int, str)
    errors = {
        "NUC_BUSY": "Wait for the current RAW capture or calibration to finish.",
        "NUC_LIVEVIEW_REQUIRED": "Start Liveview, then try again.",
        "NUC_LAYOUT_UNAVAILABLE": "The device RAW layout does not support NT533 NUC calibration.",
        "NUC_MEMORY_FAILED": "The device could not allocate a RAW buffer.",
        "NUC_SHUTTER_FAILED": "The device could not open the shutter.",
        "NUC_LOW_CAPTURE_FAILED": "The device could not capture the low-temperature RAW frame.",
        "NUC_HIGH_CAPTURE_FAILED": "The device could not capture the high-temperature RAW frame.",
        "NUC_RAW_TRANSFER_FAILED": "The device did not complete the RAW transfer.",
        "NUC_IDLE_TIMEOUT": "Calibration timed out while waiting for the next point.",
        "NUC_WRONG_PHASE": "The device is waiting for a different calibration step.",
    }

    def __init__(self, send, acknowledge, params, save_params, parent, *, bpr_parameters):
        super().__init__(parent)
        self.send = send
        self.acknowledge = acknowledge
        self.bpr_parameters = bpr_parameters
        self.worker = None
        self.include_bpr = self.joint_supported = False
        self.raw_max = 4095
        self._processed.connect(self._pair_ready)
        self.phase = 0
        self.available = False
        self.pending = ""
        self.request_id = None
        self._online = False
        self._cancel_result = ""
        self._transfer_cancellable = False
        self._reset_samples()
        self.uploader = FileUploadClient(send, self._upload_changed)
        self.setObjectName("calibrationDialog")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setWindowTitle("Calibrate NUC (Two-Point)")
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

        frames = FocusWheelSpinBox()
        frames.setRange(*NUC_AVERAGE_FRAME_RANGE)
        frames.setKeyboardTracking(False)
        frames.setToolTip("Number of RAW frames Toolkit averages at each blackbody temperature.")
        self.parameters = CalibrationParameters(
            "NUC", [("average_frames", "Average Frames per Point", frames)], params, save_params,
        )
        layout.addWidget(self.parameters)
        self.mask_info = QLabel()
        self.mask_info.setObjectName("calibrationStatus")
        self.mask_info.setWordWrap(True)
        layout.addWidget(self.mask_info)
        frames.valueChanged.connect(self._show_mask_settings)
        self._show_mask_settings()

        self.table_status = QLabel()
        self.table_status.setObjectName("calibrationStatus")
        self.table_status.setWordWrap(True)
        layout.addWidget(self.table_status)
        self.notice = QLabel()
        self.notice.setObjectName("calibrationStatus")
        self.notice.setMinimumWidth(440)
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.notice)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.start = QPushButton("Start Calibration")
        self.low = QPushButton("Capture Low")
        self.high = QPushButton("Capture High")
        self.cancel = QPushButton("Close")
        for button in (self.start, self.low, self.high, self.cancel):
            if button is not self.cancel:
                button.setObjectName("primaryButton")
            button.setAutoDefault(False)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.start.clicked.connect(self.start_calibration)
        self.low.clicked.connect(lambda: self.capture("LOW"))
        self.high.clicked.connect(lambda: self.capture("HIGH"))
        self.cancel.clicked.connect(self.reject)
        self.refresh()

    @property
    def transfer(self):
        return self.uploader if self.uploader.active else None

    @property
    def receiving_raw(self):
        return self._sum is not None and self.pending.startswith("EXEC nuc CAPTURE ")

    @property
    def active(self):
        return bool(self.phase or self.pending or self.transfer)

    def open_calibration(self, include_bpr=False):
        if include_bpr and not self.joint_supported:
            return
        if not self.active:
            if self.include_bpr != include_bpr:
                self.include_bpr = include_bpr
                self.setWindowTitle("Calibrate NUC + BPR" if include_bpr else "Calibrate NUC (Two-Point)")
                self.result_banner.clear()
                self.notice.clear()
                self.refresh()
            self.parameters.restore()
            self._show_mask_settings()
        self.show()

    def _show_mask_settings(self):
        params = self._mask_settings or self.bpr_parameters.saved
        frames = self.parameters.fields["average_frames"].value()
        noise = (f"Low noise > {params['noise_factor']:g} × median" if frames > 1 else
                 "Select at least 2 frames for BPR" if self.include_bpr else "Noise skipped (1 frame)")
        label = "K/B and DPC" if self.include_bpr else "Temporary mask"
        self.mask_info.setText(
            f"{label} using Calibrate BPR settings ({params['temperature_a']:g} / "
            f"{params['temperature_b']:g} °C)\nLow ≤ {params['dead_dn']} or High ≥ "
            f"{params['saturated_dn']} (RAW12 DN)\nResponse outside "
            f"{params['response_low_percent']:g}–{params['response_high_percent']:g}% of mean. {noise}."
        )

    def refresh(self):
        instructions = {
            0: ("Start Liveview. This Low/High capture will replace K/B and the device BPR table together."
                if self.include_bpr else
                "Start Liveview. Toolkit detects bad pixels from this Low/High capture and updates only K/B. No BPR table is required."),
            1: "Fill the image with the low-temperature blackbody. Wait until stable, then click Capture Low.",
            2: "Fill the image with the high-temperature blackbody. Wait until stable, then click Capture High.",
            3: "Preparing K/B and BPR together." if self.include_bpr else "Preparing K/B for the device.",
        }
        self.instruction.setText(instructions.get(self.phase, instructions[0]))
        self.instruction.setVisible(self.result_banner.isHidden())
        self.parameters.setEnabled(not self.active)
        self.table_status.setVisible(bool(self.table_status.text()))
        self.notice.setVisible(bool(self.notice.text()))
        enabled = (self.available and not self.pending and self.transfer is None
                   and (not self.include_bpr or self.joint_supported))
        for phase, button in enumerate((self.start, self.low, self.high)):
            button.setVisible(self.phase == phase)
            button.setEnabled(enabled and self.phase == phase)
        self.cancel.setText("Cancel Calibration" if self.active else "Close")
        can_stop_raw = self.receiving_raw and not self._capture_cancelled
        self.cancel.setEnabled(can_stop_raw or
                               (not self.pending and (self.transfer is None or self._transfer_cancellable)))

    def start_calibration(self):
        if self.include_bpr and not self.joint_supported:
            return
        frames = self.parameters.fields["average_frames"]
        frames.interpretText()
        if self.include_bpr and frames.value() < 2:
            self.parameters.show_status("NUC + BPR requires at least 2 frames per point.")
            return
        parameters = self.parameters.save_for_calibration()
        if parameters is None:
            return
        self.result_banner.clear()
        self._reset_samples()
        self._frame_count = parameters["average_frames"]
        self._mask_settings = dict(self.bpr_parameters.saved)
        self._show_mask_settings()
        self._cancel_result = ""
        self.request("EXEC nuc START", "Opening the shutter for unpatched RAW capture…")

    def capture(self, point):
        if point == "HIGH" and self.low_raw is None:
            self._cancel("The low-temperature RAW is unavailable. Start a new calibration.")
            return
        if self._frame_count is None:
            self.parameters.restore()
            self._frame_count = self.parameters.saved["average_frames"]
            self._mask_settings = dict(self.bpr_parameters.saved)
        try:
            self._sum = np.zeros(NUC_TABLE_BYTES // 2, dtype=np.uint32)
            if point == "LOW" and self._frame_count > 1:
                self._sum_squares = np.zeros(self._sum.size, dtype=np.uint64)
        except MemoryError:
            self._cancel("Toolkit could not allocate memory to average the RAW frames.")
            return
        self._collected = 0
        self._request_frame(point)

    def _request_frame(self, point):
        self._raw_transfer = self._frame = None
        self._retry_metadata = None
        self._raw_error = ""
        self._rejected_transfer = 0
        message = f"Receiving {point.lower()} RAW frame {self._collected + 1} / {self._frame_count}…"
        if not self.request(f"EXEC nuc CAPTURE {point}", message, quiet=bool(self._collected)):
            self._cancel("Toolkit could not request the next RAW frame.")

    def request(self, command, message, *, quiet=False):
        if not self._online:
            return False
        self.pending = command
        self.request_id = self.send(command, quiet=quiet)
        if not self.request_id:
            self.pending = ""
            self.refresh()
            return False
        self.notice.setText(message)
        self.state_changed.emit()
        return True

    def update_status(self, value):
        self.phase = value["nuc_phase"]
        tables = "Loaded" if value.get("nuc_table_loaded") else "Unavailable"
        state = "On" if value.get("nuc_active") else "Off"
        self.table_status.setText(f"K/B tables: {tables}    NUC: {state}")
        self.refresh()

    def reply(self, request_id, command, value):
        if request_id != self.request_id or command != self.pending:
            return
        self.pending = ""
        self.request_id = None
        if command.startswith("EXEC nuc CAPTURE "):
            if self._capture_cancelled:
                self._cancel()
            elif self._raw_error or not value.get("ok"):
                error = value.get("error", "NUC_FAILED")
                self._cancel(self._raw_error or self.errors.get(error, error))
            elif self._frame is None or self._raw_transfer is not None:
                self._cancel("The device replied before the RAW frame was verified.")
            else:
                self._accumulate_frame(command.rsplit(" ", 1)[-1])
            return
        if not value.get("ok"):
            error = value.get("error", "NUC_FAILED")
            message = self.errors.get(error, error)
            if command.startswith("EXEC nuc FINISH "):
                self._cancel(message)
                return
            self.notice.setText(message)
        elif command == "EXEC nuc START":
            self.notice.setText("Ready for low-temperature capture.")
        elif command.startswith("EXEC nuc FINISH "):
            self._point_finished(command.endswith(" HIGH"))
        elif command == "EXEC nuc CANCEL":
            self.notice.setText(self._cancel_result or "Calibration cancelled.")
            self._cancel_result = ""
        self.state_changed.emit()

    def receive_raw(self, frame, link_session):
        if self._capture_cancelled or self._raw_error:
            self.raw_failed(self._raw_error, frame.transfer_id)
            return
        try:
            if frame.kind == RAW_BEGIN:
                metadata = frame.json()
                point = self.pending.rsplit(" ", 1)[-1].lower()
                if (self._frame is not None or metadata.get("kind") != "nuc"
                    or metadata.get("stage") != f"nuc_{point}" or metadata.get("link_session") != link_session
                    or (metadata.get("width"), metadata.get("height"), metadata.get("container_bits")) != (640, 480, 16)):
                    raise ValueError("Unexpected RAW metadata for NUC calibration.")
                if self._retry_metadata is not None and metadata != self._retry_metadata:
                    raise ValueError("NUC RAW retry changed the sample identity.")
                self._raw_transfer = RawTransfer(frame, metadata, NUC_TABLE_BYTES)
                self._frame = bytearray()
            else:
                if self._raw_transfer is None:
                    raise ValueError("NUC RAW packet arrived before RAW_BEGIN.")
                self._raw_transfer.accept(frame)
                if frame.kind == RAW_DATA:
                    self._frame.extend(frame.payload)
                else:
                    self._raw_transfer = None
                    self.acknowledge(frame.transfer_id, True)
        except (ValueError, MemoryError) as exc:
            self.raw_failed(str(exc) or "Toolkit could not buffer the RAW frame.", frame.transfer_id)

    def retry_raw_crc(self, fault, send_status):
        if (not fault.payload_crc or fault.kind not in (RAW_DATA, RAW_END)
                or fault.request_id != self.request_id):
            return False
        return self._retry_raw(fault.transfer_id, send_status)

    def retry_raw_gap(self, frame, send_status):
        if (self._raw_transfer is None or frame.kind not in (RAW_DATA, RAW_END)
                or frame.sequence <= self._raw_transfer.sequence):
            return False
        return self._retry_raw(frame.transfer_id, send_status)

    def _retry_raw(self, transfer_id, send_status):
        transfer = self._raw_transfer
        if (transfer is None or transfer_id != transfer.transfer_id or self._retry_metadata is not None
                or self._capture_cancelled or self._raw_error):
            return False
        if not send_status(transfer_id, "RETRY"):
            return False
        self._retry_metadata = transfer.metadata
        self._raw_transfer = self._frame = None
        self.notice.setText("NUC RAW incomplete or corrupt. Retrying the same sample once…")
        return True

    def raw_failed(self, message, transfer_id=0):
        if message and not self._raw_error:
            self._raw_error = message
        if self._raw_transfer is not None:
            transfer_id = self._raw_transfer.transfer_id
        self._raw_transfer = self._frame = None
        if transfer_id and not self._rejected_transfer:
            self._rejected_transfer = transfer_id
            self.acknowledge(transfer_id, False)

    def cancel_raw(self):
        self._job = None
        if self.receiving_raw:
            self._capture_cancelled = True
            self.raw_failed("")
            if self._online:
                self.notice.setText("Cancelling RAW capture…")
                self.state_changed.emit()

    def _accumulate_frame(self, point):
        raw = np.frombuffer(self._frame, dtype="<u2")
        if raw.max() > self.raw_max:
            self._cancel("RAW exceeds the sensor bit depth. Check the unscaled calibration input.")
            return
        self._sum += raw
        if self._sum_squares is not None:
            try:
                self._sum_squares += np.square(raw, dtype=np.uint64)
            except MemoryError:
                self._cancel("Toolkit could not calculate Low temporal noise.")
                return
        self._frame = None
        self._collected += 1
        if self._collected < self._frame_count:
            self._request_frame(point)
            return
        try:
            self._average, std = point_statistics(self._sum, self._sum_squares, self._collected)
            if point == "LOW":
                self._low_std = std
            self._sum_squares = None
        except MemoryError:
            self._cancel("Toolkit could not allocate memory for the averaged RAW.")
            return
        self._sum = None
        if not self.request(f"EXEC nuc FINISH {point}", f"Toolkit averaged {self._collected} {point.lower()} RAW frames."):
            self._cancel("Toolkit could not confirm the completed RAW capture.")

    def _point_finished(self, high):
        average, self._average = self._average, None
        if not high:
            self.low_raw = average
            self.notice.setText(f"Toolkit averaged {self._collected} low-temperature RAW frames.")
            return
        self.notice.setText("Calculating K/B and preparing the BPR table…" if self.include_bpr
                            else "Detecting bad pixels and calculating K/B…")
        self._job = object()
        self.worker = Thread(
            target=self._calculate_pair,
            args=(self._job, self.low_raw, average, self._low_std, self._mask_settings, self.include_bpr, self.raw_max),
            daemon=True,
        )
        self.low_raw = self._low_std = None
        self.worker.start()

    def _calculate_pair(self, job, low, high, low_std, settings, include_bpr, raw_max):
        try:
            payload, count = build_masked_nt533_nuc_pair(
                low, high, low_std, settings, include_bpr=include_bpr, raw_max=raw_max,
            )
        except Exception as exc:
            self._processed.emit(job, None, 0, str(exc) or "Toolkit could not calculate K/B.")
        else:
            self._processed.emit(job, payload, count, "")

    def _pair_ready(self, job, payload, count, error):
        # A cancelled or disconnected run must never upload into a later session.
        if job is not self._job or not self._online or self.phase != 3:
            return
        self._job = None
        if error:
            self._cancel(error)
            return
        self._masked_count = count
        kind = "nuc_kb_bpr" if self.include_bpr else "nuc_kb_x8"
        self.uploader.start_payload(payload, kind, self.chunk, require_loaded=True)

    def _upload_changed(self, message, percent, busy, cancellable):
        self._transfer_cancellable = cancellable
        if not self._online:
            return
        if busy:
            self.notice.setText(message)
        elif percent == 100:
            summary = f"Masked {self._masked_count:,} pixels (K=128, B=0). "
            summary += "BPR table updated. BPR switch unchanged." if self.include_bpr else "BPR table unchanged."
            self._reset_samples()
            self.phase = 0
            self.notice.setText(f"Calibration complete. K/B saved and NUC active. {summary}")
            self.result_banner.show_success(
                "NUC + BPR Calibration Successful" if self.include_bpr else "NUC Calibration Successful",
                "K/B and BPR tables saved and loaded." if self.include_bpr
                else "K/B tables saved on the device. NUC is active.",
            )
            self.send("GET system status", quiet=True)
            self.send("LIST system settings", quiet=True)
        else:
            self._cancel(message)
            return
        self.state_changed.emit()

    def _reset_samples(self):
        self._job = self._mask_settings = self._sum_squares = self._low_std = None
        self._masked_count = 0
        self._retry_metadata = None
        self.low_raw = self._sum = self._average = self._raw_transfer = self._frame = None
        self._collected = self._rejected_transfer = 0
        self._frame_count = None
        self._raw_error = ""
        self._capture_cancelled = False

    def _cancel(self, result=""):
        self.raw_failed("")
        self._reset_samples()
        self._cancel_result = result
        if not self.request("EXEC nuc CANCEL", "Cancelling calibration…"):
            if self._online:
                self.notice.setText(result or "Could not cancel. Check device status.")
            self.state_changed.emit()

    def connected(self, chunk, joint_supported=False, sensor_bits=12):
        self.raw_max = (1 << sensor_bits) - 1 if type(sensor_bits) is int and 1 <= sensor_bits <= 16 else 4095
        self.joint_supported = joint_supported
        self._online = True
        self.chunk = chunk
        self.result_banner.clear()
        self.notice.clear()
        self.refresh()

    def expired(self, reason):
        self.result_banner.clear()
        self._online = False
        self.uploader.disconnected()
        self._online = True
        self.phase = 0
        self.pending = ""
        self.request_id = None
        self._reset_samples()
        self._cancel_result = ""
        self.notice.setText(self.errors.get(reason, reason))
        self.state_changed.emit()

    def disconnected(self):
        self.joint_supported = False
        self.result_banner.clear()
        self._online = False
        self.uploader.disconnected()
        self.available = False
        self.pending = ""
        self.request_id = None
        self.phase = 0
        self._reset_samples()
        self._cancel_result = ""
        self.table_status.clear()
        self.notice.setText("Device disconnected.")
        self.refresh()

    def reject(self):
        if self.receiving_raw:
            self.cancel_raw()
            return
        if self.pending:
            return
        transfer = self.transfer
        if transfer is not None:
            transfer.cancel()
        elif self.phase:
            self._cancel()
        else:
            self.parameters.save_on_close()
            super().reject()
