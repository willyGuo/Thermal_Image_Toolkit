"""Shared RAW input, bad pixel calculation and report export."""
import json
import shutil

import numpy as np

from thermal_toolkit.algorithms.mapping import raw_to_display_u8
from thermal_toolkit.core.constants import (
    BPR_AVERAGE_FRAME_RANGE, DEFAULT_BPR_BLACKBODY_TEMPERATURES, STATIC_BPR_DEFAULTS,
)
from thermal_toolkit.io.export import save_png, save_rgb_png
from thermal_toolkit.io.raw import load_raw

from .calibration import (
    DPC_MAX_PIXELS, calibrate_bad_pixels, encode_dpc_table, overlap_statistics,
    temporal_statistics,
)
from .calibration_export import save_bad_pixel_workbook, save_static_workbook
from .static_calibration import point_statistics, static_bad_pixels
from .render import draw_bpr_markers


DEFAULT_TEMPERATURE_A, DEFAULT_TEMPERATURE_B = DEFAULT_BPR_BLACKBODY_TEMPERATURES


def run_calibration(path_a, path_b, paths, width, height, raw_max, params, make_output):
    """Calculate the requested detection methods and save the standard artifacts."""
    path_a = str(path_a)
    path_b = str(path_b) if path_b is not None else None

    def loader(path):
        return load_raw(str(path), width, height)

    a, b = loader(path_a), loader(path_b) if path_b is not None else None
    temporal_std = temporal_statistics(paths, loader)[1] if params['netd'] else None
    result = calibrate_bad_pixels(a, b, temporal_std=temporal_std, **params)
    coordinates = result['coordinates']
    table = None
    skip_reason = None
    if len(coordinates) > DPC_MAX_PIXELS:
        skip_reason = (f'{len(coordinates):,} candidates exceed the '
                       f'{DPC_MAX_PIXELS:,}-pixel SIE limit; no truncation.')
    else:
        table = encode_dpc_table(coordinates)
    table_status = ('dpc_table.bin saved' if table is not None else
                    'dpc_table.bin NOT generated: ' + skip_reason)
    out = make_output()
    a.astype('<u2', copy=False).tofile(out / 'temperature_a.raw')
    if b is not None:
        b.astype('<u2', copy=False).tofile(out / 'temperature_b.raw')
    if paths:
        target = out / 'temporal_inputs'
        target.mkdir()
        for i, path in enumerate(paths):
            shutil.copyfile(path, target / f'{i:04d}_{path.name}')
    if table is not None:
        (out / 'dpc_table.bin').write_bytes(table)
    counts = {name: int(mask.sum()) for name, mask in result['masks'].items()}
    overlap_counts = {}
    for x, y in coordinates:
        label = '; '.join(k for k, mask in result['masks'].items() if mask[y, x])
        overlap_counts[label] = overlap_counts.get(label, 0) + 1
    metadata = dict(total_pixels=int(a.size),
                    union_percent=100 * len(coordinates) / a.size,
                    method_percent={k: 100 * v / a.size for k, v in counts.items()},
                    method_combination_counts=overlap_counts,
                    overlap_statistics=overlap_statistics(result['masks']),
                    dpc_table_generated=table is not None,
                    dpc_table_skip_reason=skip_reason, dpc_max_pixels=DPC_MAX_PIXELS,
                    csv_threshold_convention='Compared magnitude > threshold; excess=max(0, magnitude-threshold). Response excess uses percentage points. Disabled methods are N/A. NETD invalid slopes have no numeric excess.',
                    parameters=params, source_a=path_a, source_b=path_b,
                    temporal_sources=[str(p) for p in paths], temporal_count=len(paths),
                    method_counts=counts, union_count=len(coordinates),
                    response_reference_dn=result['response_reference_dn'],
                    response_reference_note='Global response median is used for NETD validity only; Responsivity uses each pixel local 9x9 median, centre excluded, valid border neighbours.',
                    response_window=9,
                    netd_mean_mk=result['netd_mean_mk'], netd_std_mk=result['netd_std_mk'],
                    coordinate_convention='Top-left (0,0); x right, y down; no mirror',
                    dc_neighbours='Valid neighbours, centre excluded; population std',
                    netd_reference='Finite positive-relative-response slopes only; invalid slopes flagged')
    (out / 'calibration_summary.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    save_bad_pixel_workbook(out / 'bad_pixel_coordinates.xlsx', result, params, a, b, metadata)
    summary = ('Methods: ' + str(counts) + '\nUnion: ' + str(len(coordinates)) +
               f' / {a.size} ({100 * len(coordinates) / a.size:.4f}%)' +
               '\nMethod combinations: ' + str(overlap_counts) +
               '\n' + table_status + '\nNETD frames: ' + str(len(paths)) + '\nSee calibration_summary.json for parameters and sources.\n')
    (out / 'calibration_summary.txt').write_text(summary, encoding='utf-8')
    original, marked = _save_previews(out, a, b, raw_max, coordinates)
    return out, original, marked, metadata, summary, table_status


def _save_previews(out, a, b, raw_max, coordinates):
    original = raw_to_display_u8(a, raw_max)
    marked = draw_bpr_markers(raw_to_display_u8(b if b is not None else a, raw_max), coordinates)
    save_png(out / 'preview_original.png', original)
    save_rgb_png(out / 'preview_bad_pixels.png', marked)
    save_rgb_png(out / 'preview_comparison.png',
                 np.concatenate((np.repeat(original[:, :, None], 3, axis=2), marked), axis=1))
    return original, marked


def _point_inputs(paths, width, height, raw_max, *, noise):
    total = np.zeros((height, width), dtype=np.uint32)
    squares = np.zeros_like(total, dtype=np.uint64) if noise else None
    for i, path in enumerate(paths):
        frame = load_raw(str(path), width, height)
        if frame.max() > raw_max:
            raise ValueError(f"RAW exceeds the selected bit depth: {path}")
        if i == 0:
            first = frame
        total += frame
        if noise:
            squares += np.square(frame, dtype=np.uint64)
    mean, std = point_statistics(total, squares, len(paths))
    return first, mean, std


def run_static_calibration(low_files, high_files, width, height, raw_max, params, make_output):
    """Use every frame. Only the static union is eligible for DPC export."""
    minimum, maximum = BPR_AVERAGE_FRAME_RANGE
    if len(low_files) != len(high_files) or not minimum <= len(low_files) <= maximum:
        raise ValueError(f"Select equal Low and High sets of {minimum} to {maximum} RAW frames per point.")
    params = {**STATIC_BPR_DEFAULTS, "temperature_a": DEFAULT_TEMPERATURE_A,
              "temperature_b": DEFAULT_TEMPERATURE_B, **params}
    low_first, low, std = _point_inputs(low_files, width, height, raw_max, noise=True)
    high_first, high, _ = _point_inputs(high_files, width, height, raw_max, noise=False)
    result = static_bad_pixels(low, high, std, params, raw_max=raw_max)
    mask = result["mask"]
    yy, xx = np.where(mask)
    coordinates = list(zip(xx.tolist(), yy.tolist()))
    count = len(coordinates)
    counts = {name: int(hits.sum()) for name, hits in result["masks"].items()}

    # Match the original terminal workflow for comparison only. A bad first
    # frame must not override the classification made from both full sequences.
    comparison = legacy = None
    keys = ("temperature_a", "temperature_b", "dc_sigma", "response_percent", "netd_sigma", "window")
    legacy_params = {k: params[k] for k in keys if k in params}
    try:
        legacy = calibrate_bad_pixels(low_first, high_first, temporal_std=std, netd=True, **legacy_params)
    except ValueError as exc:
        comparison = {"error": str(exc)}
    else:
        old = np.logical_or.reduce(list(legacy["masks"].values()))
        comparison = dict(method_counts={k: int(v.sum()) for k, v in legacy["masks"].items()},
                          union_count=int(old.sum()), common=int((mask & old).sum()),
                          static_only=int((mask & ~old).sum()), legacy_only=int((old & ~mask).sum()),
                          netd_mean_mk=legacy["netd_mean_mk"], netd_std_mk=legacy["netd_std_mk"])

    out = make_output()
    skip = None
    if count > DPC_MAX_PIXELS:
        skip = f"{count:,} points exceed the {DPC_MAX_PIXELS:,}-pixel DPC limit. No table was written."
    else:
        (out / "dpc_table.bin").write_bytes(encode_dpc_table(coordinates))
    table_status = "dpc_table.bin saved" if not skip else "dpc_table.bin NOT generated: " + skip
    # Keep the two mean RAW files compatible with the viewer. Neither is used to derive the mask.
    a, b = (np.floor(image + .5).astype("<u2") for image in (low, high))
    a.tofile(out / "temperature_a.raw")
    b.tofile(out / "temperature_b.raw")
    metadata = dict(
        method="static", parameters=dict(params, average_frames=len(low_files)),
        total_pixels=mask.size, union_count=count, union_percent=100 * count / mask.size,
        method_counts=counts, method_percent={k: 100 * v / mask.size for k, v in counts.items()},
        dpc_table_generated=not skip, dpc_table_skip_reason=skip, dpc_max_pixels=DPC_MAX_PIXELS,
        source_a=str(low_files[0]), source_b=str(high_files[0]), temporal_count=len(low_files),
        temporal_sources=list(map(str, low_files)), high_sources=list(map(str, high_files)),
        input_note="Float64 Low and High means. Exported UINT16 mean RAW files are rounded half up.",
        coordinate_convention="Top-left (0,0), x right, y down, no mirror",
        response_reference_dn=result["response_reference_dn"], median_std_dn=result["median_std_dn"],
        noise_limit_dn=result["noise_limit_dn"], dead_dn=result["dead_dn"], saturated_dn=result["saturated_dn"],
        response_reference_note="Mean of same-polarity nonzero High - Low outside rail and noise masks.",
        legacy_comparison=comparison,
    )
    summary = (f"Static BPR, {len(low_files)} frames per point\n{counts}\n"
               f"Union {count:,} / {mask.size:,} ({metadata['union_percent']:.4f}%)\n"
               f"Global response {result['response_reference_dn']:.6f} DN\n"
               f"Low noise threshold {result['noise_limit_dn']:.6f} DN\n{table_status}\n"
               f"Previous method (comparison only) {comparison}\n")
    (out / "calibration_summary.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    (out / "calibration_summary.txt").write_text(summary, encoding="utf-8")
    save_static_workbook(out / "bad_pixel_coordinates.xlsx", result, low, high, std, metadata, legacy)
    original, marked = _save_previews(out, a, b, raw_max, coordinates)
    return out, original, marked, metadata, summary, table_status
