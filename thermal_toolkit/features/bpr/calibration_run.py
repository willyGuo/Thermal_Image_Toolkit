"""Shared RAW input, bad pixel calculation and report export."""
import json
import shutil

import numpy as np

from thermal_toolkit.algorithms.mapping import raw_to_display_u8
from thermal_toolkit.core.constants import DEFAULT_BPR_BLACKBODY_TEMPERATURES
from thermal_toolkit.io.export import save_png, save_rgb_png
from thermal_toolkit.io.raw import load_raw

from .calibration import (
    DPC_MAX_PIXELS, calibrate_bad_pixels, encode_dpc_table, overlap_statistics,
    temporal_statistics,
)
from .calibration_export import save_bad_pixel_workbook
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
    original = raw_to_display_u8(a, raw_max)
    marked = draw_bpr_markers(raw_to_display_u8(b if b is not None else a, raw_max), coordinates)
    save_png(out / 'preview_original.png', original)
    save_rgb_png(out / 'preview_bad_pixels.png', marked)
    comparison = np.concatenate(
        (np.repeat(original[:, :, None], 3, axis=2), marked),
        axis=1,
    )
    save_rgb_png(out / 'preview_comparison.png', comparison)
    return out, original, marked, metadata, summary, table_status
