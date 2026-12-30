"""Controls populated from the connected device's settings schema."""
import math
import re
from PyQt5.QtCore import QRegularExpression, QSize, pyqtSignal
from PyQt5.QtGui import QColor, QRegularExpressionValidator
from PyQt5.QtWidgets import QMessageBox, QProgressBar, QStyledItemDelegate
from thermal_toolkit.core.constants import UVC_FPS_OPTIONS
from thermal_toolkit.core.qt import (
    QFormLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget, Qt,
)
from thermal_toolkit.ui.widgets.groups import CollapsibleGroupBox, section_divider
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox, FocusWheelDoubleSpinBox, FocusWheelSpinBox
from .gamma_editor import GammaEditor, validate_curve
from .raw_points import RawPointsPanel
from .commands import (
    CFG_KEYS, CORRECTION_SETTINGS, GROUP_LABELS, LEGACY_SPATIAL_NR_KEY, SENSOR_REGISTERS, RAW_STAGE_LABELS, OUTPUT_SETTINGS,
    LENS_TEMPERATURE_COMMAND, SENSOR_TEMPERATURE_COMMAND, TEMPERATURE_COMMANDS, TEST_PATTERN_OPERATION,
    CPLD_MODES, VTEMP_COMMAND, setting_command,
)


FFC_RAW_COMMAND = "EXEC ffc RUN RAW"
SENSOR_INPUT_WIDTH = 88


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
    "spatial_nr_strength": "Strength",
    "fps": "FPS",
    "output_route": "Video Output",
    "mipi_source": "Image Source",
    "test_pattern": "Image Source",
    "gamma": "Gamma",
    "shutter": "Position",
    "cpld_reset": "CPLD Reset",
    "shutter_interval_sec": "Periodic FFC Interval (s)",
    "tdc_sensor_enable": "Sensor TDC",
    "tdc_lens_enable": "Lens TDC",
    "tdc_sensor_reference_temperature_c": "Sensor Reference Temperature (°C)",
    "tdc_lens_reference_temperature_c": "Lens Reference Temperature (°C)",
}

RUNTIME_GROUPS = {"gamma": "Gamma", "shutter": "Shutter", "test_pattern": "Liveview", "cpld_reset": "Liveview"}
OUTPUT_ROUTES = ("UVC Only", "MIPI DSI Only", "UVC + MIPI DSI")
MIPI_SOURCES = ("Normal Video", "Sensor RAW", "TDC RAW", "NUC RAW", "FFC RAW", "BPR RAW")
TEST_PATTERNS = ("Normal Video", *(f"Test Pattern {number}" for number in range(1, 11)))
SOURCE_KEYS = {"mipi_source", "test_pattern"}
OUTPUT_CONTROLS = OUTPUT_SETTINGS | SOURCE_KEYS
LIVEVIEW_ORDER = ("fps", "output_route", "mipi_source", "test_pattern", "cpld_reset")
NR_LEVELS = {"1": "Low", "2": "Medium", "3": "High"}
NR_GROUPS = {"temporal_nr_strength": "Temporal_NR", "spatial_nr_strength": "Spatial NR"}
NR_DEFAULTS = {"temporal_nr_strength": "3", "spatial_nr_strength": "1"}
# Enable is a second view of the same device setting, never a separate CFG key.
NR_ENABLE_KEYS = {key.removesuffix("_strength") + "_enable": key for key in NR_GROUPS}
CHOICE_KEYS = {"fps", "cpld_reset", *OUTPUT_CONTROLS, *NR_GROUPS}
GROUP_SECTIONS = (
    ("Liveview & Display", ("Liveview", "Display", "Gamma")),
    ("Contrast (AGC)", ("Weighted Mapping", "Percentile Linear")),
    ("Noise", tuple(NR_GROUPS.values())),
    ("Correction & Shutter", ("BPR", "TDC", "NUC", "FFC", "Shutter")),
)


class _ChoiceSeparator(QStyledItemDelegate):
    """Draw native combo separators with enough contrast on the dark popup."""

    def sizeHint(self, option, index):
        return QSize(1, 9)

    def paint(self, painter, option, index):
        rect = option.rect
        painter.fillRect(rect.left() + 5, rect.center().y(), rect.width() - 10, 1, QColor("#748496"))


