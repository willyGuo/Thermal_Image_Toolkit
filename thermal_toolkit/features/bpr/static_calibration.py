"""Static two-temperature mask shared by the NT533 BPR and NUC workflows."""

import numpy as np

from thermal_toolkit.core.constants import STATIC_BPR_DEFAULTS


def point_statistics(total, squares, count):
    """The sums are exact through 64 UINT16 frames. Round only when exporting RAW."""
    mean = total.astype(np.float64) / count
    if squares is None:
        return mean, None
    variance_n2 = squares * count - np.square(total, dtype=np.uint64)
    return mean, np.sqrt(variance_n2) / count


def static_bad_pixels(low, high, low_std, params, *, raw_max=4095):
    """Use unrounded means and a signed global response, never quantized Q7 gain."""
    a = np.asarray(low, dtype=np.float64)
    b = np.asarray(high, dtype=np.float64)
    if a.ndim != 2 or not a.size or a.shape != b.shape:
        raise ValueError("Low and High must be non-empty images of the same size.")
    if any(not np.isfinite(x).all() or x.min() < 0 or x.max() > raw_max for x in (a, b)):
        raise ValueError("Use unscaled RAW matching the selected sensor bit depth.")
    settings = {**STATIC_BPR_DEFAULTS, **params}
    dead, saturated = settings["dead_dn"], settings["saturated_dn"]
    lower, upper = settings["response_low_percent"], settings["response_high_percent"]
    factor = settings["noise_factor"]
    if not (0 <= dead < saturated <= 4095 and 0 < lower <= 100 <= upper
            and np.isfinite(upper) and np.isfinite(factor) and factor > 0):
        raise ValueError("Invalid static BPR thresholds.")
    # Settings are in RAW12 DN. Scale the distance from each rail for other bit depths.
    scale = (raw_max + 1) / 4096
    floor = dead * scale
    ceiling = raw_max - (4095 - saturated) * scale
    rails = (a <= floor) | (b >= ceiling)
    noise = np.zeros_like(rails)
    median_std = noise_limit = None
    if low_std is not None:
        low_std = np.asarray(low_std, dtype=np.float64)
        if low_std.shape != a.shape or not np.isfinite(low_std).all() or np.any(low_std < 0):
            raise ValueError("Invalid Low temporal standard deviation.")
        median_std = float(np.median(low_std))
        noise_limit = factor * median_std
        noise = low_std > noise_limit

    delta = b - a
    usable = ~(rails | noise)
    if not usable.any():
        raise ValueError("No usable pixels after dead, saturated and noise checks.")
    polarity = np.sign(np.median(delta[usable]))
    if not polarity:
        raise ValueError("Median response is zero. Check both blackbody captures.")
    # Reject zero and reversed slopes before estimating the common response.
    usable &= delta * polarity > 0
    reference = float(np.mean(delta[usable]))
    ratio = delta / reference
    response = (ratio < lower / 100) | (ratio > upper / 100)
    masks = {"Dead / Saturated": rails, "Responsivity": response, "Temporal Noise": noise}
    mask = rails | response | noise
    if mask.all():
        raise ValueError("No usable pixels remain after static BPR detection.")
    return dict(mask=mask, masks=masks, response_dn=delta, response_ratio=ratio,
                response_reference_dn=reference, median_std_dn=median_std,
                noise_limit_dn=noise_limit, dead_dn=floor, saturated_dn=ceiling)
