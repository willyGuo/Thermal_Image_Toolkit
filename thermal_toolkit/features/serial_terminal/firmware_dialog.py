"""Toolkit workflow for rebooting NT533 into USB DFU and updating it."""
from pathlib import Path
from threading import Thread
import time

from PyQt5.QtCore import Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QProgressBar, QPushButton, QVBoxLayout,
)

from thermal_toolkit.core.paths import toolkit_root_path
from thermal_toolkit.ui.widgets.operation_result import OperationResultBanner
from .firmware_update import flash_bundle, read_bundle, scan_dfu


class FirmwareUpdateDialog(QDialog):
    state_changed = pyqtSignal()
    _scan_finished = pyqtSignal(object, object, str)
    _flash_progress = pyqtSignal(int, int, str)
    _flash_finished = pyqtSignal(str)

    def __init__(self, request_dfu, runtime_port_gone, release_port, parent, *, folder="", save_folder=None):
        super().__init__(parent)
        self.request_dfu = request_dfu
        self.runtime_port_gone = runtime_port_gone
        self.release_port = release_port
        self.save_folder = save_folder
        self.available = False
        self.bundle = None
        self.default_folder = toolkit_root_path() / "dfu_nt98533" / "dfu_image"
        self.selected_folder = Path(folder) if folder else self.default_folder
        self.phase = ""
        self.request_id = None
        self.run = None
        self.worker = None
        self.port_name = None
        self.setObjectName("firmwareUpdateDialog")
        self.setWindowTitle("Firmware Update")
        self.setWindowModality(Qt.WindowModal)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        form = QFormLayout()
        folder_row = QHBoxLayout()
        self.folder_path = QLineEdit()
        self.folder_path.setReadOnly(True)
        self.folder_path.setPlaceholderText("Select the dfu_image folder")
        self.browse_button = QPushButton("Browse")
        self.browse_button.clicked.connect(self.browse)
        folder_row.addWidget(self.folder_path, 1)
        folder_row.addWidget(self.browse_button)
        form.addRow("DFU Images", folder_row)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("App Only (rootfs)", True)
        self.mode_combo.addItem("Full Update (dfu.cfg)", False)
        form.addRow("Update Mode", self.mode_combo)
        layout.addLayout(form)
        self.mode_description = QLabel()
        self.mode_description.setWordWrap(True)
        layout.addWidget(self.mode_description)
        self.plan = QPlainTextEdit()
        self.plan.setReadOnly(True)
        self.plan.setFixedHeight(174)
        layout.addWidget(self.plan)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.result_banner = OperationResultBanner(self)
        layout.addWidget(self.result_banner)
        self.status = QLabel("Choose the DFU images to see which partitions will be updated.")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.start_button = QPushButton("Update Firmware")
        self.start_button.setObjectName("primaryButton")
        self.close_button = QPushButton("Close")
        for button in (self.start_button, self.close_button):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        self.start_button.clicked.connect(self.start)
        self.close_button.clicked.connect(self.reject)
        layout.addLayout(buttons)
        self._scan_finished.connect(self.scan_finished)
        self._flash_progress.connect(self.flash_progress)
        self._flash_finished.connect(self.finish_flash)
        self.mode_combo.currentIndexChanged.connect(lambda _index: self.select_folder(self.selected_folder))
        self.refresh()

    @property
    def active(self):
        return bool(self.phase)

    def open_update(self, port_name):
        self.port_name = port_name
        self.select_folder(self.selected_folder)
        self.show()

    def refresh(self):
        self.start_button.setEnabled(self.available and self.bundle is not None and not self.active)
        self.browse_button.setEnabled(not self.active)
        self.mode_combo.setEnabled(not self.active)
        self.close_button.setEnabled(not self.active)

    def browse(self):
        if self.active:
            return
        start_path = self.selected_folder
        if not start_path.is_dir():
            start_path = next((parent for parent in start_path.parents if parent.is_dir()), toolkit_root_path())
        folder = QFileDialog.getExistingDirectory(self, "Select dfu_image", str(start_path))
        if folder:
            self.select_folder(folder)
            if self.save_folder is not None:
                try:
                    self.save_folder(str(self.selected_folder))
                except OSError as exc:
                    self.status.setText(f"{self.status.text()}\nCould not save the selected folder. {exc}")

    def select_folder(self, folder):
        if self.active:
            return
        self.mode_description.setText(
            "Update the App by writing rootfs.squash.bin.raw only."
            if self.mode_combo.currentData() else
            "Update all partitions enabled in the package's dfu.cfg."
        )
        self.result_banner.clear()
        self.plan.clear()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        try:
            self.bundle = read_bundle(folder, app_only=self.mode_combo.currentData())
        except (OSError, ValueError) as exc:
            self.bundle = None
            self.status.setText(str(exc))
        else:
            lines = [f"Firmware version  {self.bundle.version}"]
            lines.extend(f"{image.key}  {image.path.name}  ({image.size:,} bytes)"
                         for image in self.bundle.images)
            self.plan.setPlainText("\n".join(lines))
            self.status.setText("The device will reboot into USB DFU. Keep the USB cable connected until the update finishes.")
        self.selected_folder = self.bundle.folder if self.bundle else Path(folder)
        path = str(self.selected_folder)
        self.folder_path.setText(path)
        self.folder_path.setToolTip(path)
        self.folder_path.setCursorPosition(len(path))
        self.refresh()

    def start(self):
        if not self.start_button.isEnabled():
            return
        previous = self.bundle
        self.select_folder(previous.folder)
        if self.bundle != previous:
            if self.bundle:
                self.status.setText("The DFU bundle changed. Review the updated list before starting.")
            return
        self.run = object()
        self.phase = "preflight"
        self.progress.setRange(0, sum(image.size for image in self.bundle.images))
        self.progress.setValue(0)
        self.status.setText("Checking for existing USB DFU devices...")
        self.state_changed.emit()
        self.scan()

    def scan(self):
        self.worker = Thread(target=self.scan_worker, args=(self.run, self.bundle),
                             name="NT533 DFU detection", daemon=True)
        self.worker.start()

    def scan_worker(self, run, bundle):
        try:
            devices = scan_dfu(bundle)
        except (OSError, RuntimeError, ValueError) as exc:
            self._scan_finished.emit(run, None, str(exc))
        else:
            self._scan_finished.emit(run, devices, "")

    def scan_finished(self, run, devices, error):
        if run is not self.run:
            return
        if error:
            self.finish(error)
            return
        if self.phase == "preflight":
            if devices:
                self.finish("A USB DFU device is already connected. Disconnect it before updating through Virtual COM.")
                return
            self.phase = "request"
            self.status.setText("Requesting DFU reboot over Virtual COM...")
            self.request_id = self.request_dfu()
            if self.request_id is None:
                self.finish("The DFU reboot command could not be sent.")
        elif self.phase == "waiting":
            self.check_dfu_handoff(run, devices)

    def check_dfu_handoff(self, run, devices):
        if len(devices) > 1:
            self.finish("More than one NT98533 DFU device appeared. No firmware was sent.")
            return
        port_gone = self.runtime_port_gone(self.port_name)
        if devices and port_gone:
            self.phase = "flashing"
            self.release_port()
            self.worker = Thread(target=self.flash_worker, args=(self.bundle, devices),
                                 name="NT533 firmware update", daemon=True)
            self.worker.start()
            return

        self.runtime_disconnected |= port_gone
        if time.monotonic() < self.deadline:
            self.status.setText("Virtual COM disconnected. Waiting for USB DFU (07b4:0109)..."
                                if port_gone else f"Waiting for {self.port_name} to disconnect after the reboot request...")
            QTimer.singleShot(800, lambda: self.scan() if run is self.run else None)
            return
        if port_gone:
            detail = "Virtual COM disconnected, but Windows did not detect USB DFU (07b4:0109)."
        elif self.runtime_disconnected:
            detail = f"{self.port_name} disappeared and returned without entering USB DFU."
        else:
            detail = f"{self.port_name} stayed connected after the reboot request."
        self.finish(detail + " No firmware was sent.")

    def acknowledged(self, request_id, value):
        if self.phase != "request" or request_id != self.request_id:
            return
        if value.get("ok") is not True or value.get("accepted") != "firmware_dfu":
            error = value.get("error", "Invalid DFU reboot acknowledgement.")
            self.finish(f"DFU reboot rejected: {error}")
            return
        self.phase = "waiting"
        self.deadline = time.monotonic() + 60
        self.runtime_disconnected = False
        self.status.setText("Waiting for the Virtual COM port to disappear and the USB DFU device to appear...")
        self.scan()

    def command_failed(self, request_id, message):
        if self.phase in ("request", "waiting") and request_id == self.request_id:
            self.finish(message)

    def com_disconnected(self):
        if self.phase in ("preflight", "request"):
            self.finish("Virtual COM disconnected before the device confirmed its DFU reboot. No firmware was sent.")

    def flash_worker(self, bundle, devices):
        try:
            flash_bundle(bundle, devices, self._flash_progress.emit)
        except (OSError, RuntimeError, ValueError) as exc:
            self._flash_finished.emit(str(exc))
        else:
            self._flash_finished.emit("")

    def flash_progress(self, current, total, message):
        self.progress.setRange(0, total)
        self.progress.setValue(current)
        self.status.setText(message)

    def finish_flash(self, error):
        self.finish(error or "Firmware written. Reconnect Virtual COM when it reappears.")
        if not error:
            self.result_banner.show_success(
                "Firmware Update Successful",
                "Firmware written. Reconnect Virtual COM when it reappears.",
            )

    def finish(self, message):
        self.result_banner.clear()
        self.run = None
        self.phase = ""
        self.request_id = None
        self.status.setText(message)
        self.state_changed.emit()

    def reject(self):
        if not self.active:
            super().reject()