def _setting_group(item):
    key = item["key"]
    if key in NR_GROUPS:
        return NR_GROUPS[key]
    if key in RUNTIME_GROUPS:
        return RUNTIME_GROUPS[key]
    return GROUP_LABELS.get(CFG_KEYS[key][0], item["group"])


def _is_switch(item):
    return (item["min"], item["max"], item["step"]) == (0, 1, 1)


def _valid_cpld(mode, level, pending, delay):
    return (mode in CPLD_MODES and level in ("LOW", "HIGH", "UNKNOWN")
            and type(pending) is bool and type(delay) is int and delay > 0
            and (not pending or (mode == "AUTO" and level == "LOW"))
            and (mode == "AUTO" or mode == level))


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
        self.input.setFixedWidth(SENSOR_INPUT_WIDTH)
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
    gamma_read_requested = pyqtSignal()
    nuc_calibration_requested = pyqtSignal(bool)
    tdc_calibration_requested = pyqtSignal()
    bpr_calibration_requested = pyqtSignal()
    firmware_update_requested = pyqtSignal()
    uvc_pause_changed = pyqtSignal(object)  # reason, empty for UVC, None on disconnect

    def __init__(self, connection, file_transfer, parent=None):
        super().__init__(parent)
        self.setObjectName("virtualComControls")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.schema = {}
        self._output_status = {}
        self._output_notice = ""
        self._correction_notices = {}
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
        self._choice_separator = _ChoiceSeparator(self.choice)
        form.addRow("Group", self.group)
        form.addRow("Setting", self.key)
        self.key_label = form.labelForField(self.key)
        form.addRow("Value", self.value)
        self._last_nr = NR_DEFAULTS.copy()
        self._nr_value = "0"  # Pending wire value for the selected filter.
        form.addRow("Choice", self.choice)
        self.gamma = GammaEditor()
        form.addRow(self.gamma)
        self.gamma.hide()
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

        self.sensor_divider = section_divider()
        divider_row = len(self.temperature_rows)
        grid.addWidget(self.sensor_divider, divider_row, 0, 1, 3)
        # Register inputs have four columns and must not squeeze temperature labels.
        registers = QGridLayout()
        registers.setHorizontalSpacing(5)
        registers.setVerticalSpacing(grid.verticalSpacing())
        registers.setColumnStretch(1, 1)
        grid.addLayout(registers, divider_row + 1, 0, 1, 3)
        self.sensor_rows = {
            name: SensorRegisterRow(name, self.sensors_section, registers, 2 * i, self.command.emit)
            for i, name in enumerate(SENSOR_REGISTERS)
        }
        self.raw_points = RawPointsPanel(self.sensors_section, registers)
        self.raw_points.rate.setFixedWidth(SENSOR_INPUT_WIDTH)
        grid.addWidget(self.raw_points, divider_row + 2, 0, 1, 3)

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
            self._last_nr = NR_DEFAULTS.copy()
            self._nr_value = "0"
            self._output_status = {}
            self._output_notice = ""
            self._correction_notices.clear()
            self.uvc_pause_changed.emit(None)
            self.gamma.timer.stop()
            self.settings_section.set_body_widget_visible(self.gamma, False)
            for widget in (self.key, self.key_label):
                self.settings_section.set_body_widget_visible(widget, True)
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
        if blocked or not self.ready:
            self.gamma.timer.stop()
        self.gamma.setEnabled(self.ready and not blocked and not self.gamma.restart_required)
        for control in (self.snapshot, self.start, self.snapshot_stage, self.record_stage, self.record_count):
            control.setEnabled(self.ready and not blocked)
        self.stop.setEnabled(self.ready and active)
        for control in (self.group, self.key, self.value, self.read, self.refresh):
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
            if key == LEGACY_SPATIAL_NR_KEY:
                key = "spatial_nr_strength"
                if key in schema:
                    continue
                item = dict(item, key=key, parameter=LEGACY_SPATIAL_NR_KEY)
            if key in (
                "output_mode",
                "mipi_raw_fps",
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
            if key == "gamma" and "curve" in item:
                validate_curve(item["curve"])
            if key == "cpld_reset" and (item["apply"] != "runtime_only" or item.get("persistent") is not False
                    or not _valid_cpld(item["value"], item.get("level"), item.get("pending"), item.get("delay_ms"))):
                raise ValueError("Invalid CPLD Reset setting")
            schema[key] = item
        if "test_pattern" in self.schema:
            schema["test_pattern"] = self.schema["test_pattern"]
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
        if old_key in SOURCE_KEYS:
            old_key = "mipi_source" if "mipi_source" in schema else "test_pattern"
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

    def update_gamma(self, enabled, *, explicit=False):
        if not isinstance(enabled, bool):
            return
        item = self.schema.get("gamma", {})
        if "curve" not in item:
            self.update_value("gamma", "1" if enabled else "0")
            return
        # Background status replies must not reset an in-progress slider drag.
        item["value"] = "1" if enabled else "0"
        item["curve"]["enabled"] = int(enabled)
        if self._device_key() == "gamma" and explicit:
            self.gamma.display(item["curve"])

    def gamma_reply(self, curve, *, sync_controls):
        validate_curve(curve)
        item = self.schema.get("gamma")
        if not item:
            return
        item["curve"] = curve
        item["value"] = str(int(curve["enabled"]))
        if self._device_key() == "gamma":
            self.gamma.display(curve, sync_controls=sync_controls)
            self._update_apply_enabled()

    def gamma_error(self, error):
        if self._device_key() != "gamma" or "curve" not in self.schema.get("gamma", {}):
            return
        if error in ("GAMMA_RESTART_REQUIRED", "GAMMA_RESTORE_FAILED"):
            self.gamma.restart_required = True
            self.schema["gamma"]["curve"]["restart_required"] = True
            self.gamma.setEnabled(False)
            self._update_apply_enabled()
            self.gamma.notice(f"{error}. Restart Liveview to reload the ISP CFG.")
        else:
            self.gamma.notice(f"{error}. Use Read to restore the saved settings.")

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

    def cpld_reply(self, reply, *, background=False):
        item = self.schema.get("cpld_reset")
        if item is None:
            return
        mode, level = reply.get("mode"), reply.get("level")
        pending, delay = reply.get("pending"), reply.get("delay_ms", item["delay_ms"])
        editing = self.choice.currentData() != item["value"]
        if _valid_cpld(mode, level, pending, delay) and not reply.get("error"):
            item.update(value=mode, mode=mode, level=level, pending=pending, delay_ms=delay)
            if not background:
                item.pop("notice", None)
        elif not background:
            error = reply.get("error", "Invalid CPLD reply")
            item["notice"] = f"{error}. Use Read to check the device."
        if self._device_key() == "cpld_reset":
            if background and editing:
                self._cpld_hint(item)
            else:
                self._key_changed()

    def _cpld_hint(self, item):
        state = f"Last report  {item['value']} · L_GPIO(3) {item['level']}."
        if item["pending"]:
            state += " Release pending. Use Read to refresh."
        elif item["level"] == "UNKNOWN":
            state += " Check GPIO access on the device."
        text = (f"Auto releases reset {item['delay_ms']} ms after the first DSI frame. "
                "Force LOW or HIGH stays active across DSI stops until Auto or app restart.")
        self.apply_hint.setText(f"{state}\n{item.get('notice', text)}")

    def _independent_bpr(self):
        # Earlier devices used the same two keys with a master repair switch.
        return self.schema.get("bpr_correction", {}).get("scope") == "static"

    def _group_changed(self):
        self.key.blockSignals(True)
        self.key.clear()
        group = self.group.currentData()
        settings = (item for item in self.schema.values() if _setting_group(item) == group)
        if group == "Liveview":
            order = {key: i for i, key in enumerate(LIVEVIEW_ORDER)}
            settings = sorted(settings, key=lambda item: order.get(item["key"], len(order)))
        else:
            settings = sorted(settings, key=lambda item: not _is_switch(item))
        for item in settings:
            key = item["key"]
            if key == "test_pattern" and "mipi_source" in self.schema:
                continue  # One Image Source control covers both commands.
            if key in NR_GROUPS:
                self.key.addItem("Enable", key.removesuffix("_strength") + "_enable")
            label = key.removeprefix("agc_histogram_p1_p99_").removeprefix("agc_weighted_").replace("_", " ").title()
            label = SETTING_LABELS.get(key, label)
            if key == "bpr_correction" and not self._independent_bpr():
                label = "BPR Correction"
            self.key.addItem(label, key)
        self.key.blockSignals(False)
        self._key_changed()

    def _device_key(self):
        key = self.key.currentData()
        return NR_ENABLE_KEYS.get(key, key)

    def _wire_key(self):
        key = self._device_key()
        if key == "spatial_nr_strength" and self.schema[key].get("parameter") == LEGACY_SPATIAL_NR_KEY:
            return LEGACY_SPATIAL_NR_KEY
        return key

    def _strength_locked(self):
        return self.key.currentData() in NR_GROUPS and self._nr_value not in NR_LEVELS

    @property
    def _active_route(self):
        if self._output_status.get("liveview", True):
            return self._output_status.get("output_route_active")
        return None

    @property
    def _mipi_active(self):
        source = self._output_status.get("mipi_source_active")
        if self._active_route and type(source) is int and 0 <= source < len(MIPI_SOURCES):
            return source
        return None

    @property
    def _pattern_id(self):
        value = self.schema.get("test_pattern", {}).get("value", 0)
        return int(value) if str(value) in map(str, range(len(TEST_PATTERNS))) else 0

    def _image_choices(self):
        # Keep the persisted stage and the runtime pattern separate on the wire.
        # A separator has no item data and cannot be written.
        options = [(MIPI_SOURCES[0], "0")]
        stage = self.schema.get("mipi_source")
        route = self._active_route
        if route is None:
            route = self.schema.get("output_route", {}).get("value")
        selected = "0"
        if stage and str(route) != "0":
            raw = [(name, str(n)) for n, name in enumerate(MIPI_SOURCES)
                   if n and stage["min"] <= n <= stage["max"]]
            if raw:
                options.append(("", None))
                options.extend(raw)
            selected = str(stage["value"] if self._mipi_active is None else self._mipi_active)
        if "test_pattern" in self.schema:
            options.append(("", None))
            options.extend((name, f"p{n}") for n, name in enumerate(TEST_PATTERNS) if n)
            if self._pattern_id and not self._mipi_active:
                selected = f"p{self._pattern_id}"
        return options, selected

    def _choice_changed(self):
        key = self._device_key()
        if key in NR_GROUPS and not self._strength_locked():
            level = self.choice.currentData()
            if level is not None:
                self._nr_value = level
            if level in NR_LEVELS:
                self._last_nr[key] = level
        if key in SOURCE_KEYS:
            self.apply_hint.setText(self._output_hint())
        self._update_apply_enabled()

    def _key_changed(self, *, keep_nr=False):
        key = self._device_key()
        is_nr = key in NR_GROUPS
        show_gamma = key == "gamma" and "curve" in self.schema.get(key, {})
        self.gamma.timer.stop()
        self.settings_section.set_body_widget_visible(self.gamma, show_gamma)
        for widget in (self.key, self.key_label):
            self.settings_section.set_body_widget_visible(widget, not show_gamma)
        if show_gamma:
            for widget in (self.choice, self.choice_label, self.value, self.value_label):
                self.settings_section.set_body_widget_visible(widget, False)
            self.gamma.display(self.schema[key]["curve"])
            self.gamma.setEnabled(self.ready and not self.capture_active and
                                  not self.control_pending and not self.gamma.restart_required)
            self.apply_hint.setText("Drag to preview. Read restores the saved curve and Enable setting "
                                    "on the camera. Write saves to the ISP CFG.")
            self._update_apply_enabled()
            return
        if key not in self.schema:
            return
        item = self.schema[key]
        self.key.setToolTip("Camera, RAW or test pattern" if key in SOURCE_KEYS else key)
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
            if not keep_nr:
                self._nr_value = selected
                if selected in NR_LEVELS:
                    self._last_nr[key] = selected
            if self.key.currentData() in NR_ENABLE_KEYS:
                selected = self._nr_value
                options = [("Off", "0"), ("On", self._last_nr[key])]
            else:
                # Showing the remembered strength must never switch the filter on.
                selected = self._last_nr[key]
                options = [(name, value) for value, name in NR_LEVELS.items()]
        elif key in SOURCE_KEYS:
            options, selected = self._image_choices()
        elif key == "output_route":
            options = [(label, str(n)) for n, label in enumerate(OUTPUT_ROUTES)
                       if item["min"] <= n <= item["max"]]
        elif key == "pseudo_color_mode":
            options = [(name, str(n)) for n, name in enumerate(("Grayscale", "Reverse", "Rainbow", "Hot Iron"))]
        elif key == "shutter":
            options = [("Open", "open"), ("Closed", "closed")]
            if item["value"] == "unknown":
                options.insert(0, ("Unknown", "unknown"))
        elif key == "cpld_reset":
            options = [("Auto" if mode == "AUTO" else f"Force {mode}", mode) for mode in CPLD_MODES]
        self.settings_section.set_body_widget_visible(self.choice, options is not None)
        self.settings_section.set_body_widget_visible(self.value, options is None)
        self.settings_section.set_body_widget_visible(self.choice_label, options is not None)
        self.settings_section.set_body_widget_visible(self.value_label, options is None)
        if options is not None:
            self.choice.blockSignals(True)
            self.choice.clear()
            for row, (label, value) in enumerate(options):
                if value is None:
                    self.choice.insertSeparator(row)
                else:
                    self.choice.addItem(label, value)
                # The same combo is reused when changing the setting or output route.
                self.choice.view().setItemDelegateForRow(row, self._choice_separator if value is None else None)
            self.choice.setMaxVisibleItems(max(1, len(options)))
            if key == "shutter" and item["value"] == "unknown":
                self.choice.model().item(0).setEnabled(False)
            index = self.choice.findData(selected)
            self.choice.setCurrentIndex(index if key in CHOICE_KEYS else max(0, index))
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
        elif key == "cpld_reset":
            self._cpld_hint(item)
        else:
            hint = hints.get(item["apply"], str(item["apply"]))
            if item["apply"] == "immediate" and key in (
                "tdc_sensor_enable", "tdc_lens_enable",
                "tdc_sensor_reference_temperature_c", "tdc_lens_reference_temperature_c",
            ):
                hint = "Saved to CFG. Applies when the background TDC update completes."
            if self.key.currentData() in NR_ENABLE_KEYS:
                level = NR_LEVELS[self._last_nr[key]]
                hint = (f"On uses {level}. Select Strength to change it. "
                        "Write saves the selection for the next frame.")
            elif self._strength_locked():
                hint = "Set Enable to On before adjusting strength."
            elif key == "spatial_nr_strength":
                hint = ("Low preserves more detail. High smooths more grain. "
                        "Write applies on the next frame, even with Temporal_NR off.")
            elif is_nr:
                hint = ("Low follows motion faster. High smooths steady scenes. "
                        "Write applies on the next frame.")
            if key in OUTPUT_CONTROLS:
                hint = self._output_hint()
            if key == "runtime_bpr_enable":
                if self._independent_bpr():
                    hint = ("Saved to CFG. On repairs dynamic points after the next successful FFC, "
                            "even with Static BPR off. Off clears the dynamic table.")
                else:
                    hint = ("Saved to CFG. On detects points at the next FFC. "
                            "Enable BPR Correction to repair them. Off clears dynamic points.")
            if key in CORRECTION_SETTINGS:
                hint = self._correction_notices.get(key, "Write saves the setting and applies it when Liveview is running.")
                if key in self._correction_notices:
                    saved = "On" if str(item["value"]) == "1" else "Off"
                    hint += f" Last known CFG value is {saved}."
            if key == "bpr_correction":
                hint += (" Repairs points from dpc_table.bin. Runtime BPR works independently."
                         if self._independent_bpr() else " Controls all repairs.")
            if key == "fps" and self.choice.currentIndex() < 0:
                hint = f"The saved value is {item['value']} FPS. {hint}"
            if key == "agc_weighted_adaptive_gain_target_span":
                hint += " Adaptive Gain uses Target / (P99 - P1), bounded by Min and Max with noise protection."
            self.apply_hint.setText(hint)
        self._update_apply_enabled()

    def correction_write_result(self, key, error):
        if error is None:
            self._correction_notices.pop(key, None)
            return
        self._correction_notices[key] = {
            "NUC_APPLY_FAILED": "NUC is off. Check that the NUC table is loaded.",
            "BPR_APPLY_FAILED": "Static BPR write rejected. Check for an active RAW capture.",
            "CORRECTION_CFG_SAVE_FAILED": "CFG save failed. The previous correction state was retained.",
            "CORRECTION_RESTORE_FAILED": "CFG save and rollback failed. Restart Liveview to reload the saved setting.",
            "CFG_RESTART_REQUIRED": "Restart Liveview to load the uploaded CFG.",
            "TIMEOUT": "Write timed out. Use Read to confirm the setting.",
        }.get(str(error), f"Write rejected ({error}).")
        if self._device_key() == key:
            self._key_changed()

    def output_write_result(self, cmd, reply):
        # Keep a rejection visible across the automatic CFG and status readbacks.
        # dsi_error can already be back to zero after a successful rollback.
        self._output_notice = ""
        key = "test_pattern" if cmd.kind == "test_pattern" else cmd.parameter
        if reply.get("ok"):
            if key in OUTPUT_SETTINGS and key in self.schema:
                self.schema[key]["value"] = reply["value"]
            if key == "test_pattern":
                pattern = reply.get("test_pattern")
                if type(pattern) is int and 0 <= pattern < len(TEST_PATTERNS):
                    if pattern and "mipi_source" in self.schema:
                        self.schema["mipi_source"]["value"] = "0"
                        self._output_status["mipi_source_active"] = 0
                    self._set_pattern(pattern)
            elif key == "mipi_source":
                if "test_pattern" in self.schema:
                    self._set_pattern(0)
                stage = str(reply.get("value"))
                if self._active_route and stage in map(str, range(len(MIPI_SOURCES))):
                    self._output_status["mipi_source_active"] = int(stage)
        else:
            requested = cmd.text.split()[-1]
            labels = {"mipi_source": MIPI_SOURCES, "output_route": OUTPUT_ROUTES, "test_pattern": TEST_PATTERNS}
            choices = labels.get(key, ())
            target = next((name for i, name in enumerate(choices) if str(i) == requested),
                          SETTING_LABELS.get(key, key))
            error = reply.get("error", "SETTING_REJECTED")
            detail = {
                "TEST_PATTERN_FAILED": "The camera could not prepare the test pattern.",
                "LIVEVIEW_REQUIRED": "Start Liveview before selecting a test pattern.",
                "MIPI_FULL_RANGE_REQUIRED": "Load the updated NT35510 panel module and check full_range=Y.",
                "CPLD_RESET_FAILED": "Check L_GPIO(3) access and the CPLD reset timer on the device.",
                "MIPI_OSD_INIT_FAILED": "Check that nvt_fb.ko is loaded and FB0 is available.",
                "MIPI_OSD_ENABLE_FAILED": "Could not enable the FB0 video mask. Check nvt_fb.ko.",
                "MIPI_OSD_DISABLE_FAILED": "Could not disable the FB0 mask for RAW. Check nvt_fb.ko.",
                "MIPI_OSD_ALLOC_FAILED": "Check available memory for the 1280×480 MIPI mask.",
                "MIPI_OSD_LAYOUT_MISMATCH": "FB0 requires 1280×480 ARGB4444 at (0, 0) without scaling.",
                "MIPI_VIDEO_RELEASE_FAILED": "Could not release the previous video buffer. Retry the source change.",
                "MIPI_CAPS_FAILED": "VideoOut could not read the panel size.",
                "MIPI_INPUT_READ_FAILED": "VideoOut could not read the input format.",
                "MIPI_INPUT_FORMAT_MISMATCH": "VideoOut did not accept unrotated NV12.",
                "MIPI_WORKER_FAILED": "The RAW packing worker could not start. Check device memory.",
                "OUTPUT_CFG_RESTART_REQUIRED": "Restart Liveview to load the uploaded CFG.",
                "OUTPUT_CFG_SAVE_FAILED": "The device could not save the CFG.",
                "OUTPUT_CFG_RESTORE_FAILED": "CFG save and output restore failed. Check the active output.",
                "DSI_STOP_FAILED": "MIPI stop failed. Check the active output before retrying.",
                "DSI_STOP_RESTORE_FAILED": "MIPI stopped and could not restart. Check the active output and retry.",
                "SETTING_REJECTED": "The device did not report the cause. Check the panel module and CFG.",
            }.get(error, str(error))
            if error in ("MIPI_OUTPUT_SIZE_MISMATCH", "MIPI_INPUT_SIZE_MISMATCH"):
                side = "output" if error == "MIPI_OUTPUT_SIZE_MISMATCH" else "input"
                detail = (f"VideoOut {side} is {reply.get('width')}×{reply.get('height')}. "
                          "All MIPI sources require 1280×480.")
            elif reply.get("result") and (
                detail == error or str(error).startswith("MIPI_OSD_")
                or error in ("MIPI_CAPS_FAILED", "MIPI_INPUT_READ_FAILED", "MIPI_VIDEO_RELEASE_FAILED")
            ):
                detail += f" (result {reply['result']})"
            if error == "OUTPUT_TIMEOUT":
                self._output_notice = f"{target} write timed out. Checking the active output."
            else:
                self._output_notice = f"{target} rejected. {detail}"
        if self._device_key() in OUTPUT_CONTROLS:
            self._key_changed()

    def _output_hint(self):
        summary = self._output_summary()
        if self._output_notice:
            return self._output_notice + "\n" + summary.rstrip()
        key = self._device_key()
        if key in SOURCE_KEYS:
            if self._output_status.get("liveview") is False:
                return summary + "Start Liveview to use test patterns."
            choice = self.choice.currentData()
            pattern = choice and choice.startswith("p")
            if choice and not pattern and choice != "0":
                return summary + ("MIPI sends 1280×480 RAW. UVC keeps normal video." if self._active_route == 2
                                  else "Write selects the RAW source for 1280×480 MIPI output.")
            if self._active_route:
                hint = "MIPI 1280×480 sends 0 P1 0 P2 … (0 = black). Keep the second pixel of each pair."
                return summary + hint + (" Restart clears the pattern." if pattern else "")
            return summary + ("All active outputs show this pattern until Liveview restarts." if pattern
                              else "Normal Video restores the camera image on all active outputs.")
        return (summary + "Write saves and switches the output. MIPI DSI Only pauses UVC video. "
                "Virtual COM stays connected. Read checks the active output.")

    def _output_summary(self):
        status = self._output_status
        route = self._active_route
        if status.get("liveview") is False:
            return "Liveview stopped. "
        summary = f"Active output: {OUTPUT_ROUTES[route]}. " if route is not None else ""
        if self._pattern_id and not self._mipi_active:
            summary += f"Active source: {TEST_PATTERNS[self._pattern_id]}. "
        elif self._mipi_active is not None:
            summary += f"MIPI: {MIPI_SOURCES[self._mipi_active]}. "
        elif route == 0 and "mipi_source_active" in status:
            summary += "MIPI inactive. "
        if self._device_key() == "output_route" and route and "dsi_submitted" in status and "dsi_dropped" in status:
            overruns = f" ({status['dsi_overruns']} due to a full queue)" if "dsi_overruns" in status else ""
            summary += f"DSI submitted {status['dsi_submitted']}, dropped {status['dsi_dropped']}{overruns}. "
        if status.get("dsi_restarts"):
            summary += f"DSI restarts: {status['dsi_restarts']}. "
        if self._mipi_active:
            summary += f"RAW skipped: {status.get('mipi_raw_skipped', 0)}. "
        if status.get("dsi_error") == -55 and route and status.get("dsi_overruns"):
            summary += "DSI queue full (-55). Check that submitted keeps increasing. "
        elif status.get("dsi_error"):
            summary += f"DSI error {status['dsi_error']}. Check the panel and retry. "
        return summary

    def _set_pattern(self, pattern):
        if "test_pattern" in self.schema:
            self.schema["test_pattern"]["value"] = str(pattern)
        else:
            # Firmware advertises pattern support through status, outside the CFG schema.
            item = dict(key="test_pattern", group="Liveview", value=str(pattern),
                        min=0, max=len(TEST_PATTERNS) - 1, step=1, apply="runtime_only")
            self._replace_schema({**self.schema, "test_pattern": item})

    def update_output_status(self, status, *, explicit=False):
        if "cpld_mode" in status:
            self.cpld_reply(dict(mode=status["cpld_mode"], level=status.get("cpld_level"),
                                 pending=status.get("cpld_pending")), background=True)
        # A failed panel start can leave the active route different from the CFG.
        before = self._active_route, self._mipi_active, self._pattern_id
        route = status.get("output_route_active")
        if type(route) is int and 0 <= route < len(OUTPUT_ROUTES):
            self._output_status = dict(status)
            reason = "MIPI DSI Only" if route == 1 else ""
            self.uvc_pause_changed.emit(reason if status.get("liveview", True) else "Liveview stopped")
        pattern = status.get("test_pattern")
        if type(pattern) is int and 0 <= pattern < len(TEST_PATTERNS):
            self._set_pattern(pattern)
        key = self._device_key()
        if key in SOURCE_KEYS and (explicit or before != (self._active_route, self._mipi_active, self._pattern_id)):
            self._key_changed()
        elif key in OUTPUT_CONTROLS:
            self.apply_hint.setText(self._output_hint())
            self._update_apply_enabled()

    def _update_apply_enabled(self):
        ready = self.ready and not self.capture_active and not self.control_pending and bool(self.schema)
        key = self._device_key()
        position_selected = key != "shutter" or self.choice.currentData() in ("open", "closed")
        ready = ready and not self._strength_locked()
        self.choice.setEnabled(ready)
        valid_choice = key not in CHOICE_KEYS or self.choice.currentData() is not None
        if key in SOURCE_KEYS and self._output_status.get("liveview") is False:
            choice = self.choice.currentData() or ""
            valid_choice = valid_choice and key == "mipi_source" and not choice.startswith("p")
        if key == "gamma" and "curve" in self.schema.get(key, {}):
            ready = ready and not self.gamma.restart_required
        self.apply.setEnabled(ready and position_selected and valid_choice)

    def update_value(self, key, value):
        if key == LEGACY_SPATIAL_NR_KEY:
            key = "spatial_nr_strength"
        if key in self.schema:
            self.schema[key]["value"] = value
            if self._device_key() == key:
                self._key_changed()

    def _read(self):
        if self._device_key() == "test_pattern":
            self.command.emit("GET liveview status")
            return
        if self._device_key() == "gamma" and "curve" in self.schema["gamma"]:
            self.gamma.timer.stop()
            self.gamma_read_requested.emit()
            return
        self.command.emit(setting_command("GET", self._wire_key()))

    def _apply(self):
        if self._strength_locked():
            return
        key = self._device_key()
        if key == "gamma" and "curve" in self.schema[key]:
            self.gamma.timer.stop()
            self.command.emit(self.gamma.command("value"))
            return
        if key in CHOICE_KEYS:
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
        if key in SOURCE_KEYS:
            if value.startswith("p"):
                self.command.emit(f"EXEC {TEST_PATTERN_OPERATION} {value[1:]}")
                return
            if key == "test_pattern" or (value == "0" and self._pattern_id and not self._mipi_active):
                self.command.emit(f"EXEC {TEST_PATTERN_OPERATION} 0")
                return
        if key == "shutter":
            if value in ("open", "closed"):
                self.command.emit(setting_command("SET", key, "OPEN" if value == "open" else "CLOSE"))
            return
        self.command.emit(setting_command("SET", self._wire_key(), value))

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
