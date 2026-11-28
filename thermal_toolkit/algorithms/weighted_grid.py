"""Local histogram-weighted LUTs interpolated at tile centers."""

import numpy as np
from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8


def weighted_tiles(image, grid):
    if image.ndim != 2 or not image.size:
        raise ValueError("Weighted mapping requires a non-empty 2D image.")
    if int(grid) != grid or not 1 <= grid <= 64:
        raise ValueError("Weighted mapping grid must be an integer from 1 to 64.")
    grid = int(grid)
    height, width = image.shape
    th, tw = (height + grid - 1) // grid, (width + grid - 1) // grid
    padded = np.pad(image, ((0, th * grid - height), (0, tw * grid - width)), mode="edge")
    for ty in range(grid):
        for tx in range(grid):
            yield ty, tx, padded[ty * th:(ty + 1) * th, tx * tw:(tx + 1) * tw]


def histogram_weighted_grid_u8(image, input_max, clip_limit=2.0, redistribute=True,
                               bright_weight=1.0, bright_percentile=80.0, grid=1,
                               gain_limit=0, linear_blend=False, linear_percent=30.0,
                               balanced_background=False, simple_mode="off", stage_data=None,
                               histogram_bins=0):
    # Keep the original global path bit-exact, including constant images.
    if int(grid) != grid or not 1 <= grid <= 64:
        raise ValueError("Weighted mapping grid must be an integer from 1 to 64.")
    tiles = weighted_tiles(image, grid)
    if simple_mode != 'off':
        if balanced_background:
            raise ValueError("Brightness + Local Contrast cannot be combined with Balanced Background.")
        from thermal_toolkit.algorithms.weighted_single_scale import finish_weighted_simple
        next(tiles)
        source = np.clip(image, 0, input_max).astype(np.int64)
        data = {}
        _, info = histogram_weighted_mapping_native_u8(
            source, input_max, clip_limit, redistribute, bright_weight, bright_percentile,
            lut_data=data, gain_limit=gain_limit, linear_blend=linear_blend,
            linear_percent=linear_percent, histogram_bins=histogram_bins)
        native_histogram = data['histogram']
        if simple_mode != 'brightness' and info['histogram_bin_width_dn'] > 1:
            # The spatial filter's P1/P99 stay in native DN regardless of LUT resolution.
            native_histogram = np.bincount(source.ravel(), minlength=int(input_max) + 1)
        mapped, simple_info = finish_weighted_simple(source, data['lut'], native_histogram,
                                                     simple_mode, stage_data)
        return mapped, dict(info, **simple_info, grid=1, requested_grid=int(grid), interpolation='none')
    if balanced_background:
        next(tiles)
        output, info = histogram_weighted_mapping_native_u8(
            image, input_max, clip_limit, redistribute, bright_weight, bright_percentile,
            gain_limit=gain_limit, linear_blend=linear_blend, linear_percent=linear_percent,
            balanced_background=True, histogram_bins=histogram_bins)
        return output, dict(info, grid=1, requested_grid=int(grid), interpolation='none')
    scene = np.clip(image, 0, input_max) if linear_blend else None
    linear_range = (int(scene.min()), int(scene.max())) if scene is not None and scene.size else None
    if grid == 1:
        next(tiles)  # Validate dimensions and grid even on the global path.
        output, info = histogram_weighted_mapping_native_u8(
            image, input_max, clip_limit, redistribute, bright_weight, bright_percentile,
            gain_limit=gain_limit, linear_blend=linear_blend,
            linear_percent=linear_percent, linear_range=linear_range,
            histogram_bins=histogram_bins)
        return output, dict(info, grid=1, interpolation="none")
    grid = int(grid)
    source = np.clip(image, 0, input_max).astype(np.int64)
    height, width = source.shape
    th, tw = (height + grid - 1) // grid, (width + grid - 1) // grid
    luts = np.empty((grid, grid, int(input_max) + 1), dtype=np.uint8)
    records = []
    for ty, tx, tile in tiles:
        data = {}
        _, info = histogram_weighted_mapping_native_u8(
            tile, input_max, clip_limit, redistribute, bright_weight, bright_percentile,
            lut_data=data, gain_limit=gain_limit, linear_blend=linear_blend,
            linear_percent=linear_percent, linear_range=linear_range,
            histogram_bins=histogram_bins)
        luts[ty, tx] = data["lut"]
        records.append(dict(info, tile_y=ty, tile_x=tx))

    def neighbors(length, tile_size):
        coordinate = (np.arange(length, dtype=np.float64) + 0.5) / tile_size - 0.5
        lower = np.floor(coordinate).astype(np.int32)
        return np.clip(lower, 0, grid - 1), np.clip(lower + 1, 0, grid - 1), coordinate - lower

    x0, x1, wx = neighbors(width, tw)
    y0, y1, wy = neighbors(height, th)
    output = np.empty(source.shape, dtype=np.uint8)
    for y, row in enumerate(source):
        a = luts[y0[y], x0, row].astype(np.float64)
        b = luts[y0[y], x1, row].astype(np.float64)
        c = luts[y1[y], x0, row].astype(np.float64)
        d = luts[y1[y], x1, row].astype(np.float64)
        top, bottom = a + (b - a) * wx, c + (d - c) * wx
        output[y] = np.clip(np.rint(top + (bottom - top) * wy[y]), 0, 255).astype(np.uint8)
    return output, {
        "grid": grid, "interpolation": "bilinear", "padding": "edge",
        "tile_width": tw, "tile_height": th,
        "padding_right": tw * grid - width, "padding_bottom": th * grid - height,
        "bright_threshold_scope": "per_tile", "tiles": records,
        "histogram_bins": records[0]["histogram_bins"],
        "histogram_bin_width_dn": records[0]["histogram_bin_width_dn"],
        "gain_limit": records[0]["gain_limit"], "gain_anchor_scope": "per_tile",
        "linear_blend_enabled": bool(linear_blend), "linear_percent": float(linear_percent),
        "linear_min_dn": linear_range[0] if linear_range else None,
        "linear_max_dn": linear_range[1] if linear_range else None,
        "linear_range_scope": "full_image",
    }
