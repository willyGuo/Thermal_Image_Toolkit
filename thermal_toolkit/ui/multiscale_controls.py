"""Parameter controls for native-DN Multiscale Base + Detail Tone Mapping."""

from thermal_toolkit.algorithms.multiscale import DEFAULT_MULTISCALE_PARAMETERS, MULTISCALE_BOUNDS
from thermal_toolkit.ui.widgets.inputs import FocusWheelComboBox, FocusWheelDoubleSpinBox, FocusWheelSpinBox


MULTISCALE_CONTROL_SPECS = (
    ("Math Mode", "math_mode", 0, 0,
     "Reference preserves float64 tanh/division. SoC LUT Preview approximates band limiting, flat-region gain and headroom using 12 KiB tables. Spatial filters and scene analysis are unchanged. This previews C-port quality; NumPy preview is not a desktop or SoC speed guarantee."),
    ("DN Mode", "dn_mode", 0, 0,
     "Manual preserves the original prototype's native-DN tuning. Auto adapts to scene P1/P99 and a spatial noise proxy to avoid smoothing away narrow-range scenes. In Auto, DN thresholds/gains below use normalized working DN; effective native values are reported."),
    ("Background Lift", "background_lift", 0, 0,
     "Lift the base shadows/midtones before detail recombination. Medium matches the brighter-background prototype. Base gray >= 200 is unchanged. Other objects in the same base-gray range also brighten."),
    ("Base White (Gray)", "base_white", 1, 1.,
     "Base mapping upper endpoint before Background Lift and detail recombination. Lower values reserve more highlight space."),
    ("Base Histogram Clip Factor", "clip_factor", 2, .1,
     "Cap base-histogram counts at this multiple of the populated-bin mean; clipped excess is discarded."),
    ("Base Linear Fraction", "linear_fraction", 2, .05,
     "0 = clipped histogram CDF; 1 = linear P0.1/P99.9 base mapping."),
    ("Fine Filter Radius (pixels)", "fine_radius", 0, 1,
     "First guided-filter radius. This separates sensor-scale residual from the two medium bands."),
    ("Fine Filter Epsilon (DN)", "fine_eps_dn", 2, 1.,
     "Edge threshold, squared internally. Manual uses native DN; Auto uses scene-normalized working DN and may raise the fine threshold using the spatial noise proxy. Effective native thresholds are reported."),
    ("Middle Filter Radius (pixels)", "mid_radius", 0, 1,
     "Second guided-filter radius, applied to the fine-filtered signal."),
    ("Middle Filter Epsilon (DN)", "mid_eps_dn", 2, 1.,
     "Second guided-filter threshold; squared internally. Native DN in Manual, scene-normalized DN in Auto."),
    ("Base Filter Radius (pixels)", "base_radius", 0, 1,
     "Third guided-filter radius. Larger values separate broader brightness variations."),
    ("Base Filter Epsilon (DN)", "base_eps_dn", 2, 1.,
     "Third guided-filter threshold; squared internally. Native DN in Manual, scene-normalized DN in Auto."),
    ("Coarse Band Gain (Gray / DN)", "coarse_gain", 2, .05,
     "Gain on middle-filter output minus base; 0 disables this band. Gray/native-DN in Manual, Gray/working-DN in Auto."),
    ("Coarse Band Limit (Gray)", "coarse_limit", 1, 1.,
     "Smooth positive/negative amplitude limit on the coarse band."),
    ("Middle Band Gain (Gray / DN)", "middle_gain", 2, .05,
     "Gain on fine-filter output minus middle-filter output; 0 disables this band. Gray/native-DN in Manual, Gray/working-DN in Auto."),
    ("Middle Band Limit (Gray)", "middle_limit", 1, 1.,
     "Smooth positive/negative amplitude limit on the middle band."),
    ("Flat-region Gate (DN)", "mid_gate_dn", 2, .5,
     "Local middle-band RMS threshold. Native DN in Manual, working DN in Auto. Auto also enforces a spatial-noise-based minimum. Larger values suppress middle/fine enhancement more in flat areas; the coarse band is unaffected."),
    ("Fine Detail Gain (Gray / DN)", "fine_gain", 2, .05,
     "Gain on the soft-cored original-minus-fine-filter residual; 0 disables fine detail. Gray/native-DN in Manual, Gray/working-DN in Auto."),
    ("Fine Detail Limit (Gray)", "fine_limit", 1, .5,
     "Smooth positive/negative amplitude limit on fine detail."),
    ("Fine Detail Coring (DN)", "fine_core_dn", 2, .5,
     "Subtract this DN threshold from fine residual magnitudes. Manual: native DN and 0 disables coring. Auto: working DN with a spatial-noise-based minimum, even when set to 0."),
)
MULTISCALE_CONTROL_LABELS = tuple((label, "multiscale_" + name)
                                 for label, name, *_ in MULTISCALE_CONTROL_SPECS)


def create_multiscale_controls(owner):
    controls = {}
    for _, name, decimals, step, tip in MULTISCALE_CONTROL_SPECS:
        key = "multiscale_" + name
        if name in ("background_lift", "dn_mode", "math_mode"):
            widget = FocusWheelComboBox()
            if name == "math_mode":
                options = (("Reference", "reference"), ("SoC LUT Preview", "soc_lut"))
            elif name == "dn_mode":
                options = (("Manual (Native DN)", "manual"), ("Auto (Scene + Noise)", "auto"))
            else:
                options = tuple((v.title(), v) for v in ("off", "mild", "medium", "strong"))
            for label, value in options:
                widget.addItem(label, value)
            widget.setCurrentIndex(widget.findData(DEFAULT_MULTISCALE_PARAMETERS[key]))
        else:
            widget = FocusWheelSpinBox() if name.endswith("radius") else FocusWheelDoubleSpinBox()
            widget.setRange(*MULTISCALE_BOUNDS[name])
            if not name.endswith("radius"):
                widget.setDecimals(decimals)
            widget.setSingleStep(step)
            widget.setValue(DEFAULT_MULTISCALE_PARAMETERS[key])
        widget.setToolTip(tip)
        setattr(owner, "tone_" + key, widget)
        controls[key] = widget
    return controls
