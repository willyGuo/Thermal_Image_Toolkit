"""Portable integer reference for downsampled large-scale contrast enhancement.

No SoC SDK or accelerator is assumed. All rounding/border rules are explicit;
this module is the comparison target for a future board implementation.
"""

import numpy as np


SCALE = 8
GAUSSIAN_Q12 = (9, 36, 111, 266, 496, 722, 816, 722, 496, 266, 111, 36, 9)


def _round_div(value, divisor):
    """Nearest integer, signed ties away from zero; use int64 accumulators."""
    value = np.asarray(value, dtype=np.int64)
    return np.where(value >= 0, (value + divisor // 2) // divisor,
                    -((-value + divisor // 2) // divisor))


def _percentile_q8(histogram, percentile_tenths):
    cumulative = np.cumsum(histogram, dtype=np.int64)
    rank = (int(cumulative[-1]) - 1) * int(percentile_tenths)
    index, remainder = divmod(rank, 1000)
    lo = int(np.searchsorted(cumulative, index, side="right"))
    hi = int(np.searchsorted(cumulative, index + bool(remainder), side="right"))
    return lo * 256 + int(_round_div((hi - lo) * remainder * 256, 1000))


def _gaussian_q8(image):
    current = image.astype(np.int64, copy=False)
    for axis in (1, 0):
        padding = [(0, 0), (0, 0)]
        padding[axis] = (6, 6)
        padded = np.pad(current, padding, mode="edge")
        total = np.zeros_like(current)
        for offset, weight in enumerate(GAUSSIAN_Q12):
            selection = [slice(None), slice(None)]
            selection[axis] = slice(offset, offset + current.shape[axis])
            total += padded[tuple(selection)] * weight
        current = _round_div(total, 4096)
    return current


def _upsample_q8(image, height, width):
    # Block centers are at (8*i+3.5). Pixel-center coordinates in Q8 are exact
    # for SCALE=8. Clamp indices at the borders; interpolate X then Y.
    def coordinates(length, count):
        position = ((2 * np.arange(length, dtype=np.int64) + 1) * 128) // SCALE - 128
        lower = position // 256
        return np.clip(lower, 0, count - 1), np.clip(lower + 1, 0, count - 1), position % 256

    x0, x1, wx = coordinates(width, image.shape[1])
    y0, y1, wy = coordinates(height, image.shape[0])
    horizontal = _round_div(image[:, x0] * (256 - wx) + image[:, x1] * wx, 256)
    return _round_div(horizontal[y0] * (256 - wy[:, None]) + horizontal[y1] * wy[:, None], 256)


def _mapping_parameters(low, high, target, span, maximum, strength):
    low, high, target, span, maximum, strength = map(float, (low, high, target, span, maximum, strength))
    if not np.isfinite([low, high, target, span, maximum, strength]).all():
        raise ValueError("SoC reference parameters must be finite.")
    if not 0 <= low < 50 < high <= 100:
        raise ValueError("SoC reference requires 0 <= Low < 50 < High <= 100.")
    if not (np.isclose(low * 10, round(low * 10), rtol=0, atol=1e-8)
            and np.isclose(high * 10, round(high * 10), rtol=0, atol=1e-8)):
        raise ValueError("SoC reference percentiles support steps of 0.1.")
    if not 0 <= target <= 255 or not 0 < span <= 255 or not 0 < maximum <= 64 or not 0 <= strength <= 8:
        raise ValueError("Target 0..255, span >0..255, maximum gain >0..64, large-scale gain 0..8 required.")

    return low, high, target, span, maximum, strength


def _q8(value):
    return int(np.floor(value * 256 + 0.5))


def _histogram_transform(histogram, low, high, target, span, maximum):
    low_q8 = _percentile_q8(histogram, round(low * 10))
    median_q8 = _percentile_q8(histogram, 500)
    high_q8 = _percentile_q8(histogram, round(high * 10))
    gain_q8 = min(_q8(maximum), int(_round_div(_q8(span) * 256, max(high_q8 - low_q8, 256))))
    return low_q8, median_q8, high_q8, gain_q8


def background_soc_u8(
    image, input_max, background_low_percentile=10.0,
    background_high_percentile=90.0, background_target_gray=128.0,
    background_output_span=120.0, background_max_gain=1.0, large_scale_gain=0.0,
    background_mode="classic", background_protect_extremes=False,
):
    """Median-anchored base plus a protected, 1/8-resolution contrast guide.

    Guide only: clamp original DN at percentile bounds, edge-pad, 8x8 block
    average, separable sigma~2 Gaussian, then center-aligned bilinear upscale.
    Original pixel residual is retained; there is no denoise or temporal state.
    """
    values = np.asarray(image)
    if values.ndim != 2 or not values.size or not np.isfinite(values).all():
        raise ValueError("SoC reference requires a non-empty, finite 2D image.")
    if not np.isfinite(input_max) or int(input_max) != input_max or not 1 <= input_max <= 65535:
        raise ValueError("Input maximum must be an integer in 1..65535.")
    low, high, target, span, maximum, strength = _mapping_parameters(
        background_low_percentile, background_high_percentile, background_target_gray,
        background_output_span, background_max_gain, large_scale_gain)

    if background_mode not in ("classic", "adaptive_tail"):
        raise ValueError("Unknown Background mode.")
    if background_mode == "adaptive_tail":
        from thermal_toolkit.algorithms.adaptive_tail import adaptive_background_u8
        return adaptive_background_u8(values, int(input_max), low, high, target, span,
                                      maximum, strength, background_protect_extremes)

    source = np.clip(values, 0, input_max).astype(np.int64)
    height, width = source.shape
    histogram = np.bincount(source.ravel(), minlength=int(input_max) + 1)
    low_q8, median_q8, high_q8, gain_q8 = _histogram_transform(histogram, low, high, target, span, maximum)
    spread_q8 = high_q8 - low_q8
    strength_q8 = _q8(strength)
    base_q8 = _q8(target) + _round_div((source * 256 - median_q8) * gain_q8, 256)
    small_height, small_width = (height + 7) // 8, (width + 7) // 8
    guide_median_q8 = 0
    if strength_q8:
        guide = np.clip(source * 256, low_q8, high_q8)
        guide = np.pad(guide, ((0, small_height * 8 - height), (0, small_width * 8 - width)), mode="edge")
        reduced = _round_div(guide.reshape(small_height, 8, small_width, 8).sum(axis=(1, 3)), 64)
        blurred = _gaussian_q8(reduced)
        # Median on the low-resolution guide avoids a full-size sort/histogram.
        ordered = np.sort(blurred.ravel())
        guide_median_q8 = int(_round_div(int(ordered[(ordered.size - 1) // 2]) + int(ordered[ordered.size // 2]), 2))
        large = _upsample_q8(blurred, height, width)
        base_q8 += _round_div((large - guide_median_q8) * strength_q8, 256)
    output = np.clip(_round_div(base_q8, 256), 0, 255).astype(np.uint8)
    return np.ascontiguousarray(output), {
        "background_low_dn": low_q8 / 256, "background_median_dn": median_q8 / 256,
        "background_high_dn": high_q8 / 256, "background_range_dn": spread_q8 / 256,
        "background_gain": gain_q8 / 256, "background_gain_q8": gain_q8,
        "large_scale_gain": strength_q8 / 256, "large_scale_gain_q8": strength_q8,
        "guide_median_dn": guide_median_q8 / 256 if strength_q8 else None,
        "reference_version": "background_soc_q8_v1", "downsample": SCALE,
        "guide_width": small_width, "guide_height": small_height,
        "padding_right": small_width * 8 - width, "padding_bottom": small_height * 8 - height,
        "gaussian_sigma_small": 2.0, "gaussian_kernel_q12": list(GAUSSIAN_Q12),
        "rounding": "nearest, ties away from zero", "border": "edge replicate",
        "interpolation": "center aligned, Q8 bilinear, X then Y",
        "output_min": int(output.min()), "output_max": int(output.max()),
        "output_median": float(np.median(output)),
        "black_percent": float(np.mean(output == 0) * 100),
        "white_percent": float(np.mean(output == 255) * 100),
    }


def background_soc_lut(histogram, image_shape, **parameters):
    """Exact no-spatial background transform from a weighted-output histogram.

    Produces a 256-entry LUT without materializing the weighted image. The
    background gain/percentiles still use weighted gray levels, never RAW DN.
    """
    if parameters.get("background_mode", "classic") != "classic":
        raise ValueError("Adaptive Tail requires the native input image, not an 8-bit histogram.")
    low, high, target, span, maximum, strength = _mapping_parameters(
        parameters['background_low_percentile'], parameters['background_high_percentile'],
        parameters['background_target_gray'], parameters['background_output_span'],
        parameters['background_max_gain'], parameters['large_scale_gain'])
    if _q8(strength):
        raise ValueError("A spatial background transform cannot use a global LUT.")
    hist = np.asarray(histogram, dtype=np.int64)
    if hist.shape != (256,) or np.any(hist < 0) or not hist.sum():
        raise ValueError("Background LUT requires a populated 256-bin histogram.")
    low_q8, median_q8, high_q8, gain_q8 = _histogram_transform(hist, low, high, target, span, maximum)
    lut_q8 = _q8(target) + _round_div((np.arange(256) * 256 - median_q8) * gain_q8, 256)
    lut = np.clip(_round_div(lut_q8, 256), 0, 255).astype(np.uint8)
    mapped_hist = np.zeros(256, dtype=np.int64)
    np.add.at(mapped_hist, lut, hist)
    present = np.flatnonzero(mapped_hist)
    height, width = image_shape
    return lut, {
        'background_low_dn': low_q8 / 256, 'background_median_dn': median_q8 / 256,
        'background_high_dn': high_q8 / 256, 'background_range_dn': (high_q8-low_q8) / 256,
        'background_gain': gain_q8 / 256, 'background_gain_q8': gain_q8,
        'large_scale_gain': 0.0, 'large_scale_gain_q8': 0, 'guide_median_dn': None,
        'reference_version': 'background_soc_q8_v1', 'downsample': SCALE,
        'guide_width': (width+7)//8, 'guide_height': (height+7)//8,
        'padding_right': (-width)%8, 'padding_bottom': (-height)%8,
        'gaussian_sigma_small': 2.0, 'gaussian_kernel_q12': list(GAUSSIAN_Q12),
        'rounding': 'nearest, ties away from zero', 'border': 'edge replicate',
        'interpolation': 'center aligned, Q8 bilinear, X then Y',
        'output_min': int(present[0]), 'output_max': int(present[-1]),
        'output_median': _percentile_q8(mapped_hist,500) / 256,
        'black_percent': float(mapped_hist[0] / hist.sum() * 100),
        'white_percent': float(mapped_hist[255] / hist.sum() * 100),
    }
