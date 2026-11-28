"""Liang et al. (2012), ADPHE, doi:10.1016/j.infrared.2012.03.004.

Equations (1), (4), (7), (14)-(16); search complete windows in the
nonzero histogram, retaining ties as specified by equation (4).
Keep rational thresholds until the CDF floor. M is the configured input
level count, including when the preceding RAW Right Shift is enabled.
The paper reconstructs native levels. For the toolkit's 8-bit contract,
clip native M to M-1 and quantize by floor(256 * native / M).
The paper does not define empty peak sets: use the global histogram peak
for short/monotonic histograms and report this fallback explicitly.
"""

import numpy as np


def weighted_plateau_u8(image, input_max, plateau_window=5, interval_data=None):
    image = np.asarray(image)
    if image.ndim != 2 or not image.size:
        raise ValueError("ADPHE requires a non-empty 2D image.")
    if int(input_max) != input_max or not 1 <= input_max <= 65535:
        raise ValueError("Input maximum must be an integer from 1 to 65535.")
    if (int(plateau_window) != plateau_window or not 3 <= plateau_window <= 101
            or int(plateau_window) % 2 != 1):
        raise ValueError("ADPHE peak window must be an odd integer from 3 to 101.")
    if not np.issubdtype(image.dtype, np.number) or not np.all(np.isfinite(image)):
        raise ValueError("ADPHE requires finite numeric DN values.")
    input_max, window = int(input_max), int(plateau_window)
    levels = input_max + 1
    source = np.clip(image, 0, input_max).astype(np.int64)
    original = np.bincount(source.ravel(), minlength=levels)
    populated = original > 0
    nonzero = original[populated]
    peaks = np.empty(0, dtype=np.int64)
    if nonzero.size >= window:
        windows = np.lib.stride_tricks.sliding_window_view(nonzero, window)
        centers = windows[:, window // 2]
        peaks = centers[centers == windows.max(axis=1)]
    fallback = not peaks.size
    if fallback:
        peaks = np.array([nonzero.max()], dtype=np.int64)

    # Common denominator P*M preserves both thresholds exactly, without
    # rounding the peak average or lower floor to integer pixel counts.
    peak_sum, peak_count = int(peaks.sum()), int(peaks.size)
    denominator = peak_count * levels
    upper_scaled = peak_sum * levels
    lower_scaled = min(source.size * peak_count, peak_sum * int(nonzero.size))
    # Bound every subsequent product. Very large inputs use Python integers.
    bound = max(source.size * denominator, upper_scaled * int(nonzero.size)) * levels
    dtype = np.int64 if bound <= np.iinfo(np.int64).max else object
    scaled_original = original.astype(dtype) * denominator
    scaled = np.where(populated, np.maximum(lower_scaled, np.minimum(scaled_original, upper_scaled)), 0)
    cumulative = np.cumsum(scaled, dtype=dtype)
    total = int(cumulative[-1])
    # Inclusive CDF; do not subtract the first populated CDF value.
    native_lut = np.minimum(cumulative * levels // total, input_max).astype(np.int64)
    lut = np.minimum(native_lut * 256 // levels, 255).astype(np.uint8)
    processed = np.asarray(scaled, dtype=np.float64) / denominator
    mapped = np.ascontiguousarray(lut[source])
    info = dict(
        algorithm="ADPHE_2012", reference_doi="10.1016/j.infrared.2012.03.004",
        plateau_window=window, input_levels=levels,
        mapping_first_dn=int(source.min()), mapping_last_dn=int(source.max()),
        unique_levels=int(nonzero.size), local_peak_count=0 if fallback else peak_count,
        peak_fallback="global_peak" if fallback else "none",
        upper_plateau_count=upper_scaled / denominator,
        lower_plateau_count=lower_scaled / denominator,
        processed_histogram_total=total / denominator,
        clipped_histogram_count=float(np.maximum(original - processed, 0).sum()),
        floor_added_histogram_count=float(np.maximum(processed - original, 0).sum()),
        cdf_mapping="floor(M * inclusive_CDF); clip to M-1",
        output_quantization="floor(256 * native_output / M); clip to 255",
        output_min=int(mapped.min()), output_max=int(mapped.max()),
        constant_input_range=nonzero.size == 1,
    )
    if interval_data is not None:
        interval_data.clear()
        interval_data.update(histogram=original, processed_histogram=processed,
                             cumulative_histogram=np.asarray(cumulative, dtype=np.float64) / denominator,
                             cdf=np.asarray(cumulative, dtype=np.float64) / total,
                             native_lut=native_lut, lut=lut)
    return mapped, info
