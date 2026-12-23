"""Guided PC-side bad pixel calibration using acknowledged Virtual COM RAW."""
import json
from pathlib import Path
from threading import Thread

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QLayout, QPushButton, QVBoxLayout

from thermal_toolkit.core.constants import BPR_AVERAGE_FRAME_RANGE, BPR_BLACKBODY_TEMPERATURE_RANGE
from thermal_toolkit.core.paths import unique_result_dir
from thermal_toolkit.core.settings import default_toolkit_settings, validated_terminal_bpr_calibration
from thermal_toolkit.features.bpr.calibration_run import run_static_calibration
from thermal_toolkit.ui.widgets.inputs import FocusWheelDoubleSpinBox, FocusWheelSpinBox, static_bpr_parameter_fields
from thermal_toolkit.ui.widgets.operation_result import OperationResultBanner
from .calibration_parameters import CalibrationParameters


def capture_inputs(directory, request_id, session_id, width, height, count):
    """Return exactly the frames committed by the RAW writer for this point."""
    directory = Path(directory)
    records = [json.loads(line) for line in
               (directory / "frames.jsonl").read_text(encoding="utf-8").splitlines()]
    records.sort(key=lambda record: record["frame_index"])
    if len(records) != count or any(
        record.get("frame_index") != index or record.get("request_id") != request_id or
        record.get("session_id") != session_id or record.get("stage") != "original" or
        record.get("kind") != "recording" or
        (record.get("width"), record.get("height")) != (width, height)
        for index, record in enumerate(records)
    ):
        raise ValueError("Incomplete or mismatched BPR RAW capture.")
    return [directory / record["filename"] for record in records]


