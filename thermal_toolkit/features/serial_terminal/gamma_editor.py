"""Immediate ISP Gamma preview and explicit, atomic ISP CFG writes."""

import math

from PyQt5.QtCore import Qt, QSignalBlocker, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QSlider, QWidget

from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox, FocusWheelDoubleSpinBox


def _level(value):
    if value is None:
        return None
    if type(value) not in (float, int) or not math.isfinite(value) or not 0.1 <= value <= 3:
        raise ValueError("Invalid ISP gamma")
    ticks = round(value * 20)
    if not math.isclose(ticks / 20, value):
        raise ValueError("Invalid ISP gamma step")
    return ticks


def validate_curve(curve):
    if not isinstance(curve, dict):
        raise ValueError("Invalid ISP Gamma settings")
    for prefix in ("", "saved_"):
        if curve.get(prefix + "enabled") not in (0, 1) or prefix + "value" not in curve:
            raise ValueError("Incomplete ISP Gamma settings")
        _level(curve[prefix + "value"])


class GammaEditor(QWidget):
    preview = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.enable = FocusWheelComboBox()
        self.enable.addItems(["Off", "On"])
        self.value = FocusWheelDoubleSpinBox()
        self.value.setDecimals(2)
        self.value.setSingleStep(0.05)
        self.value.setKeyboardTracking(False)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setMinimumHeight(24)
        self.slider.setStyleSheet("""
            QSlider::groove:horizontal {
                height: 6px; border-radius: 3px; background: #46505c;
            }
            QSlider::sub-page:horizontal { background: #509cd2; border-radius: 3px; }
            QSlider::handle:horizontal {
                width: 16px; margin: -6px 0; border-radius: 9px;
                border: 1px solid #d1edff; background: #85ccff;
            }
            QSlider::handle:horizontal:hover { background: #b1e0ff; }
            QSlider::handle:horizontal:pressed { background: #52aeef; }
            QSlider::sub-page:horizontal:disabled { background: #515b66; }
            QSlider::handle:horizontal:disabled { background: #737e88; border-color: #939ca6; }
        """)
        self.slider.setRange(2, 60)
        self.slider.setPageStep(5)
        self.slider.setAccessibleName("Gamma preview")
        self.slider.setToolTip("0.10 – 3.00 in steps of 0.05")
        self.value.setToolTip("A custom ISP curve is preserved until you edit the value.")
        self.status = QLabel()
        self.status.setWordWrap(True)
        form.addRow("Enable", self.enable)
        form.addRow("Gamma", self.value)
        scale = QHBoxLayout()
        scale.addWidget(QLabel("0.10"))
        scale.addWidget(self.slider, 1)
        scale.addWidget(QLabel("3.00"))
        form.addRow(scale)
        form.addRow(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._send_preview)
        self.enable.currentIndexChanged.connect(self._enable_changed)
        self.value.valueChanged.connect(self._value_changed)
        self.slider.valueChanged.connect(self._slider_changed)
        self._custom = False
        self.restart_required = False

    def display(self, curve, *, select=None):
        """Only a deliberate read or confirmed write resets the input widgets."""
        validate_curve(curve)
        self.restart_required = bool(curve.get("restart_required"))
        if self.restart_required:
            self.notice("Restart Liveview to reload the ISP CFG.")
            return
        if select is not None:
            self.timer.stop()
            prefix = "saved_" if select == "saved" else ""
            ticks = _level(curve[prefix + "value"])
            self._custom = ticks is None
            with QSignalBlocker(self.enable), QSignalBlocker(self.value), QSignalBlocker(self.slider):
                self.enable.setCurrentIndex(int(curve[prefix + "enabled"]))
                self.value.setRange(0.05 if self._custom else 0.10, 3.0)
                self.value.setSpecialValueText("Custom" if self._custom else "")
                self.value.setValue(0.05 if self._custom else ticks / 20)
                self.slider.setValue(20 if self._custom else ticks)
            self._enable_inputs()

        def label(prefix):
            level = curve[prefix + "value"]
            text = "Custom" if level is None else f"{level:.2f}"
            return text if curve[prefix + "enabled"] else f"Off ({text})"

        status = f"Active: {label('')}    Saved: {label('saved_')}"
        if self._custom:
            status += "\nEditing the value replaces the custom curve."
        self.status.setText(status)

    def _enable_inputs(self):
        on = self.enable.currentIndex() == 1
        self.value.setEnabled(on)
        self.slider.setEnabled(on)

    def _enable_changed(self):
        self._enable_inputs()
        self._schedule()

    def _slider_changed(self, ticks):
        self.value.setValue(ticks / 20)

    def _value_changed(self, value):
        ticks = max(2, min(60, int(value * 20 + 0.5)))
        self._custom = False
        with QSignalBlocker(self.value), QSignalBlocker(self.slider):
            self.value.setSpecialValueText("")
            self.value.setMinimum(0.10)
            self.value.setValue(ticks / 20)
            self.slider.setValue(ticks)
        self._schedule()

    def _schedule(self):
        if self.isEnabled() and not self.timer.isActive():
            self.timer.start()

    def _send_preview(self):
        if self.isEnabled() and not self.isHidden() and not self.restart_required:
            self.preview.emit(self.command("preview"))

    def command(self, parameter):
        level = "keep" if self._custom else f"{self.value.value():.2f}"
        return f"SET gamma {parameter} {level} {self.enable.currentIndex()}"

    def notice(self, message):
        self.timer.stop()
        self.status.setText(message)
