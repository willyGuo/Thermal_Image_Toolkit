"""Shared SoC reference controls for native Tone Mapping and pipelines."""

from thermal_toolkit.core.qt import QCheckBox
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox
from thermal_toolkit.algorithms.parameters import DEFAULT_TONE_MAPPING_PARAMETERS
from thermal_toolkit.ui.widgets.inputs import FocusWheelDoubleSpinBox


SOC_CONTROL_SPECS = (
    ("Background Mode", "background_mode", 0, 0, 0, 0,
     "Adaptive Tail: first enabled step, native DN input; replaces Tone Mapping. Classic retains the preceding 8-bit input."),
    ("Protect Highlights / Shadows", "background_protect_extremes", 0, 1, 0, 1,
     "Adaptive Tail only: taper brightness offsets near black/white to retain detail. No denoising."),
    ("Large Scale Gain (SoC Reference)", "large_scale_gain", 0, 8, 1, 0.1,
     "Added contrast from the 1/8-resolution guide; 0 disables this term. No denoising."),
    ("Background Low Percentile", "background_low_percentile", 0, 49.9, 1, 0.1,
     "Lower percentile used to estimate the background DN span."),
    ("Background High Percentile", "background_high_percentile", 50.1, 100, 1, 0.1,
     "Upper percentile used to estimate background span; small hot regions may be excluded."),
    ("Target Median Gray", "background_target_gray", 0, 255, 0, 1,
     "Classic: map input P50 here. Adaptive: target the tail-mapped P50, with optional highlight/shadow protection."),
    ("Background Output Span", "background_output_span", 1, 255, 0, 1,
     "Requested gray span across the selected percentiles, before gain cap and output clipping."),
    ("Maximum Gain (Gray / Input DN)", "background_max_gain", 0.1, 64, 1, 0.1,
     "Classic: maximum slope per input DN. Adaptive: slope after the tail LUT, in 8-bit gray units. Later steps use 8-bit input."),
)


def create_soc_controls(owner, prefix):
    controls = {}
    defaults = DEFAULT_TONE_MAPPING_PARAMETERS["background_soc"]
    for _, key, low, high, decimals, step, tooltip in SOC_CONTROL_SPECS:
        if key == "background_mode":
            widget = FocusWheelComboBox()
            widget.addItem("Classic Background", "classic")
            widget.addItem("Adaptive Tail + Protected Background", "adaptive_tail")
            widget.setToolTip(tooltip)
            setattr(owner, f"{prefix}_{key}", widget)
            controls[key] = widget
            continue
        if key == "background_protect_extremes":
            widget = QCheckBox("Enable")
            widget.setChecked(defaults[key])
            widget.setToolTip(tooltip)
            setattr(owner, f"{prefix}_{key}", widget)
            controls[key] = widget
            continue
        widget = FocusWheelDoubleSpinBox()
        widget.setRange(low, high)
        widget.setDecimals(decimals)
        widget.setSingleStep(step)
        widget.setValue(defaults[key])
        widget.setToolTip(tooltip)
        setattr(owner, f"{prefix}_{key}", widget)
        controls[key] = widget
    return controls
