"""Controls populated from the connected device's settings schema."""
import math
import re
from PyQt5.QtCore import QRegularExpression, pyqtSignal
from PyQt5.QtGui import QRegularExpressionValidator
from PyQt5.QtWidgets import QMessageBox, QProgressBar
from thermal_toolkit.core.constants import UVC_FPS_OPTIONS
from thermal_toolkit.core.qt import (
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget, Qt,
)
from thermal_toolkit.ui.widgets.groups import CollapsibleGroupBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox, FocusWheelDoubleSpinBox, FocusWheelSpinBox
from .commands import (
    CFG_KEYS, GROUP_LABELS, SENSOR_REGISTERS, RAW_STAGE_LABELS,
    LENS_TEMPERATURE_COMMAND, SENSOR_TEMPERATURE_COMMAND, TEMPERATURE_COMMANDS, VTEMP_COMMAND, setting_command,
)


FFC_RAW_COMMAND = "EXEC ffc RUN RAW"


SETTING_LABELS = {
    "agc_weighted_enable": "Enable",
    "agc_histogram_p1_p99_enable": "Enable",
    "agc_weighted_gain_limit": "Gain Limit High",
    "agc_weighted_gain_limit_low": "Gain Limit Low",
    "agc_weighted_gain_limit_high_span_dn": "Gain Limit High Span (DN)",
    "agc_weighted_hot_memory_enable": "Hot Memory",
    "agc_weighted_adaptive_gain_enable": "Adaptive Gain",
    "agc_weighted_adaptive_gain_min": "Adaptive Gain Min (Gray/DN)",
    "agc_weighted_adaptive_gain_max": "Adaptive Gain Max (Gray/DN)",
    "agc_weighted_adaptive_gain_target_span": "Adaptive Gain Target Span (Gray)",
    "bpr_correction": "Static BPR",
    "runtime_bpr_enable": "Runtime BPR",
    "temporal_nr_strength": "Strength",
    "fps": "FPS",
    "output_route": "Video Output",
    "gamma": "Gamma",
    "shutter": "Position",
    "shutter_interval_sec": "Periodic FFC Interval (s)",
    "tdc_sensor_enable": "Sensor TDC",
    "tdc_lens_enable": "Lens TDC",
    "tdc_sensor_reference_temperature_c": "Sensor Reference Temperature (°C)",
    "tdc_lens_reference_temperature_c": "Lens Reference Temperature (°C)",
}

RUNTIME_GROUPS = {"gamma": "Gamma", "shutter": "Shutter"}
OUTPUT_ROUTES = ("UVC Only", "MIPI DSI Only", "UVC + MIPI DSI")
NR_LEVELS = ("Off", "Low", "Medium", "High")
GROUP_SECTIONS = (
    ("Liveview & Display", ("Liveview", "Display", "Gamma")),
    ("Contrast (AGC)", ("Weighted Mapping", "Percentile Linear")),
    ("Noise", ("Temporal NR",)),
    ("Correction & Shutter", ("BPR", "TDC", "NUC", "FFC", "Shutter")),
)


def _setting_group(item):
    key = item["key"]
    if key == "temporal_nr_strength":
        # NT533 v4.4.16 reports Display. Keep the wire schema unchanged.
        return "Temporal NR"
    if key in RUNTIME_GROUPS:
        return RUNTIME_GROUPS[key]
    return GROUP_LABELS.get(CFG_KEYS[key][0], item["group"])


def _is_switch(item):
    return (item["min"], item["max"], item["step"]) == (0, 1, 1)


