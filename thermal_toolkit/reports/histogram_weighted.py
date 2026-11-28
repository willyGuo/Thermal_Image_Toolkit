"""reports / histogram_weighted."""

import csv
import numpy as np
from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8
from thermal_toolkit.algorithms.weighted_grid import weighted_tiles
from thermal_toolkit.algorithms.weighted_single_scale import brightness_curve_gray, SIMPLE_WEIGHTED_OPTIONS


def _interval_rows(image, input_max, parameters, linear_range=None):
    """Export all native-DN intervals only when explicitly saving results.

    Original means no clipping or bright weighting. Before-bright includes
    clipping/redistribution. Ratios are normalized independently (sum = 1).
    Original intervals outside the populated range have zero allocation;
    redistribution fills originally populated bins only.
    dn_start_percentile is 100 * count(input <= dn_start) / pixel_count,
    measured on the original input before clipping or weighting.
    bright_threshold_dn is recalculated from the histogram after clipping/redistribution.
    Weight ratios/output spans describe the weighted component before gain limiting.
    LUT columns include the selected blend and compare output before/after Gain Limit.
    limited_output_span_before_rounding retains fractional gain-limited spans.
    """
    data = {}
    histogram_weighted_mapping_native_u8(
        image, input_max,
        parameters["histogram_weighted_clip"],
        parameters["histogram_weighted_redistribute"],
        parameters["histogram_weighted_bright_weight"],
        parameters["histogram_weighted_bright_percentile"],
        interval_data=data,
        gain_limit=parameters.get("histogram_weighted_gain_limit", 0),
        linear_blend=parameters.get("histogram_weighted_linear_blend", False),
        linear_percent=parameters.get("histogram_weighted_linear_percent", 30.0),
        linear_range=linear_range,
        balanced_background=parameters.get('histogram_weighted_balanced_background', False),
        histogram_bins=parameters.get('histogram_weighted_bins', 0),
    )
    weights = [data[key] for key in (
        "original_weights", "before_bright_weights", "adjusted_weights"
    )]
    ratios = [w / w.sum() if w.sum() > 0 else np.zeros_like(w) for w in weights]
    source = np.clip(image, 0, input_max).astype(np.int64).reshape(-1)
    histogram = np.bincount(source, minlength=int(input_max) + 1)
    percentiles = (
        np.cumsum(histogram, dtype=np.int64) * (100.0 / source.size)
        if source.size else np.zeros(int(input_max) + 1, dtype=np.float64)
    )
    for i in range(int(input_max)):
        multiplier = data["bright_weight"] if i + 0.5 >= data["bright_threshold_dn"] else 1.0
        if data["histogram_bin_width_dn"] > 1:
            # Group weights are projected onto native-DN intervals for this CSV.
            multiplier = ""
        before_start, before_end = (int(v) for v in data["before_gain_lut"][i:i + 2])
        final_start, final_end = (int(v) for v in data["final_lut"][i:i + 2])
        row = [
            i, i + 1, float(percentiles[i]),
            data["bright_percentile"], data["bright_threshold_dn"],
            multiplier, *(float(w[i]) for w in weights),
            *(float(r[i]) for r in ratios),
            float(ratios[0][i] * 255), float(ratios[2][i] * 255),
            parameters.get("histogram_weighted_gain_limit", 0),
            before_start, before_end, before_end - before_start,
            final_start, final_end, final_end - final_start,
            round(float(data["limited_lut_float"][i + 1] - data["limited_lut_float"][i]), 1),
            data['linear_blend_enabled'], data['linear_percent'], data['linear_min_dn'], data['linear_max_dn'],
            int(data['weighted_lut'][i]), int(data['weighted_lut'][i+1]),
            float(data['scene_linear_lut'][i]) if data['scene_linear_lut'] is not None else '',
            float(data['scene_linear_lut'][i+1]) if data['scene_linear_lut'] is not None else '',
            bool(data.get('balanced_background_enabled', False)),
            data.get('weighted_component_scope', 'full_image'),
            data.get('background_target_gray', ''), data.get('background_gain_gray_per_dn', ''),
            data.get('hot_knee_dn', ''), data.get('hot_knee_gray', ''),
            data.get('hot_tail_active', ''),
            data.get('balanced_profile', ''), data.get('background_estimation', ''),
            data.get('background_center_dn', ''), data.get('global_median_dn', ''),
            data.get('background_group_split_dn', ''), data.get('background_group_fraction', ''),
            data.get('background_shadow_floor_gray', ''),
        ]
        if parameters.get("histogram_weighted_bins", 0):
            row.extend([data["histogram_bins"], data["histogram_bin_width_dn"]])
        simple_mode = parameters.get('histogram_weighted_simple_mode', 'off')
        if simple_mode != 'off':
            brightness = np.floor(brightness_curve_gray([final_start, final_end]) + .5).astype(int)
            row.extend([simple_mode, 'weighted_before_brightness_and_local_contrast',
                        int(brightness[0]), int(brightness[1]), False])
        yield row


