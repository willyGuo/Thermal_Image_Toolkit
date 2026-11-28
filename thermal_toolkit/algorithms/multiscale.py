"""Native-DN multiscale tone mapping with independently bounded detail bands."""

import numpy as np
from thermal_toolkit.core.opencv import cv2
from thermal_toolkit.algorithms.multiscale_math import bounded_band_lut, support_lut, headroom_lut


DEFAULT_MULTISCALE_PARAMETERS = {
    "multiscale_math_mode": "reference",
    "multiscale_dn_mode": "manual",
    "multiscale_background_lift": "medium",
    "multiscale_base_white": 211.0,
    "multiscale_clip_factor": 1.8,
    "multiscale_linear_fraction": 0.45,
    "multiscale_fine_radius": 2,
    "multiscale_fine_eps_dn": 5.0,
    "multiscale_mid_radius": 10,
    "multiscale_mid_eps_dn": 28.0,
    "multiscale_base_radius": 40,
    "multiscale_base_eps_dn": 100.0,
    "multiscale_coarse_gain": 0.65,
    "multiscale_coarse_limit": 44.0,
    "multiscale_middle_gain": 1.2,
    "multiscale_middle_limit": 30.0,
    "multiscale_mid_gate_dn": 3.0,
    "multiscale_fine_gain": 0.45,
    "multiscale_fine_limit": 8.0,
    "multiscale_fine_core_dn": 1.5,
}

# Manual thresholds/gains retain native-DN semantics. Auto explicitly changes
# their coordinate system and reports effective native thresholds/gains.
MULTISCALE_BOUNDS = {
    "base_white": (8., 240.), "clip_factor": (.1, 100.),
    "linear_fraction": (0., 1.),
    "fine_radius": (1, 128), "mid_radius": (1, 256), "base_radius": (1, 256),
    "fine_eps_dn": (.01, 65535.), "mid_eps_dn": (.01, 65535.),
    "base_eps_dn": (.01, 65535.),
    "coarse_gain": (0., 8.), "middle_gain": (0., 8.), "fine_gain": (0., 8.),
    "coarse_limit": (.1, 128.), "middle_limit": (.1, 128.),
    "fine_limit": (.1, 64.), "mid_gate_dn": (.01, 65535.),
    "fine_core_dn": (0., 65535.),
}
LIFT_INPUT = np.array([0, 12, 28, 60, 90, 130, 170, 200, 255], dtype=float)
LIFT_OUTPUTS = {
    "off": LIFT_INPUT,
    "mild": [0, 17, 38, 80, 109, 140, 170, 200, 255],
    "medium": [0, 22, 48, 89, 115, 143, 170, 200, 255],
    "strong": [0, 28, 58, 99, 126, 150, 174, 200, 255],
}


def _parameters(parameters):
    unknown = set(parameters) - set(DEFAULT_MULTISCALE_PARAMETERS)
    if unknown:
        raise ValueError(f"Unsupported multiscale parameters: {sorted(unknown)}")
    values = dict(DEFAULT_MULTISCALE_PARAMETERS)
    values.update(parameters)
    result = {}
    for key, value in values.items():
        name = key.removeprefix("multiscale_")
        if name == "math_mode":
            if value not in ("reference", "soc_lut"):
                raise ValueError("Math Mode must be reference or soc_lut.")
        elif name == "dn_mode":
            if value not in ("manual", "auto"):
                raise ValueError("DN Mode must be manual or auto.")
        elif name == "background_lift":
            if value not in LIFT_OUTPUTS:
                raise ValueError("Background Lift must be off, mild, medium or strong.")
        else:
            value = float(value)
            low, high = MULTISCALE_BOUNDS[name]
            if not np.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{key} must be finite and in {low}..{high}.")
            if name.endswith("radius"):
                if value != int(value):
                    raise ValueError(f"{key} must be an integer pixel radius.")
                value = int(value)
        result[name] = value
    return result


def _box(image, radius):
    return cv2.boxFilter(image, cv2.CV_64F, (2 * radius + 1,) * 2,
                         borderType=cv2.BORDER_REFLECT_101)


