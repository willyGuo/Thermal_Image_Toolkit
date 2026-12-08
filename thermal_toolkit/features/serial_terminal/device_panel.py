"""Controls populated from the connected device's settings schema."""
import math
import re
from PyQt5.QtCore import QRegularExpression, pyqtSignal
from PyQt5.QtGui import QColor, QRegularExpressionValidator
from PyQt5.QtWidgets import QMessageBox, QProgressBar, QStyledItemDelegate
from thermal_toolkit.core.constants import UVC_FPS_OPTIONS
from thermal_toolkit.core.qt import (
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget, Qt,
)
from thermal_toolkit.ui.widgets.groups import CollapsibleGroupBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox, FocusWheelDoubleSpinBox, FocusWheelSpinBox
from .commands import (
    CFG_KEYS, GROUP_LABELS, GSK_READ_COMMAND, GSK_WRITE_COMMAND,
    LENS_TEMPERATURE_COMMAND, SENSOR_TEMPERATURE_COMMAND, TEMPERATURE_COMMANDS, setting_command,
)


FFC_RAW_COMMAND = "EXEC ffc RUN RAW"


SETTING_LABELS = {
    "agc_weighted_enable": "Enable",
    "agc_histogram_p1_p99_enable": "Enable",
    "agc_weighted_gain_limit": "Gain Limit High",
    "agc_weighted_gain_limit_low": "Gain Limit Low",
    "agc_weighted_gain_limit_high_span_dn": "Gain Limit High Span (DN)",
    "agc_weighted_band_weight": "CDF Band Weight",
    "agc_weighted_band_low_percentile": "CDF Band Low Percentile",
    "agc_weighted_band_high_percentile": "CDF Band High Percentile",
    "fps": "FPS",
    "gamma": "Gamma",
    "shutter": "Position",
    "shutter_interval_sec": "Periodic FFC Interval (s)",
    "tdc_sensor_enable": "Sensor TDC",
    "tdc_lens_enable": "Lens TDC",
    "tdc_sensor_reference_temperature_c": "Sensor Reference Temperature (°C)",
    "tdc_lens_reference_temperature_c": "Lens Reference Temperature (°C)",
    "raw_temporal_denoise_legacy_enable": "Enable",
    "raw_temporal_denoise_spatial_enable": "Enable",
    "raw_temporal_denoise_spatial_kernel_size": "Mean Filter Size",
    "raw_temporal_denoise_motion_protection_enable": "Enable",
    "raw_temporal_denoise_threshold_dn": "Difference Threshold (DN)",
    "raw_temporal_denoise_legacy_history_limit_dn": "History Correction Limit (DN)",
    "raw_temporal_denoise_motion_history_limit_dn": "History Correction Limit (DN)",
}

RUNTIME_GROUPS = {"gamma": "Gamma", "shutter": "Shutter"}
GROUP_SECTIONS = (
    ("Liveview & Display", ("Liveview", "Display", "Gamma")),
    ("Contrast (AGC)", ("Weighted Mapping", "Percentile Linear")),
    ("Denoise", ("Spatial Mean", "Temporal Basic", "Temporal Motion")),
    ("Correction & Shutter", ("BPR", "TDC", "NUC", "FFC", "Shutter")),
)


def _setting_group(item):
    key = item["key"]
    if key in RUNTIME_GROUPS:
        return RUNTIME_GROUPS[key]
    return GROUP_LABELS.get(CFG_KEYS[key][0], item["group"])


def _is_switch(item):
    return item["key"] != "output_mode" and (item["min"], item["max"], item["step"]) == (0, 1, 1)


class _GroupSectionDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.data(Qt.UserRole) is None:
            option.font.setBold(True)
        else:
            option.text = "\u2002" + option.text