def save_histogram_weighted_intervals(path, image, input_max, parameters):
    """Save global intervals or per-tile intervals before spatial interpolation."""
    grid = parameters.get("histogram_weighted_grid", 1)
    simple_mode = parameters.get('histogram_weighted_simple_mode', 'off')
    if simple_mode not in {key for _, key in SIMPLE_WEIGHTED_OPTIONS}:
        raise ValueError(f"Unsupported Weighted brightness/local contrast mode: {simple_mode}")
    if simple_mode != 'off':
        if parameters.get('histogram_weighted_balanced_background', False):
            raise ValueError("Brightness + Local Contrast cannot be combined with Balanced Background.")
        grid = 1
    if parameters.get('histogram_weighted_balanced_background', False):
        grid = 1
    scene = np.clip(image, 0, input_max)
    linear_range = (int(scene.min()), int(scene.max())) if scene.size else None
    with open(path, "w", newline="", encoding="utf-8-sig") as destination:
        writer = csv.writer(destination)
        prefix = ["tile_y", "tile_x"] if grid > 1 else []
        columns = prefix + [
            "dn_start", "dn_end", "dn_start_percentile", "bright_percentile", "bright_threshold_dn",
            "bright_multiplier", "original_weight", "before_bright_weight",
            "adjusted_weight", "original_ratio", "before_bright_ratio",
            "adjusted_ratio", "original_output_span", "adjusted_output_span",
            "gain_limit_gray_per_dn", "before_gain_output_start", "before_gain_output_end",
            "before_gain_output_span", "final_output_start", "final_output_end", "final_output_span",
            "limited_output_span_before_rounding",
            "linear_blend_enabled", "linear_percent", "linear_min_dn", "linear_max_dn",
            "weighted_output_start", "weighted_output_end", "linear_output_start", "linear_output_end",
            "balanced_background_enabled", "weighted_component_scope",
            "background_target_gray", "background_gain_gray_per_dn", "hot_knee_dn", "hot_knee_gray",
            "hot_tail_active",
            "balanced_profile", "background_estimation", "background_center_dn", "global_median_dn",
            "background_group_split_dn", "background_group_fraction", "background_shadow_floor_gray",
        ]
        if parameters.get("histogram_weighted_bins", 0):
            columns += ["histogram_bins", "histogram_bin_width_dn"]
        if simple_mode != 'off':
            columns += ['simple_mode', 'lut_columns_scope', 'brightness_output_start',
                        'brightness_output_end', 'spatial_correction_included']
        writer.writerow(columns)
        for ty, tx, tile in weighted_tiles(image, grid):
            for row in _interval_rows(tile, input_max, parameters, linear_range):
                writer.writerow(([ty, tx] if grid > 1 else []) + row)