def _guided_self(image, radius, epsilon_dn):
    center = float(image.mean())
    centered = image - center
    mean = _box(centered, radius)
    variance = np.maximum(_box(centered * centered, radius) - mean * mean, 0.)
    slope = variance / (variance + epsilon_dn ** 2)
    intercept = mean - slope * mean
    return _box(slope, radius) * centered + _box(intercept, radius) + center


def _base_mapping(base, white, clip_factor, linear_fraction):
    low, high = np.percentile(base, [.1, 99.9])
    info = dict(base_black_dn=float(low), base_white_dn=float(high),
                base_output_black_gray=5., base_output_white_gray=white,
                base_clip_factor=clip_factor, base_linear_fraction=linear_fraction)
    if high - low <= 1e-9:
        info.update(constant_input=True, histogram_cap=0.)
        return np.full_like(base, (5. + white) / 2.), info
    centers = np.arange(np.floor(low), np.ceil(high) + 1)
    edges = np.r_[centers - .5, centers[-1] + .5]
    histogram = np.histogram(np.clip(base, centers[0], centers[-1]), bins=edges)[0].astype(float)
    cap = clip_factor * float(histogram[histogram > 0].mean())
    clipped = np.minimum(histogram, cap)
    cdf = np.cumsum(clipped) - .5 * clipped
    cdf = (cdf - cdf[0]) / (cdf[-1] - cdf[0])
    linear = np.clip((centers - low) / (high - low), 0., 1.)
    lut = 5. + (white - 5.) * ((1. - linear_fraction) * cdf + linear_fraction * linear)
    info.update(constant_input=False, histogram_cap=cap)
    return np.interp(base, centers, lut), info


def _bounded_band(band, gain, limit):
    return limit * np.tanh(gain * band / limit)


def _add_with_headroom(base, residual):
    positive = np.maximum(246. - base, 1.)
    negative = np.maximum(base - 3., 1.)
    room = np.where(residual >= 0, positive, negative)
    return base + room * np.tanh(residual / room)


def _u8(image):
    return np.floor(np.clip(image, 0., 255.) + .5).astype(np.uint8)


def _adapt_scene(source, parameters):
    """Use robust scene/noise scales; preserve native input/domain metadata.

    835 is a working coordinate span matching the original prototype tuning,
    not a sensor bit-depth or an output contrast target. The noise proxy is
    a spatial 2x2 Haar MAD; textures/FPN may contribute, so it is not NETD.
    """
    p = dict(parameters)
    low, high = np.percentile(source, [1, 99])
    even_h, even_w = source.shape[0] // 2 * 2, source.shape[1] // 2 * 2
    if even_h and even_w:
        a = source[:even_h, :even_w]
        haar = (a[::2, ::2] - a[::2, 1::2] - a[1::2, ::2] + a[1::2, 1::2]) / 2.
        noise = float(np.median(np.abs(haar - np.median(haar))) / .67448975)
    else:
        noise = 0.
    reference_span = 835.
    # The final term bounds the working-domain extent even for isolated
    # extreme pixels missed by robust percentiles; never clip those pixels.
    span = max(float(high - low), 32. * noise, 1.,
               float(np.ptp(source)) * reference_span / 65535.)
    scale = span / reference_span
    offset = float(source.min())
    working = (source - offset) / scale
    working_noise = noise / scale
    p['fine_eps_dn'] = max(p['fine_eps_dn'], .8 * working_noise)
    p['mid_gate_dn'] = max(p['mid_gate_dn'], 1.5 * working_noise)
    p['fine_core_dn'] = max(p['fine_core_dn'], working_noise)
    info = dict(scene_p1_dn=float(low), scene_p99_dn=float(high),
                noise_proxy_dn=noise, auto_reference_span=reference_span,
                dn_scale=scale, dn_offset=offset,
                effective_fine_epsilon_dn=p['fine_eps_dn'] * scale,
                effective_middle_epsilon_dn=p['mid_eps_dn'] * scale,
                effective_base_epsilon_dn=p['base_eps_dn'] * scale,
                effective_gate_dn=p['mid_gate_dn'] * scale,
                effective_coring_dn=p['fine_core_dn'] * scale,
                effective_coarse_gain_gray_per_dn=p['coarse_gain'] / scale,
                effective_middle_gain_gray_per_dn=p['middle_gain'] / scale,
                effective_fine_gain_gray_per_dn=p['fine_gain'] / scale)
    return working, p, info