class SensorRegisterRow:
    def __init__(self, name, section, grid, row, send):
        self.name = name
        self.section = section
        self.send = send
        self.supported = False
        self.minimum, self.maximum = SENSOR_REGISTERS[name]
        self.input = QLineEdit()
        self.input.setAccessibleName(f"{name.upper()} hexadecimal value")
        self.input.setPlaceholderText("----")
        self.input.setFixedWidth(88)
        self.input.setValidator(QRegularExpressionValidator(
            QRegularExpression("[0-9A-Fa-f]{1,4}"), self.input
        ))
        prefix = QLabel("0x", self.input)
        prefix.setAttribute(Qt.WA_TransparentForMouseEvents)
        prefix.setStyleSheet("color: #929aa3; background: transparent;")
        prefix_layout = QHBoxLayout(self.input)
        prefix_layout.setContentsMargins(8, 0, 0, 0)
        prefix_layout.addWidget(prefix)
        prefix_layout.addStretch()
        self.input.setTextMargins(20, 0, 0, 0)

        self.label = QLabel(name.upper())
        self.label.setBuddy(self.input)
        self.read = QPushButton("Read")
        self.write = QPushButton("Write")
        self.write.setObjectName("primaryButton")
        self.write.setToolTip(f"Apply {name.upper()} now and save it to CFG on supported firmware.")
        self.status = QLabel()
        self.status.setWordWrap(True)
        grid.addWidget(self.label, row, 0)
        grid.addWidget(self.input, row, 1, Qt.AlignLeft)
        grid.addWidget(self.read, row, 2)
        grid.addWidget(self.write, row, 3)
        grid.addWidget(self.status, row + 1, 1, 1, 3)
        self.read.clicked.connect(lambda: self.send(f"GET sensor {self.name}"))
        self.write.clicked.connect(self._write)
        self.input.textChanged.connect(self._input_changed)

    def configure(self, commands):
        prefix = f"SET sensor {self.name} "
        limits = next((item[len(prefix):] for item in commands
                       if isinstance(item, str) and item.startswith(prefix)), "")
        self.supported = bool(limits) and f"GET sensor {self.name}" in commands
        self.minimum, self.maximum = SENSOR_REGISTERS[self.name]
        match = re.fullmatch(r"<0x([0-9A-Fa-f]{1,4})-0x([0-9A-Fa-f]{1,4})>", limits)
        if match:
            self.minimum = max(self.minimum, int(match[1], 16))
            self.maximum = min(self.maximum, int(match[2], 16))
        hint = f"Enter a hexadecimal value from {self.minimum:04X} to {self.maximum:04X}."
        if self.name == "cint":
            hint += " Codes 0 to 5 select 1 to 6 pF."
        elif self.name == "tint":
            hint += " PSYNC clocks. Values above 0273 can reduce the frame rate."
        self.input.setToolTip(hint)
        self.label.setToolTip(hint)
        for widget in (self.label, self.input, self.read, self.write):
            self.section.set_body_widget_visible(widget, self.supported)
        if not self.supported:
            self.input.clear()
        self._input_changed()

    def notice(self, text, *, error=True):
        self.status.setStyleSheet("color: #f0b5b5;" if error else "color: #c9e2f2;")
        self.status.setText(text)
        self.section.set_body_widget_visible(self.status, self.supported and bool(text))

    def update_value(self, value, *, notice=""):
        if not isinstance(value, str) or not re.fullmatch(r"0[xX][0-9A-Fa-f]{4}", value):
            self.notice(f"Invalid {self.name.upper()} readback.")
            return
        # A hardware read can report a code outside the allowed write range.
        self.input.setText(value[2:].upper())
        if self._value() is None:
            self._input_changed()
        else:
            self.notice(notice, error=False)

    def _value(self):
        if self.input.hasAcceptableInput():
            value = int(self.input.text(), 16)
            if self.minimum <= value <= self.maximum:
                return value
        return None

    def set_available(self, available):
        enabled = self.supported and available
        self.input.setEnabled(enabled)
        self.read.setEnabled(enabled)
        self.write.setEnabled(enabled and self._value() is not None)

    def _input_changed(self):
        value = self._value()
        if self.name == "cint":
            self.label.setText("CINT" if value is None else f"CINT ({value + 1} pF)")
        invalid = self.input.text() and value is None
        self.notice(f"Enter a value from {self.minimum:04X} to {self.maximum:04X}." if invalid else "")
        self.write.setEnabled(self.supported and self.input.isEnabled() and value is not None)

    def _write(self):
        value = self._value()
        if value is not None:
            self.send(f"SET sensor {self.name} 0x{value:04X}")


