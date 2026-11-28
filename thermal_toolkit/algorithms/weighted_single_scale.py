"""Optional brightness curve and one-scale RAW residual for Weighted Mapping."""
import numpy as np
from thermal_toolkit.algorithms.histogram import _histogram_percentile
from thermal_toolkit.algorithms.multiscale import _guided_self, LIFT_INPUT, LIFT_OUTPUTS

SIMPLE_WEIGHTED_OPTIONS = (
    ("Off", "off"),
    ("Brightness Only", "brightness"),
    ("Brightness + Local Contrast (Mild)", "mild"),
    ("Brightness + Local Contrast (Strong)", "strong"),
)
SIMPLE_WEIGHTED_TOOLTIP = (
    "Optional single-scale trial: compress Weighted output to 5..211, then lift shadows/midtones. "
    "Mild/Strong also add one bounded guided-filter residual from this stage's input. "
    "Brightness Only performs no spatial filtering. Uses one global Weighted LUT; selected Grid "
    "is retained while bypassed. Incompatible with Balanced Background. Current Clip, Bright Weight, "
    "Linear Mixing and Gain Limit are respected; Gain Limit bounds the Weighted LUT before this "
    "processing, not the final local contrast. To match the trial: Clip 2, Redistribution On, "
    "Bright Weight 1, Linear Mixing Off, Gain Limit Off, Automatic Clip Off. "
    "Tone Mapping uses native RAW DN; Enhancement uses the preceding 8-bit input."
)


def brightness_curve_gray(gray):
    compressed = 5. + 206. * np.asarray(gray, dtype=float) / 255.
    return np.interp(compressed, LIFT_INPUT, LIFT_OUTPUTS['medium'])


def finish_weighted_simple(image, lut, histogram, mode, stage_data=None):
    if mode not in ('brightness', 'mild', 'strong'):
        raise ValueError(f"Unsupported Weighted brightness/local contrast mode: {mode}")
    source = np.asarray(image)
    tone_lut = brightness_curve_gray(lut)
    baseline = tone_lut[source]
    info = dict(simple_mode=mode, simple_input_domain='stage_input_dn',
                simple_radius_pixels=None, simple_epsilon_dn=None,
                simple_gain_gray_per_dn=0., simple_limit_gray=0.,
                simple_lut_scope='weighted_before_brightness_and_local_contrast')
    output = baseline
    if mode != 'brightness':
        low, high = (_histogram_percentile(histogram, p) for p in (1., 99.))
        span = max(high - low, 32.)
        epsilon = max(2., .12 * span)
        gain = min(.8, 510. / span) if mode == 'mild' else min(1.2, 765. / span)
        limit = 32. if mode == 'mild' else 44.
        smooth = _guided_self(source.astype(float), 24, epsilon)
        correction = np.clip((source.astype(float) - smooth) * gain, -limit, limit)
        output = np.clip(baseline + correction, 3., 246.)
        info.update(simple_radius_pixels=24, simple_epsilon_dn=epsilon,
                    simple_gain_gray_per_dn=gain, simple_limit_gray=limit,
                    simple_p1_dn=low, simple_p99_dn=high, simple_scene_span_dn=span)
    mapped = np.floor(np.clip(output, 0., 255.) + .5).astype(np.uint8)
    if stage_data is not None:
        stage_data.clear()
        stage_data.update(weighted_global=np.asarray(lut[source], dtype=np.uint8).copy(),
                          brightness_curve=np.floor(baseline + .5).astype(np.uint8),
                          final=mapped.copy())
    info.update(output_min=int(mapped.min()), output_max=int(mapped.max()))
    return np.ascontiguousarray(mapped), info