class DevicePanel(QWidget):
    command = pyqtSignal(str)
    nuc_calibration_requested = pyqtSignal()
    tdc_calibration_requested = pyqtSignal()
    bpr_calibration_requested = pyqtSignal()
    firmware_update_requested = pyqtSignal()

    def __init__(self, connection, file_transfer, parent=None):
        super().__init__(parent)
        self.setObjectName("virtualComControls")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.schema = {}
        self.ready = False
        self.capture_active = False
        self.control_pending = False
        self.unsupported_actions = {"NUC", "BPR", "TDC", "FIRMWARE", FFC_RAW_COMMAND, *TEMPERATURE_COMMANDS}
        self.action_buttons = {}
        self.read_status = self._action_button("Read Status", "GET system status")

        self.settings_section = CollapsibleGroupBox("Device Settings")
        form = QFormLayout(self.settings_section)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setVerticalSpacing(6)
        self.group = FocusWheelComboBox()
        self.group.setItemDelegate(_GroupSectionDelegate(self.group))
        self.key = FocusWheelComboBox()
        self.key.setMinimumContentsLength(12)
        self.key.setSizeAdjustPolicy(self.key.AdjustToMinimumContentsLengthWithIcon)
        self.value = FocusWheelDoubleSpinBox()
        self.value.setKeyboardTracking(False)
        self.choice = FocusWheelComboBox()
        form.addRow("Group", self.group)
        form.addRow("Setting", self.key)
        form.addRow("Value", self.value)
        form.addRow("Choice", self.choice)
        self.value_label = form.labelForField(self.value)
        self.choice_label = form.labelForField(self.choice)
        self.choice.hide()
        self.choice_label.hide()
        buttons = QHBoxLayout()
        self.apply = QPushButton("Write")
        self.apply.setObjectName("primaryButton")
        self.read = QPushButton("Read")
        self.refresh = QPushButton("Read All")
        buttons.setSpacing(8)
        for button in (self.apply, self.read, self.refresh):
            buttons.addWidget(button, 1)
        form.addRow(buttons)
        self.apply_hint = QLabel("Connect to read the device settings.")
        self.apply_hint.setWordWrap(True)
        form.addRow(self.apply_hint)
        maintenance = CollapsibleGroupBox("Maintenance")
        layout = QVBoxLayout(maintenance)
        layout.setSpacing(8)
        layout.addWidget(self._action_button("Restart Liveview", "EXEC liveview RESTART", "primaryButton"))
        self.firmware_update = self._action_button("Firmware Update", "FIRMWARE", "warningButton")
        self.firmware_update.setEnabled(False)
        layout.addWidget(self.firmware_update)
        capture = CollapsibleGroupBox("RAW Capture to PC")
        form = QFormLayout(capture)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.snapshot_stage = FocusWheelComboBox()
        self.snapshot_stage.setAccessibleName("Snapshot Stage")
        self.snapshot_stage.addItem("All available stages", "all")
        self.record_stage = FocusWheelComboBox()
        self.record_stage.setAccessibleName("Recording Stage")
        for label, stage in (("Original RAW", "original"), ("Corrected RAW (before denoise)", "corrected"),
                             ("Post Denoise RAW", "dns"), ("AGC Output RAW", "agc")):
            self.snapshot_stage.addItem(label, stage)
            self.record_stage.addItem(label, stage)
        self.record_stage.setCurrentIndex(1)
        for combo in (self.snapshot_stage, self.record_stage):
            combo.setMinimumContentsLength(12)
            combo.setSizeAdjustPolicy(combo.AdjustToMinimumContentsLengthWithIcon)
            combo.currentIndexChanged.connect(lambda _index, c=combo: c.setToolTip(c.currentText()))
            combo.setToolTip(combo.currentText())
        self.snapshot = QPushButton("Snapshot")
        self.snapshot.setObjectName("snapshotButton")
        form.setVerticalSpacing(6)
        form.addRow(self.snapshot_stage)
        form.addRow(self.snapshot)

        recording_label = QLabel("Recording Stage")
        recording_label.setBuddy(self.record_stage)
        form.addRow(recording_label)
        form.addRow(self.record_stage)
        self.record_count = FocusWheelSpinBox()
        self.record_count.setRange(1, 1000000)
        self.record_count.setValue(30)
        form.addRow("Images", self.record_count)
        buttons = QHBoxLayout()
        self.start = QPushButton("Start Recording")
        self.start.setObjectName("startButton")
        self.stop = QPushButton("Stop")
        self.stop.setObjectName("stopButton")
        buttons.setSpacing(8)
        buttons.addWidget(self.start, 1)
        buttons.addWidget(self.stop, 1)
        form.addRow(buttons)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("RAW capture progress")
        self.progress.setRange(0, 100)
        self.progress.setStyleSheet(
            "QProgressBar { border: 1px solid #424850; border-radius: 4px; "
            "background: #181a1e; color: #d7dde5; text-align: center; min-height: 18px; }"
            "QProgressBar::chunk { background: #4783ab; border-radius: 3px; }"
        )
        self.capture_status = QLabel()
        self.capture_status.setWordWrap(True)
        self.reset_capture_status()
        form.addRow(self.progress)
        form.addRow(self.capture_status)

        calibration = CollapsibleGroupBox("Calibration")
        calibration.setObjectName("terminalCalibration")
        layout = QGridLayout(calibration)
        layout.addWidget(self._action_button("Calibrate BPR", "BPR", "captureButton"), 0, 0, 1, 2)
        layout.addWidget(self._action_button("Calibrate TDC", "TDC", "tdcCalibrationButton"), 1, 0, 1, 2)
        layout.addWidget(self._action_button("Calibrate NUC", "NUC", "startButton"), 2, 0, 1, 2)
        layout.addWidget(self._action_button("Run FFC", "EXEC ffc RUN", "snapshotButton"), 3, 0)
        layout.addWidget(self._action_button("FFC Shading", "EXEC ffc SHADING", "snapshotButton"), 3, 1)
        layout.addWidget(self._action_button("Run FFC + Save RAW", FFC_RAW_COMMAND, "snapshotButton"), 4, 0, 1, 2)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

        self.sensors_section = CollapsibleGroupBox("Sensor && Lens")
        grid = QGridLayout(self.sensors_section)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        self.sensor_temperature = QLabel("Not read")
        self.lens_temperature = QLabel("Not read")
        for row, (title, label, command) in enumerate((
            ("Sensor Temp (°C)", self.sensor_temperature, SENSOR_TEMPERATURE_COMMAND),
            ("Lens Temp (°C)", self.lens_temperature, LENS_TEMPERATURE_COMMAND),
        )):
            grid.addWidget(QLabel(title), row, 0)
            grid.addWidget(label, row, 1)
            grid.addWidget(self._action_button("Read", command), row, 2)

        self.gsk_supported = False
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet("background-color: #424850;")
        self.gsk_input = QLineEdit()
        self.gsk_input.setAccessibleName("GSK hexadecimal value")
        self.gsk_input.setToolTip("Enter a hexadecimal value from 0000 to 03FF.")
        self.gsk_input.setPlaceholderText("----")
        self.gsk_input.setFixedWidth(88)
        self.gsk_input.setValidator(QRegularExpressionValidator(
            QRegularExpression("[0-9A-Fa-f]{1,4}"), self.gsk_input
        ))
        prefix = QLabel("0x", self.gsk_input)
        prefix.setAttribute(Qt.WA_TransparentForMouseEvents)
        prefix.setStyleSheet("color: #929aa3; background: transparent;")
        prefix_layout = QHBoxLayout(self.gsk_input)
        prefix_layout.setContentsMargins(8, 0, 0, 0)
        prefix_layout.addWidget(prefix)
        prefix_layout.addStretch()
        self.gsk_input.setTextMargins(20, 0, 0, 0)

        gsk_label = QLabel("GSK")
        gsk_label.setBuddy(self.gsk_input)
        self.gsk_read = QPushButton("Read")
        self.gsk_write = QPushButton("Write")
        self.gsk_write.setObjectName("primaryButton")
        self.gsk_write.setToolTip("Apply GSK now and save it to CFG on supported firmware.")
        self.gsk_status = QLabel()
        self.gsk_status.setWordWrap(True)
        grid.addWidget(divider, 2, 0, 1, 4)
        grid.addWidget(gsk_label, 3, 0)
        grid.addWidget(self.gsk_input, 3, 1, Qt.AlignLeft)
        grid.addWidget(self.gsk_read, 3, 2)
        grid.addWidget(self.gsk_write, 3, 3)
        grid.addWidget(self.gsk_status, 4, 1, 1, 3)
        self._gsk_row = (divider, gsk_label, self.gsk_input, self.gsk_read, self.gsk_write)
        self.gsk_read.clicked.connect(lambda: self.command.emit(GSK_READ_COMMAND))
        self.gsk_write.clicked.connect(self._write_gsk)
        self.gsk_input.textChanged.connect(self._gsk_input_changed)

        sections = QVBoxLayout(self)
        sections.setContentsMargins(0, 0, 4, 0)
        sections.setSpacing(10)
        for section in (connection, self.settings_section, self.sensors_section, capture, calibration, maintenance, file_transfer):
            sections.addWidget(section)
        sections.addStretch()

        self.group.currentIndexChanged.connect(self._group_changed)
        self.key.currentIndexChanged.connect(self._key_changed)
        self.choice.currentIndexChanged.connect(self._update_apply_enabled)
        self.refresh.clicked.connect(lambda: self.command.emit("LIST system settings"))
        self.read.clicked.connect(self._read)
        self.apply.clicked.connect(self._apply)
        self.snapshot.clicked.connect(lambda: self._capture("EXEC raw SNAPSHOT " + self.snapshot_stage.currentData()))
        self.start.clicked.connect(lambda: self._capture(f"EXEC raw RECORD {self.record_stage.currentData()} {self.record_count.value()}"))
        self.stop.clicked.connect(lambda: self.command.emit("EXEC raw STOP"))
        self.set_ready(False)

    def _action_button(self, title, command, style_name=""):
        button = QPushButton(title)
        button.setObjectName(style_name)
        button.clicked.connect(lambda: self.action(command))
        self.action_buttons[command] = button
        if command in self.unsupported_actions:
            button.setToolTip("Requires support from the connected firmware.")
        return button

    def set_action_supported(self, command, supported):
        button = self.action_buttons[command]
        if supported:
            self.unsupported_actions.discard(command)
        else:
            self.unsupported_actions.add(command)
        button.setToolTip("" if supported else "Requires support from the connected firmware.")
        button.setEnabled(supported and self.ready and not self.capture_active and not self.control_pending)

    def set_ready(self, ready):
        self.ready = ready
        if not ready:
            self.temperature_notice("Not read")
            self.set_gsk_supported(False)
            self.gsk_input.clear()
            self.gsk_notice("")
            self.control_pending = False
            for key in RUNTIME_GROUPS:
                self.schema.pop(key, None)
        self.set_capture_active(self.capture_active if ready else False)

    def set_control_pending(self, pending):
        self.control_pending = pending
        self.set_capture_active(self.capture_active)

    def reset_capture_status(self):
        self.progress.setValue(0)
        self.capture_status.setText(
            "Ready. RAW files are saved on PC.\nUse Open Last Result Folder after receiving a file."
        )

    def set_capture_active(self, active):
        self.capture_active = active
        blocked = active or self.control_pending
        for control in (self.snapshot, self.start, self.snapshot_stage, self.record_stage, self.record_count):
            control.setEnabled(self.ready and not blocked)
        self.stop.setEnabled(self.ready and active)
        for control in (self.group, self.key, self.value, self.choice, self.read, self.refresh):
            control.setEnabled(self.ready and not blocked and bool(self.schema))
        self._update_apply_enabled()
        for command, button in self.action_buttons.items():
            if button is not self.firmware_update:
                button.setEnabled(self.ready and not blocked and command not in self.unsupported_actions)
        self._update_gsk_controls()

    def load_schema(self, descriptors):
        schema = {}
        for item in descriptors:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                raise ValueError("Invalid device settings schema")
            if item["key"] not in CFG_KEYS and item["key"] not in RUNTIME_GROUPS:
                raise ValueError("Unknown device setting")
            for field in ("value", "min", "max", "step", "group", "apply"):
                if field not in item:
                    raise ValueError("Incomplete device settings schema")
            schema[item["key"]] = item
        self._replace_schema(schema)

    def _replace_schema(self, schema):
        old_group, old_key = self.group.currentData(), self.key.currentData()
        self.schema = schema
        self.group.blockSignals(True)
        self._populate_groups()
        index = self.group.findData(old_group) if old_group is not None else -1
        if index < 0 and schema:
            index = self.group.findData(_setting_group(next(iter(schema.values()))))
        self.group.setCurrentIndex(index)
        self.group.blockSignals(False)
        self._group_changed()
        index = self.key.findData(old_key)
        if index >= 0:
            self.key.setCurrentIndex(index)
        self.set_capture_active(self.capture_active)

    def _populate_groups(self):
        groups = dict.fromkeys(_setting_group(item) for item in self.schema.values())
        self.group.clear()
        for title, names in GROUP_SECTIONS:
            available = [name for name in names if name in groups]
            if not available:
                continue
            self.group.addItem(title)
            header = self.group.model().item(self.group.count() - 1)
            header.setFlags(Qt.NoItemFlags)
            header.setForeground(QColor("#86bce2"))
            for name in available:
                self.group.addItem(name, name)
                del groups[name]
        for name in groups:
            self.group.addItem(name, name)
        self.group.setMaxVisibleItems(max(1, self.group.count()))

    def update_gamma(self, enabled):
        if isinstance(enabled, bool):
            self.update_value("gamma", "1" if enabled else "0")

    def temperature_notice(self, message, module=None):
        for name, label in (("sensor", self.sensor_temperature), ("lens", self.lens_temperature)):
            if module is None or module == name:
                label.setText(message)

    def update_temperature(self, module, value):
        temperature = value.get("value")
        valid = type(temperature) in (int, float) and math.isfinite(temperature)
        self.temperature_notice(f"{temperature:.4f}" if valid else "Read failed", module)

    def set_gsk_supported(self, supported):
        self.gsk_supported = supported
        for widget in self._gsk_row:
            self.sensors_section.set_body_widget_visible(widget, supported)
        self.sensors_section.set_body_widget_visible(self.gsk_status, supported and bool(self.gsk_status.text()))
        self._update_gsk_controls()

    def gsk_notice(self, text, *, error=True):
        self.gsk_status.setStyleSheet("color: #f0b5b5;" if error else "color: #c9e2f2;")
        self.gsk_status.setText(text)
        self.sensors_section.set_body_widget_visible(self.gsk_status, self.gsk_supported and bool(text))

    def update_gsk(self, value, *, notice=""):
        if not isinstance(value, str) or not re.fullmatch(r"0[xX][0-3][0-9A-Fa-f]{3}", value):
            self.gsk_notice("Invalid GSK readback.")
            return
        self.gsk_input.setText(value[2:].upper())
        self.gsk_notice(notice, error=False)

    def _gsk_value(self):
        if self.gsk_input.hasAcceptableInput():
            value = int(self.gsk_input.text(), 16)
            if value <= 0x03FF:
                return value
        return None

    def _update_gsk_controls(self):
        available = self.gsk_supported and self.ready and not self.capture_active and not self.control_pending
        self.gsk_input.setEnabled(available)
        self.gsk_read.setEnabled(available)
        self.gsk_write.setEnabled(available and self._gsk_value() is not None)

    def _gsk_input_changed(self):
        invalid = self.gsk_input.text() and self._gsk_value() is None
        self.gsk_notice("Enter a value from 0000 to 03FF." if invalid else "")
        self._update_gsk_controls()

    def _write_gsk(self):
        value = self._gsk_value()
        if value is not None:
            self.command.emit(f"{GSK_WRITE_COMMAND} 0x{value:04X}")

    def update_shutter(self, state):
        if state in ("open", "closed", "unknown"):
            self.update_value("shutter", state)

    def saved_cfg_settings(self):
        return {key: item["value"] for key, item in self.schema.items() if item["apply"] != "runtime_only"}

    def _group_changed(self):
        self.key.blockSignals(True)
        self.key.clear()
        group = self.group.currentData()
        settings = (item for item in self.schema.values() if _setting_group(item) == group)
        for item in sorted(settings, key=lambda item: not _is_switch(item)):
            key = item["key"]
            label = key.removeprefix("raw_temporal_denoise_").removeprefix("agc_histogram_p1_p99_").removeprefix("agc_weighted_").replace("_", " ").title()
            self.key.addItem(SETTING_LABELS.get(key, label), key)
        self.key.blockSignals(False)
        self._key_changed()

    def _key_changed(self):
        key = self.key.currentData()
        if key not in self.schema:
            return
        item = self.schema[key]
        self.key.setToolTip(key)
        options = None
        if _is_switch(item):
            options = [("Off", "0"), ("On", "1")]
        if key == "output_mode":
            options = [("USB UVC + Virtual COM", "0"), ("RTSP (Virtual COM unavailable)", "1")]
        elif key == "fps":
            options = [(f"{fps} FPS", str(fps)) for fps in UVC_FPS_OPTIONS
                       if item["min"] <= fps <= item["max"]]
        elif key == "pseudo_color_mode":
            options = [(name, str(n)) for n, name in enumerate(("Grayscale", "Reverse", "Rainbow", "Hot Iron"))]
        elif key == "raw_temporal_denoise_spatial_kernel_size":
            options = [(f"{n} x {n}", str(n)) for n in (3, 5, 9)]
        elif key == "shutter":
            options = [("Open", "open"), ("Closed", "closed")]
            if item["value"] == "unknown":
                options.insert(0, ("Unknown", "unknown"))
        self.settings_section.set_body_widget_visible(self.choice, options is not None)
        self.settings_section.set_body_widget_visible(self.value, options is None)
        self.settings_section.set_body_widget_visible(self.choice_label, options is not None)
        self.settings_section.set_body_widget_visible(self.value_label, options is None)
        if options is not None:
            self.choice.clear()
            for label, value in options:
                self.choice.addItem(label, value)
            if key == "shutter" and item["value"] == "unknown":
                self.choice.model().item(0).setEnabled(False)
            index = self.choice.findData(str(item["value"]))
            self.choice.setCurrentIndex(index if key == "fps" else max(0, index))
        else:
            self.value.setDecimals(1 if item["step"] < 1 else 0)
            self.value.setRange(float(item["min"]), float(item["max"]))
            self.value.setSingleStep(float(item["step"]))
            self.value.setSpecialValueText("1.0 (Off)" if key == "agc_weighted_band_weight" else "")
            self.value.setValue(float(item["value"]))
        hints = {"frame": "Saved to CFG; applied at the next frame.",
                 "immediate": "Saved to CFG; applied immediately.",
                 "runtime_only": "Applied immediately. Liveview Restart reloads Gamma from the ISP CFG.",
                 "next_start": "Saved to CFG; used on the next Liveview start.",
                 "restart": "Saved to CFG; restart Liveview to apply.",
                 "restart_disconnect": "Saved to CFG; changing output mode requires restart and may remove Virtual COM."}
        if key == "shutter":
            self.apply_hint.setText("Controls the shutter now. Read refreshes the reported GPIO state.")
        else:
            hint = hints.get(item["apply"], str(item["apply"]))
            if item["apply"] == "immediate" and key in (
                "tdc_sensor_enable", "tdc_lens_enable",
                "tdc_sensor_reference_temperature_c", "tdc_lens_reference_temperature_c",
            ):
                hint = "Saved to CFG. Applies when the background TDC update completes."
            if key == "fps" and self.choice.currentIndex() < 0:
                hint = f"The saved value is {item['value']} FPS. {hint}"
            self.apply_hint.setText(hint)
        self._update_apply_enabled()

    def _update_apply_enabled(self):
        ready = self.ready and not self.capture_active and not self.control_pending and bool(self.schema)
        key = self.key.currentData()
        position_selected = key != "shutter" or self.choice.currentData() in ("open", "closed")
        fps_selected = key != "fps" or self.choice.currentIndex() >= 0
        self.apply.setEnabled(ready and position_selected and fps_selected)

    def update_value(self, key, value):
        if key in self.schema:
            self.schema[key]["value"] = value
            if self.key.currentData() == key:
                self._key_changed()

    def _read(self):
        key = self.key.currentData()
        self.command.emit(setting_command("GET", key))

    def _apply(self):
        key = self.key.currentData()
        if key == "fps":
            value = self.choice.currentData()
            if value is None:
                return
        elif self.choice.isHidden():
            # Numeric protocol values always use a dot, independent of the Windows locale.
            value = f"{self.value.value():.{self.value.decimals()}f}"
        else:
            value = self.choice.currentData()
        if key == "gamma":
            self.command.emit(setting_command("SET", key, value))
            return
        if key == "shutter":
            if value in ("open", "closed"):
                self.command.emit(setting_command("SET", key, "OPEN" if value == "open" else "CLOSE"))
            return
        if key == "output_mode" and value == "1":
            if QMessageBox.question(self, "Switch to RTSP", "After restarting, Virtual COM will be unavailable. Use UART to switch back to UVC. Save this setting?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        self.command.emit(setting_command("SET", key, value))

    def _capture(self, command):
        self.capture_status.setText("Waiting for the device…")
        self.command.emit(command)

    def action(self, command):
        if command == "NUC":
            self.nuc_calibration_requested.emit()
            return
        elif command == "TDC":
            self.tdc_calibration_requested.emit()
            return
        elif command == "BPR":
            self.bpr_calibration_requested.emit()
            return
        elif command == "FIRMWARE":
            self.firmware_update_requested.emit()
            return
        if command == "EXEC ffc SHADING":
            if QMessageBox.question(self, "FFC Shading", "Aim at a uniform blackbody covering the full image. This captures blackbody and shutter frames and replaces the shading correction. Continue?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        elif command == "EXEC liveview RESTART":
            if QMessageBox.question(self, "Restart Liveview", "The USB device will disconnect. Reconnect the COM port after it reappears. Restart now?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
        self.command.emit(command)