def multiscale_tone_mapping_u8(image, input_max, stage_data=None, **parameters):
    """Map native DN directly to uint8. No tiles, semantic masks or sharpening.

    Defaults reproduce the balanced prototype with Medium Background Lift.
    Manual: epsilon is native DN and band gains are Gray/native-DN.
    Auto: those parameters use scene-normalized working DN; effective native
    thresholds/gains are reported. Limits are output Gray, radii are pixels.
    """
    if cv2 is None:
        raise RuntimeError("OpenCV is required for Multiscale Base + Detail.")
    source = np.asarray(image, dtype=np.float64)
    if source.ndim != 2 or not source.size or not np.isfinite(source).all():
        raise ValueError("Multiscale requires a nonempty finite 2D grayscale image.")
    if not np.isfinite(input_max) or input_max < 1:
        raise ValueError("Input maximum must be positive and finite.")
    if np.min(source) < 0 or np.max(source) > input_max:
        raise ValueError("Multiscale input is outside the configured DN domain.")
    p = _parameters(parameters)
    adaptation = dict(dn_mode=p['dn_mode'], dn_scale=1., dn_offset=0.)
    if p['dn_mode'] == 'auto':
        source, p, auto_info = _adapt_scene(source, p)
        adaptation.update(auto_info)
    fine = _guided_self(source, p['fine_radius'], p['fine_eps_dn'])
    mid = _guided_self(fine, p['mid_radius'], p['mid_eps_dn'])
    base = _guided_self(mid, p['base_radius'], p['base_eps_dn'])
    coarse_band, middle_band, fine_band = mid - base, fine - mid, source - fine
    mapped_base, info = _base_mapping(base, p['base_white'], p['clip_factor'], p['linear_fraction'])
    info['base_black_dn'] = info['base_black_dn'] * adaptation['dn_scale'] + adaptation['dn_offset']
    info['base_white_dn'] = info['base_white_dn'] * adaptation['dn_scale'] + adaptation['dn_offset']
    lifted_base = np.interp(mapped_base, LIFT_INPUT, LIFT_OUTPUTS[p['background_lift']])
    rms_squared = np.maximum(_box(middle_band * middle_band, 5), 0.)
    use_lut = p['math_mode'] == 'soc_lut'
    bounded = bounded_band_lut if use_lut else _bounded_band
    combine = headroom_lut if use_lut else _add_with_headroom
    support = support_lut(rms_squared, p['mid_gate_dn']) if use_lut else rms_squared / (rms_squared + p['mid_gate_dn'] ** 2)
    coarse = bounded(coarse_band, p['coarse_gain'], p['coarse_limit'])
    middle = bounded(middle_band, p['middle_gain'], p['middle_limit']) * support
    cored = np.sign(fine_band) * np.maximum(np.abs(fine_band) - p['fine_core_dn'], 0.)
    detail = bounded(cored, p['fine_gain'], p['fine_limit']) * support
    mapped = _u8(combine(lifted_base, coarse + middle + detail))
    if stage_data is not None:
        stage_data.clear()
        stage_data.update(base_mapped=_u8(mapped_base), base_lifted=_u8(lifted_base),
                          base_plus_coarse=_u8(combine(lifted_base, coarse)),
                          base_plus_mid=_u8(combine(lifted_base, coarse + middle)),
                          final=mapped.copy())
    info.update(adaptation)
    info.update(math_mode=p['math_mode'], lut_table_bytes=12290 if use_lut else 0,
                background_lift=p['background_lift'],
                lift_input_gray=LIFT_INPUT.tolist(),
                lift_output_gray=list(map(float, LIFT_OUTPUTS[p['background_lift']])),
                output_min=int(mapped.min()), output_max=int(mapped.max()),
                threshold_domain="scene_normalized_dn" if p['dn_mode'] == 'auto' else "native_dn", tile_based=False,
                extra_sharpening=False, temporal_filter=False)
    return np.ascontiguousarray(mapped), info