class DevicePanel(QWidget):
    command = pyqtSignal(str)
    nuc_calibration_requested = pyqtSignal(bool)
    tdc_calibration_requested = pyqtSignal()
    bpr_calibration_requested = pyqtSignal()
    firmware_update_requested = pyqtSignal()

    def __init__(self, connection, file_transfer, parent=None):
        super().__init__(parent)
        self.setObjectName("virtualComControls")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.schema = {}
        self._output_status = ""
        self.ready = False
        self.capture_active = False
        self.control_pending = False
        self.unsupported_actions = {"NUC", "NUC_BPR", "BPR", "TDC", "FIRMWARE", FFC_RAW_COMMAND, *TEMPERATURE_COMMANDS}
        self.action_buttons = {}
        self.read_status = self._action_button("Read Status", "GET system status")

        self.settings_section = CollapsibleGroupBox("Device Settings")
        form = QFormLayout(self.settings_section)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setVerticalSpacing(6)
        self.group = FocusWheelComboBox()
        self.group.setObjectName("deviceSettingsGroup")
        self.key = FocusWheelComboBox()
        self.key.setMinimumContentsLength(12)
        self.key.setSizeAdjustPolicy(self.key.AdjustToMinimumContentsLengthWithIcon)
        self.value = FocusWheelDoubleSpinBox()
        self.value.setKeyboardTracking(False)
        self.choice = FocusWheelComboBox()
        form.addRow("Group", self.group)
        form.addRow("Setting", self.key)
        form.addRow("Value", self.value)
        self._last_temporal_nr = "3"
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
        for stage, label in RAW_STAGE_LABELS.items():
            self.snapshot_stage.addItem(label, stage)
            self.record_stage.addItem(label, stage)
        self.record_stage.setCurrentIndex(self.record_stage.findData("corrected"))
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
        layout.addWidget(self._action_button("Calibrate NUC + BPR", "NUC_BPR", "nucBprCalibrationButton"), 3, 0, 1, 2)
        layout.addWidget(self._action_button("Run FFC", "EXEC ffc RUN", "snapshotButton"), 4, 0)
        layout.addWidget(self._action_button("FFC Shading", "EXEC ffc SHADING", "snapshotButton"), 4, 1)
        layout.addWidget(self._action_button("Run FFC + Save RAW", FFC_RAW_COMMAND, "snapshotButton"), 5, 0, 1, 2)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

        self.sensors_section = CollapsibleGroupBox("Sensor && Lens")
        grid = QGridLayout(self.sensors_section)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        self.sensor_temperature = QLabel("Not read")
        self.lens_temperature = QLabel("Not read")
        self.vtemp_temperature = QLabel("Not read")
        self.temperature_rows = {
            SENSOR_TEMPERATURE_COMMAND: ("Sensor ADC (°C)", self.sensor_temperature),
            VTEMP_COMMAND: ("VTEMP_D (°C)", self.vtemp_temperature),
            LENS_TEMPERATURE_COMMAND: ("Lens Temp (°C)", self.lens_temperature),
        }
        for row, (command, (title, label)) in enumerate(self.temperature_rows.items()):
            grid.addWidget(QLabel(title), row, 0)
            grid.addWidget(label, row, 1)
            grid.addWidget(self._action_button("Read", command), row, 2)

        self.sensor_divider = QFrame()
        self.sensor_divider.setFixedHeight(1)
        self.sensor_divider.setStyleSheet("background-color: #424850;")
        divider_row = len(self.temperature_rows)
        grid.addWidget(self.sensor_divider, divider_row, 0, 1, 4)
        self.sensor_rows = {
            name: SensorRegisterRow(name, self.sensors_section, grid, divider_row + 1 + 2 * i, self.command.emit)
            for i, name in enumerate(SENSOR_REGISTERS)
        }

        sections = QVBoxLayout(self)
        sections.setContentsMargins(0, 0, 4, 0)
        sections.setSpacing(10)
        for section in (connection, self.settings_section, self.sensors_section, capture, calibration, maintenance, file_transfer):
            sections.addWidget(section)
        sections.addStretch()

        self.group.currentIndexChanged.connect(self._group_changed)
        self.key.currentIndexChanged.connect(lambda: self._key_changed(keep_nr=True))
        self.choice.currentIndexChanged.connect(self._choice_changed)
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
            self._last_temporal_nr = "3"
            self._output_status = ""
            self.temperature_notice("Not read")
            self.set_sensor_commands([])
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
        self._update_sensor_controls()

    def load_schema(self, descriptors):
        schema = {}
        for item in descriptors:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                raise ValueError("Invalid device settings schema")
            key = item["key"]
            if key in (
                "output_mode",
                "runtime_skip_frames",
                "bpr_threshold",
                "agc_weighted_band_weight",
                "agc_weighted_band_low_percentile",
                "agc_weighted_band_high_percentile",
                "agc_weighted_lut_update_interval_frames",
                "agc_histogram_p1_p99_lut_update_interval_frames",
                "agc_weighted_lut_apply_mode",
                "agc_histogram_p1_p99_lut_apply_mode",
                "agc_weighted_histogram_power",
                "agc_weighted_linear_blend_percent",
                "agc_weighted_cdf_mode",
                "agc_weighted_lut_redistribution_enable",
            ):  # Older firmware can still list retired settings.
                continue
            if key not in CFG_KEYS and key not in RUNTIME_GROUPS:
                raise ValueError("Unknown device setting")
            for field in ("value", "min", "max", "step", "group", "apply"):
                if field not in item:
                    raise ValueError("Incomplete device settings schema")
            schema[key] = item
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
            for name in available:
                self.group.addItem(name, name)
                del groups[name]
        for name in groups:
            self.group.addItem(name, name)
        self.group.setMaxVisibleItems(max(1, self.group.count()))

    def update_gamma(self, enabled):
        if isinstance(enabled, bool):
            self.update_value("gamma", "1" if enabled else "0")

    def temperature_notice(self, message, command=None):
        for key, (_, label) in self.temperature_rows.items():
            if command is None or command == key:
                label.setText(message)
                label.setToolTip("")

    def update_temperature(self, command, value):
        temperature = value.get("value")
        valid = type(temperature) in (int, float) and math.isfinite(temperature)
        if command == VTEMP_COMMAND:
            age, frames = value.get("age_ms"), value.get("frames")
            valid = (valid and value.get("module") == "sensor" and value.get("parameter") == "vtemp"
                     and value.get("unit") == "C" and type(age) is int and 0 <= age < 1000
                     and type(frames) is int and 4 <= frames <= 30)
        self.temperature_notice(f"{temperature:.4f}" if valid else "Read failed", command)
        if command == VTEMP_COMMAND and valid:
            self.vtemp_temperature.setToolTip(
                f"Average of {frames} frames. Newest sample was {age} ms old when read."
            )

    def set_sensor_commands(self, commands):
        for row in self.sensor_rows.values():
            row.configure(commands if isinstance(commands, list) else [])
        supported = any(row.supported for row in self.sensor_rows.values())
        self.sensors_section.set_body_widget_visible(self.sensor_divider, supported)
        self._update_sensor_controls()

    def _update_sensor_controls(self):
        for row in self.sensor_rows.values():
            row.set_available(self.ready and not self.capture_active and not self.control_pending)

    def update_shutter(self, state):
        if state in ("open", "closed", "unknown"):
            self.update_value("shutter", state)

    def saved_cfg_settings(self):
        return {key: item["value"] for key, item in self.schema.items() if item["apply"] != "runtime_only"}

    def _independent_bpr(self):
        # Earlier devices used the same two keys with a master repair switch.
        return self.schema.get("bpr_correction", {}).get("scope") == "static"

    def _group_changed(self):
        self.key.blockSignals(True)
        self.key.clear()
        group = self.group.currentData()
        settings = (item for item in self.schema.values() if _setting_group(item) == group)
        for item in sorted(settings, key=lambda item: not _is_switch(item)):
            key = item["key"]
            if key == "temporal_nr_strength":
                # Two views of one CFG value. Enable is local to this dropdown.
                self.key.addItem("Enable", "temporal_nr_enable")
            label = key.removeprefix("agc_histogram_p1_p99_").removeprefix("agc_weighted_").replace("_", " ").title()
            label = SETTING_LABELS.get(key, label)
            if key == "bpr_correction" and not self._independent_bpr():
                label = "BPR Correction"
            self.key.addItem(label, key)
        self.key.blockSignals(False)
        self._key_changed()

    def _device_key(self):
        key = self.key.currentData()
        return "temporal_nr_strength" if key == "temporal_nr_enable" else key

    def _choice_changed(self):
        if self._device_key() == "temporal_nr_strength":
            level = self.choice.currentData()
            if level in ("1", "2", "3"):
                self._last_temporal_nr = level
        self._update_apply_enabled()

    def _key_changed(self, *, keep_nr=False):
        key = self._device_key()
        is_nr = key == "temporal_nr_strength"
        if key not in self.schema:
            return
        item = self.schema[key]
        self.key.setToolTip(key)
        selected = str(item["value"])
        options = None
        if _is_switch(item):
            options = [("Off", "0"), ("On", "1")]
        if key == "fps":
            options = [(f"{fps} FPS", str(fps)) for fps in UVC_FPS_OPTIONS
                       if item["min"] <= fps <= item["max"]]
        elif is_nr:
            # Keep uncommitted edits when switching between Enable and Strength.
            # A fresh Group, Read or Read All starts from the device value.
            if keep_nr and self.choice.currentData() is not None:
                selected = self.choice.currentData()
            if self.key.currentData() == "temporal_nr_enable":
                on_level = selected if selected in ("1", "2", "3") else self._last_temporal_nr
                options = [("Off", "0"), ("On", on_level)]
            else:
                options = [(name, str(n)) for n, name in enumerate(NR_LEVELS)]
        elif key == "output_route":
            options = [(label, str(n)) for n, label in enumerate(OUTPUT_ROUTES)
                       if item["min"] <= n <= item["max"]]
        elif key == "pseudo_color_mode":
            options = [(name, str(n)) for n, name in enumerate(("Grayscale", "Reverse", "Rainbow", "Hot Iron"))]
        elif key == "shutter":
            options = [("Open", "open"), ("Closed", "closed")]
            if item["value"] == "unknown":
                options.insert(0, ("Unknown", "unknown"))
        self.settings_section.set_body_widget_visible(self.choice, options is not None)
        self.settings_section.set_body_widget_visible(self.value, options is None)
        self.settings_section.set_body_widget_visible(self.choice_label, options is not None)
        self.settings_section.set_body_widget_visible(self.value_label, options is None)
        if options is not None:
            self.choice.blockSignals(True)
            self.choice.clear()
            for label, value in options:
                self.choice.addItem(label, value)
            if key == "shutter" and item["value"] == "unknown":
                self.choice.model().item(0).setEnabled(False)
            index = self.choice.findData(selected)
            self.choice.setCurrentIndex(index if key in ("fps", "output_route") or is_nr else max(0, index))
            self.choice.blockSignals(False)
            self._choice_changed()
        else:
            self.value.setDecimals(1 if item["step"] < 1 else 0)
            self.value.setRange(float(item["min"]), float(item["max"]))
            self.value.setSingleStep(float(item["step"]))
            self.value.setValue(float(item["value"]))
        hints = {"frame": "Saved to CFG; applied at the next frame.",
                 "immediate": "Saved to CFG; applied immediately.",
                 "runtime_only": "Applied immediately. Liveview Restart reloads Gamma from the ISP CFG.",
                 "next_start": "Saved to CFG; used on the next Liveview start.",
                 "restart": "Saved to CFG; restart Liveview to apply."}
        if key == "shutter":
            self.apply_hint.setText("Controls the shutter now. Read refreshes the reported GPIO state.")
        else:
            hint = hints.get(item["apply"], str(item["apply"]))
            if item["apply"] == "immediate" and key in (
                "tdc_sensor_enable", "tdc_lens_enable",
                "tdc_sensor_reference_temperature_c", "tdc_lens_reference_temperature_c",
            ):
                hint = "Saved to CFG. Applies when the background TDC update completes."
            if self.key.currentData() == "temporal_nr_enable":
                level = NR_LEVELS[int(self._last_temporal_nr)]
                hint = (f"On uses {level}. Select Strength to change it. "
                        "Write saves the selection for the next frame.")
            elif is_nr:
                hint = ("Low follows motion faster. High smooths steady scenes. "
                        "Off disables Temporal NR. Write applies on the next frame.")
            if key == "output_route":
                hint = self._output_hint()
            if key == "runtime_bpr_enable":
                if self._independent_bpr():
                    hint = ("Saved to CFG. On repairs dynamic points after the next successful FFC, "
                            "even with Static BPR off. Off clears the dynamic table.")
                else:
                    hint = ("Saved to CFG. On detects points at the next FFC. "
                            "Enable BPR Correction to repair them. Off clears dynamic points.")
            if key == "bpr_correction":
                hint += (" Repairs points from dpc_table.bin. Runtime BPR works independently."
                         if self._independent_bpr() else " Controls all repairs.")
            if key == "fps" and self.choice.currentIndex() < 0:
                hint = f"The saved value is {item['value']} FPS. {hint}"
            if key == "agc_weighted_adaptive_gain_target_span":
                hint += " Adaptive Gain uses Target / (P99 - P1), bounded by Min and Max with noise protection."
            self.apply_hint.setText(hint)
        self._update_apply_enabled()

    def _output_hint(self):
        return (self._output_status +
                "Write saves and switches the output. MIPI DSI Only pauses UVC video. "
                "Virtual COM stays connected. Read checks the active output.")

    def update_output_status(self, status):
        # The saved preference can differ from the output in use after a panel failure.
        route = status.get("output_route_active")
        if type(route) is not int or not 0 <= route < len(OUTPUT_ROUTES):
            return
        name = OUTPUT_ROUTES[route] if status.get("liveview", True) else "Stopped"
        self._output_status = f"Active output: {name}. "
        if route and "dsi_submitted" in status and "dsi_dropped" in status:
            self._output_status += f"DSI submitted {status['dsi_submitted']}, dropped {status['dsi_dropped']}. "
        if status.get("dsi_error"):
            self._output_status += f"DSI error {status['dsi_error']}. Check the panel and retry. "
        if self._device_key() == "output_route":
            self.apply_hint.setText(self._output_hint())

    def _update_apply_enabled(self):
        ready = self.ready and not self.capture_active and not self.control_pending and bool(self.schema)
        key = self._device_key()
        position_selected = key != "shutter" or self.choice.currentData() in ("open", "closed")
        valid_choice = key not in ("fps", "temporal_nr_strength", "output_route") or self.choice.currentIndex() >= 0
        self.apply.setEnabled(ready and position_selected and valid_choice)

    def update_value(self, key, value):
        if key in self.schema:
            self.schema[key]["value"] = value
            if self._device_key() == key:
                self._key_changed()

    def _read(self):
        self.command.emit(setting_command("GET", self._device_key()))

    def _apply(self):
        key = self._device_key()
        if key in ("fps", "temporal_nr_strength", "output_route"):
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
        self.command.emit(setting_command("SET", key, value))

    def _capture(self, command):
        self.capture_status.setText("Waiting for the device…")
        self.command.emit(command)

    def action(self, command):
        if command in ("NUC", "NUC_BPR"):
            self.nuc_calibration_requested.emit(command == "NUC_BPR")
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