class BprCalibrationDialog(QDialog):
    state_changed = pyqtSignal()
    _processed = pyqtSignal(object, str)
    errors = {
        "RAW_CAPTURE_BUSY": "The device is busy. Wait for the capture or shutter calibration and retry.",
        "RAW_LIVEVIEW_UNAVAILABLE": "Start Liveview and retry.",
        "BPR_SHUTTER_CLOSED": "Open the shutter in Device Settings and retry.",
        "BPR_DPC_BYPASS_FAILED": "Could not bypass ISP DPC. Check Liveview and retry.",
    }

    def __init__(self, start_capture, stop_capture, upload, cancel_upload, output_root, params, save_params, parent):
        super().__init__(parent)
        self.start_capture = start_capture
        self.stop_capture = stop_capture
        self.upload = upload
        self.cancel_upload = cancel_upload
        self.output_root = output_root
        self.phase = ""
        self.available = False
        self.capture_request = None
        self.cancelling = False
        self.upload_cancellable = False
        self.worker = None
        self.upload_allowed = False
        self.low = None
        self._processed.connect(self.processing_finished)
        self.setObjectName("calibrationDialog")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setWindowTitle("Calibrate BPR")
        self.setWindowModality(Qt.WindowModal)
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
        self.notice = QLabel()
        self.notice.setObjectName("calibrationStatus")
        self.notice.setMinimumWidth(440)
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.instruction)
        temperature_fields = []
        for key, label in (("temperature_a", "Blackbody Low (°C)"), ("temperature_b", "Blackbody High (°C)")):
            field = FocusWheelDoubleSpinBox()
            field.setRange(*BPR_BLACKBODY_TEMPERATURE_RANGE)
            temperature_fields.append((key, label, field))
        frames = FocusWheelSpinBox()
        frames.setRange(*BPR_AVERAGE_FRAME_RANGE)
        self.parameters = CalibrationParameters(
            "BPR", [("average_frames", "Average Frames per Point", frames),
                    *temperature_fields, *static_bpr_parameter_fields()],
            validated_terminal_bpr_calibration(params), save_params, validate=self.validate_parameters,
        )
        layout.addWidget(self.parameters)
        layout.addWidget(self.notice)
        buttons = QHBoxLayout()
        self.default_button = QPushButton("Default")
        self.default_button.setAutoDefault(False)
        self.default_button.clicked.connect(self.reset_defaults)
        buttons.addWidget(self.default_button)
        buttons.addStretch()
        self.capture_button = QPushButton()
        self.capture_button.setObjectName("primaryButton")
        self.cancel_button = QPushButton()
        for button in (self.capture_button, self.cancel_button):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        self.capture_button.clicked.connect(self.capture)
        self.cancel_button.clicked.connect(self.reject)
        layout.addLayout(buttons)
        self.refresh()

    def open_calibration(self, dimensions):
        self.result_banner.clear()
        self.dimensions = dimensions
        self.upload_allowed = True
        self.low = None
        self.phase = "confirm"
        self.parameters.restore()
        self.notice.clear()
        self.state_changed.emit()
        self.show()

    @staticmethod
    def validate_parameters(values):
        if values["dead_dn"] >= values["saturated_dn"]:
            return "Saturated threshold must be greater than the dead threshold."
        if values["temperature_a"] >= values["temperature_b"]:
            return "Blackbody High must be greater than Blackbody Low."
        return ""

    def reset_defaults(self):
        self.parameters.restore(default_toolkit_settings()["terminal_bpr_calibration"])

    def refresh(self):
        ready = self.phase in ("confirm", "low", "high")
        self.default_button.setVisible(self.phase == "confirm")
        self.parameters.setEnabled(self.phase in ("", "confirm"))
        if self.phase == "confirm":
            self.instruction.setText(
                "Start Liveview with the shutter open. This updates only the BPR table. "
                "When switching from the old method, run Calibrate NUC + BPR first."
            )
            self.capture_button.setText("Start Calibration")
        elif ready:
            temperature_key = "temperature_a" if self.phase == "low" else "temperature_b"
            temperature = self._capture_params[temperature_key]
            self.instruction.setText(
                f"Fill the image with the {self.phase.upper()} blackbody at {temperature:g} °C. "
                f"Wait until stable, then capture {self._frame_count} RAW frames."
            )
            self.capture_button.setText(f"Capture {self.phase.title()}")
        else:
            self.instruction.setText({
                "processing": "Calculating the static mask and comparing the previous method…",
                "upload": "Sending dpc_table.bin to the device.",
            }.get(self.phase, ""))
        self.instruction.setVisible(bool(self.instruction.text()))
        self.notice.setVisible(bool(self.notice.text()))
        self.capture_button.setVisible(ready)
        self.capture_button.setEnabled(ready and self.available and self.capture_request is None)
        self.cancel_button.setText("Cancel" if self.phase else "Close")
        self.cancel_button.setEnabled(
            not self.cancelling and self.phase != "processing" and
            (self.phase != "upload" or self.upload_cancellable)
        )

    def capture(self):
        if not self.capture_button.isEnabled():
            return
        if self.phase == "confirm":
            parameters = self.parameters.save_for_calibration()
            if parameters is None:
                return
            self._capture_params = parameters
            self._frame_count = parameters["average_frames"]
            self.phase = "low"
            self.state_changed.emit()
            return
        self.capture_request = self.start_capture(self._frame_count)
        if self.capture_request is None:
            self.notice.setText("Could not queue RAW capture. Check the COM connection.")
        else:
            self.notice.setText(f"Receiving {self.phase.upper()} RAW: 0 / {self._frame_count}")
        self.state_changed.emit()

    def capture_failed(self, request_id, error):
        if request_id is None or request_id != self.capture_request:
            return
        self.capture_request = None
        if self.cancelling:
            self.finish("Calibration cancelled. Captured frames are kept on the PC.")
            return
        self.notice.setText(self.errors.get(error, error))
        self.state_changed.emit()

    def recording_event(self, request_id, value):
        if request_id is None or request_id != self.capture_request:
            return
        if value.get("active"):
            if not self.cancelling:
                self.notice.setText(f"Receiving {self.phase.upper()} RAW: {value.get('saved', 0)} / {self._frame_count}")
        elif self.cancelling or not self.recording_complete(value):
            self.capture_failed(request_id, value.get("pc_error") or value.get("reason") or "RAW capture incomplete.")

    def recording_complete(self, value):
        return (
            value.get("target") == value.get("saved") == self._frame_count
            and not value.get("pc_error")
            and value.get("reason") == "requested image count reached"
        )

    def recording_saved(self, request_id, value, directory):
        if request_id is None or request_id != self.capture_request:
            return
        if self.cancelling:
            self.capture_failed(request_id, "Calibration cancelled.")
            return
        if not directory or not self.recording_complete(value):
            self.capture_failed(request_id, "Could not verify the saved BPR RAW frames.")
            return
        point = (directory, request_id, value["session_id"])
        self.capture_request = None
        if self.phase == "low":
            self.low = point
            self.phase = "high"
            self.notice.setText(f"LOW saved: {self._frame_count} / {self._frame_count}.")
            self.state_changed.emit()
            return
        self.phase = "processing"
        self.notice.setText(f"HIGH saved: {self._frame_count} / {self._frame_count}.")
        self.state_changed.emit()
        params = self._capture_params
        self.worker = Thread(
            target=self.process, args=(self.low, point, self.dimensions, params, self.output_root()),
            name="Virtual COM BPR calibration", daemon=True,
        )
        self.worker.start()

    def process(self, low, high, dimensions, params, output_root):
        try:
            width, height, sensor_bits = dimensions
            low_files = capture_inputs(*low, width, height, params["average_frames"])
            high_files = capture_inputs(*high, width, height, params["average_frames"])
            out, _, _, metadata, _, _ = run_static_calibration(
                low_files, high_files, width, height,
                (1 << sensor_bits) - 1, params,
                lambda: unique_result_dir(output_root, "bad_pixel_calibration"),
            )
        except Exception as exc:
            self._processed.emit(None, str(exc))
        else:
            self._processed.emit((out, metadata), "")

    def processing_finished(self, result, error):
        if result is None:
            self.finish(f"Bad pixel calibration failed. {error}")
            return
        out, metadata = result
        self.parent().result_saved.emit(str(out))
        self._result_summary = f"{metadata['union_count']:,} static bad pixels. "
        self.parent().append_record("BPR", self._result_summary + f"Results saved to {out}")
        if not metadata["dpc_table_generated"]:
            self.finish(metadata["dpc_table_skip_reason"])
            return
        if not self.upload_allowed:
            self.finish(f"Device disconnected. DPC table saved on PC at {out}.")
            return
        self.phase = "upload"
        self.upload_cancellable = False
        self.state_changed.emit()
        if not self.upload(out / "dpc_table.bin") and self.phase == "upload":
            self.finish(f"DPC table saved to {out}. Device upload could not start.")

    def update_upload(self, message, percent, busy, cancellable):
        if self.phase != "upload":
            return
        self.upload_cancellable = cancellable
        if busy:
            self.notice.setText(message)
            self.refresh()
        else:
            self.finish(message)
            if percent == 100:
                self.result_banner.show_success("BPR Calibration Successful", self._result_summary + message)

    def finish(self, message):
        self.phase = ""
        self.capture_request = None
        self.low = None
        self.cancelling = False
        self.upload_cancellable = False
        self.notice.setText(message)
        self.state_changed.emit()

    def disconnected(self):
        self.upload_allowed = False
        if self.phase == "processing":
            self.notice.setText("Device disconnected. Finishing calibration on the PC.")
        elif self.phase:
            self.finish("Device disconnected. Captured RAW files are kept on the PC.")

    def reject(self):
        if self.phase == "processing" or self.cancelling:
            return
        if self.phase == "upload":
            if self.upload_cancellable:
                self.cancel_upload()
            return
        if self.capture_request is not None:
            if self.stop_capture():
                self.cancelling = True
                self.notice.setText("Stopping capture...")
                self.refresh()
            return
        if self.phase in ("", "confirm"):
            self.parameters.save_on_close()
        self.finish("")
        super().reject()
