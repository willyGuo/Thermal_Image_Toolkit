"""Shared Image/Tone Mapping and Image/UVC Enhancement selector."""
from thermal_toolkit.algorithms.weighted_single_scale import SIMPLE_WEIGHTED_OPTIONS, SIMPLE_WEIGHTED_TOOLTIP
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox


def create_weighted_simple_control():
    control = FocusWheelComboBox()
    for label, value in SIMPLE_WEIGHTED_OPTIONS:
        control.addItem(label, value)
    control.setToolTip(SIMPLE_WEIGHTED_TOOLTIP)
    return control
