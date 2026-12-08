"""File transfer controls and validation for supported device targets."""

from pathlib import Path

from PyQt5.QtWidgets import QProgressBar
from thermal_toolkit.core.qt import (
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)
from thermal_toolkit.ui.widgets.groups import CollapsibleGroupBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from .cfg_upload import CFG_KINDS, DPC_TABLE_BYTES, FFC_SHADING_BYTES, MAX_CFG_BYTES, NUC_TABLE_BYTES
from .tdc_calibration import TDC_TABLE_BYTES, TDC_TARGETS, TDC_UPLOAD_KINDS

SINGLE_TABLE_LABELS = {
    "dpc": "DPC",
    "ffc_shading": "FFC Shading",
    **{kind: f"{channel} TDC" for channel, kind in TDC_TARGETS.items()},
}


class TableTransferPanel(CollapsibleGroupBox):
    """Enable upload only for file types advertised by the connected firmware."""

    def __init__(self, parent=None):
        super().__init__("File Transfer", parent)
        self.selected_path = None
        self.tdc_paths = {}
        self.nuc_k_path = self.nuc_b_path = None
        self.size_valid = False
        self.connected = self.blocked = self.busy = self.cfg_supported = False
        self.download_supported = False
        self.maximum = MAX_CFG_BYTES
        self.chunk = 256
        self.targets = {}
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setVerticalSpacing(5)
        self.type_combo = FocusWheelComboBox()
        self.type_combo.setMinimumContentsLength(12)
        self.type_combo.setSizeAdjustPolicy(self.type_combo.AdjustToMinimumContentsLengthWithIcon)
        for label, kind in (("Application CFG (tiffany_thermal.cfg)", "app_cfg"),
                            ("ISP CFG (isp_atto640_0.cfg)", "isp_cfg"),
                            ("NUC K/B (K.bin + B.bin)", "nuc_kb"),
                            ("DPC (dpc_table.bin)", "dpc"),
                            ("FFC Shading (ffc_shading.bin)", "ffc_shading"),
                            ("Sensor TDC (DCC_value.bin)", TDC_TARGETS["Sensor"]),
                            ("Lens TDC (LC_value.bin)", TDC_TARGETS["Lens"])):
            self.type_combo.addItem(label, kind)
        type_label = QLabel("File Type")
        type_label.setBuddy(self.type_combo)
        form.addRow(type_label)
        form.addRow(self.type_combo)
        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        self.file_edit = QLineEdit()
        self.file_edit.setReadOnly(True)
        self.file_edit.setPlaceholderText("Select a .cfg file")
        self.browse_btn = QPushButton("Browse")
        self.browse_btn.setProperty("buttonRole", "browse")
        file_row.addWidget(self.file_edit, 1)
        file_row.addWidget(self.browse_btn)
        self.file_label = QLabel("File")
        form.addRow(self.file_label, file_row)
        self.b_row = QWidget()
        b_layout = QHBoxLayout(self.b_row)
        b_layout.setContentsMargins(0, 0, 0, 0)
        b_layout.setSpacing(8)
        self.b_file = QLineEdit()
        self.b_file.setReadOnly(True)
        self.b_file.setPlaceholderText("Select B table")
        b_layout.addWidget(self.b_file, 1)
        self.b_browse = QPushButton("Browse")
        self.b_browse.setProperty("buttonRole", "browse")
        b_layout.addWidget(self.b_browse)
        self.b_label = QLabel("B File")
        form.addRow(self.b_label, self.b_row)
        self.size_label = QLabel("—")
        self.size_label.setWordWrap(True)
        form.addRow("Size", self.size_label)
        self.expected_label = QLabel()
        self.expected_label.setWordWrap(True)
        form.addRow("Expected", self.expected_label)
        self.destination_label = QLabel("Read from device after connection")
        self.destination_label.setWordWrap(True)
        form.addRow(QLabel("Device Path"))
        form.addRow(self.destination_label)
        layout.addLayout(form)
        self.validation_label = QLabel()
        self.validation_label.setWordWrap(True)
        layout.addWidget(self.validation_label)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.send_btn = QPushButton("Send File")
        self.send_btn.setObjectName("primaryButton")
        self.send_btn.setEnabled(False)
        self.send_btn.setToolTip("Send the selected file and wait for device save confirmation.")
        actions.addWidget(self.send_btn)
        self.receive_btn = QPushButton("Receive File")
        self.receive_btn.setObjectName("saveButton")
        self.receive_btn.setEnabled(False)
        self.receive_btn.setToolTip("Receive the selected device file type into the PC results folder.")
        actions.addWidget(self.receive_btn)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("stopButton")
        self.cancel_btn.setEnabled(False)
        actions.addWidget(self.cancel_btn)
        layout.addLayout(actions)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setEnabled(False)
        self.progress.setStyleSheet(
            "QProgressBar { border: 1px solid #424850; border-radius: 4px; "
            "background: #181a1e; color: #9ca7b3; text-align: center; min-height: 18px; }"
            "QProgressBar::chunk { background: #4783ab; border-radius: 3px; }"
        )
        layout.addWidget(self.progress)
        self.transfer_status = QLabel()
        self.transfer_status.setWordWrap(True)
        self.transfer_status.hide()
        layout.addWidget(self.transfer_status)
        self.browse_btn.clicked.connect(self.browse_file)
        self.b_browse.clicked.connect(self.browse_b_file)
        self.type_combo.currentIndexChanged.connect(self.refresh_validation)
        self.refresh_validation()

    def browse_file(self):
        kind = self.type_combo.currentData()
        selected = self._selected_file(kind)
        start = str(selected.parent) if selected is not None else ""
        path, _ = QFileDialog.getOpenFileName(
            self, "Select K Table" if kind == "nuc_kb" else "Select File", start,
            "Configuration (*.cfg)" if kind in CFG_KINDS else "Binary Tables (*.bin)"
        )
        if path:
            self.select_file(path)

    def _selected_file(self, kind):
        if kind == "nuc_kb":
            return self.nuc_k_path
        if kind in TDC_UPLOAD_KINDS:
            return self.tdc_paths.get(kind)
        return self.selected_path

    def select_file(self, path):
        kind = self.type_combo.currentData()
        if kind == "nuc_kb":
            self.nuc_k_path = Path(path)
        elif kind in TDC_UPLOAD_KINDS:
            self.tdc_paths[kind] = Path(path)
        else:
            self.selected_path = Path(path)
        self.progress.setValue(0)
        self.refresh_validation()

    def browse_b_file(self):
        selected = self.nuc_b_path or self.nuc_k_path
        start = str(selected.parent) if selected is not None else ""
        path, _ = QFileDialog.getOpenFileName(self, "Select B Table", start, "Binary Tables (*.bin)")
        if path:
            self.select_b_file(path)

    def select_b_file(self, path):
        self.nuc_b_path = Path(path)
        self.progress.setValue(0)
        self.refresh_validation()

    def upload_source(self):
        kind = self.type_combo.currentData()
        if kind == "nuc_kb":
            return self.nuc_k_path, self.nuc_b_path
        return self._selected_file(kind)

    def configure(self, capabilities):
        self.cfg_supported = capabilities.get("cfg_upload") is True
        self.download_supported = capabilities.get("file_download") is True
        self.maximum = min(MAX_CFG_BYTES, int(capabilities.get("cfg_max_bytes", MAX_CFG_BYTES)))
        self.chunk = int(capabilities.get("cfg_chunk", 256))
        self.targets = dict(capabilities.get("cfg_targets", {}))
        table_targets = capabilities.get("table_targets")
        if capabilities.get("table_upload") is True and isinstance(table_targets, dict):
            for kind in ("nuc_kb", *SINGLE_TABLE_LABELS):
                path = table_targets.get(kind)
                if isinstance(path, str) and path:
                    self.targets[kind] = path
        self.refresh_validation()

    def set_available(self, connected, blocked):
        self.connected, self.blocked = connected, blocked
        self._controls()

    def _controls(self):
        kind = self.type_combo.currentData()
        supported = self.cfg_supported if kind in CFG_KINDS else kind in self.targets
        available = self.connected and not self.busy and not self.blocked
        self.send_btn.setEnabled(available and supported and self.size_valid)
        source = self.targets.get(kind)
        self.receive_btn.setEnabled(
            available and self.download_supported and kind not in TDC_UPLOAD_KINDS
            and isinstance(source, str) and bool(source)
        )
        self.type_combo.setEnabled(not self.busy)
        self.browse_btn.setEnabled(not self.busy)
        self.b_browse.setEnabled(not self.busy)

    def transfer_state(self, message, percent, busy, cancellable):
        self.busy = busy
        self.transfer_status.setText(message)
        self.set_body_widget_visible(self.transfer_status, True)
        self.progress.setEnabled(True)
        self.progress.setValue(percent)
        self.cancel_btn.setEnabled(cancellable)
        self._controls()

    def expected_size(self):
        if self.type_combo.currentData() in CFG_KINDS:
            return None, f"1..{self.maximum:,} bytes"
        if self.type_combo.currentData() == "dpc":
            return DPC_TABLE_BYTES, f"{DPC_TABLE_BYTES:,} bytes (Novatek DPC)"
        if self.type_combo.currentData() == "ffc_shading":
            return FFC_SHADING_BYTES, f"{FFC_SHADING_BYTES:,} bytes (NT533 FFC Shading)"
        if self.type_combo.currentData() in TDC_UPLOAD_KINDS:
            return TDC_TABLE_BYTES, f"{TDC_TABLE_BYTES:,} bytes (640 × 480, little-endian float32)"
        return NUC_TABLE_BYTES, f"{NUC_TABLE_BYTES:,} bytes per file (640 × 480, 16-bit)"

    def refresh_validation(self, _index=None):
        kind = self.type_combo.currentData()
        self.type_combo.setToolTip(self.type_combo.currentText())
        is_nuc = kind == "nuc_kb"
        self.file_label.setText("K File" if is_nuc else "File")
        self.set_body_widget_visible(self.b_row, is_nuc)
        self.set_body_widget_visible(self.b_label, is_nuc)
        selected = self._selected_file(kind)
        self.file_edit.setText(selected.name if selected else "")
        self.file_edit.setToolTip(str(selected) if selected else "")
        self.b_file.setText(self.nuc_b_path.name if self.nuc_b_path else "")
        self.b_file.setToolTip(str(self.nuc_b_path) if self.nuc_b_path else "")
        self.size_valid = False
        expected, description = self.expected_size()
        self.expected_label.setText(description)
        if kind in CFG_KINDS:
            destination = self.targets.get(kind, "Read from device after connection")
        elif kind in SINGLE_TABLE_LABELS:
            destination = self.targets.get(kind, f"{SINGLE_TABLE_LABELS[kind]} transfer unavailable")
        else:
            directory = self.targets.get(kind)
            destination = f"{directory}/K.bin\n{directory}/B.bin" if directory else "NUC table upload unavailable"
        self.destination_label.setText(destination)
        file_placeholder = "Select a .cfg file" if kind in CFG_KINDS else "Select .bin file"
        self.file_edit.setPlaceholderText("Select K table" if is_nuc else file_placeholder)
        self._controls()
        tooltips = {
            "dpc": "Novatek SIE DPC table. The device reports when the saved table is loaded.",
            "nuc_kb": "NT533 Q7 K gains and signed B offsets. The device reports when the saved pair is loaded.",
            "ffc_shading": "NT533 shading table with its calibration header. FFC Shading uses the current device settings.",
        }
        if kind in TDC_UPLOAD_KINDS:
            tooltip = "NT533 TDC slope table for the selected component. The device reports when it is loaded into Liveview."
        else:
            tooltip = tooltips.get(kind, "Upload the complete CFG file. Liveview Restart loads the saved file.")
        self.expected_label.setToolTip(tooltip)
        self.size_label.setText("—")
        self.validation_label.setStyleSheet("")
        if is_nuc:
            self._validate_nuc_pair(expected)
            return
        if selected is None:
            self.validation_label.setText("Select a .cfg file to send." if kind in CFG_KINDS else "Select a .bin table to send.")
            return
        try:
            if not selected.is_file():
                raise ValueError("File not found or not a regular file.")
            size = selected.stat().st_size
            self.size_label.setText(f"{size:,} bytes")
            if kind in CFG_KINDS:
                if selected.suffix.lower() != ".cfg":
                    raise ValueError("Select a .cfg file.")
                if not 0 < size <= self.maximum:
                    raise ValueError(f"CFG size must be 1..{self.maximum:,} bytes.")
            else:
                if selected.suffix.lower() != ".bin":
                    raise ValueError("Select a .bin file.")
                if size != expected:
                    raise ValueError(f"Size mismatch: expected {expected:,} bytes.")
                if kind in TDC_UPLOAD_KINDS and size > self.maximum:
                    raise ValueError("The device upload limit is smaller than a TDC table.")
                with selected.open("rb") as source:
                    source.read(1)
        except (OSError, ValueError) as exc:
            self.validation_label.setStyleSheet("color: #f2b38b;")
            self.validation_label.setText(str(exc))
            return
        self.size_valid = True
        self.validation_label.setStyleSheet("color: #9bd3a8;")
        if kind in CFG_KINDS:
            message = "Ready to send the CFG file."
        else:
            label = SINGLE_TABLE_LABELS[kind]
            message = (f"Ready to send the {label} table." if kind in self.targets
                       else f"Size check passed. This firmware does not offer {label} transfer.")
        self.validation_label.setText(message)
        self._controls()

    def _validate_nuc_pair(self, expected):
        if not self.nuc_k_path or not self.nuc_b_path:
            self.validation_label.setText("Select both K and B .bin tables to send.")
            return
        try:
            if self.nuc_k_path.resolve() == self.nuc_b_path.resolve():
                raise ValueError("Select separate files for K and B.")
            sizes = []
            for label, path in (("K", self.nuc_k_path), ("B", self.nuc_b_path)):
                if path.suffix.lower() != ".bin" or not path.is_file():
                    raise ValueError(f"Select a .bin file for {label}.")
                size = path.stat().st_size
                if size != expected:
                    raise ValueError(f"{label} size mismatch: expected {expected:,} bytes.")
                sizes.append(size)
            self.size_label.setText(f"K {sizes[0]:,} bytes  ·  B {sizes[1]:,} bytes")
        except (OSError, ValueError) as exc:
            self.validation_label.setStyleSheet("color: #f2b38b;")
            self.validation_label.setText(str(exc))
            return
        self.size_valid = True
        self.validation_label.setStyleSheet("color: #9bd3a8;")
        self.validation_label.setText("Ready to send the K/B pair." if "nuc_kb" in self.targets
                                      else "Size check passed. This firmware does not offer K/B upload.")
        self._controls()
