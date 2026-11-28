"""Readable, grouped presentation of the calculated Weighted mapping values."""

from html import escape
from thermal_toolkit.algorithms.weighted_aci import selected_ratio_description, weighted_aci_statistics


def weighted_mapping_details_html(source_info, calculated, parameters):
    def heading(title):
        return f'<p style="margin-top:14px; margin-bottom:5px; color:#79c7ff;"><b>{title}</b></p>'

    def line(label, value):
        return f'<p style="margin-top:2px; margin-bottom:3px;"><b>{escape(label)}:</b> {escape(str(value))}</p>'

    parts = ['<html><body>']
    bin_summary = f"{calculated['histogram_bins']:,} bins, {calculated['histogram_bin_width_dn']} DN/bin"
    if calculated.get('balanced_background_enabled'):
        hot = calculated.get('hot_mapping_info')
        parts += [heading('Balanced Background（平衡背景）'),
                  line('Actual output', f"{calculated['output_min']}..{calculated['output_max']} (8-bit)"),
                  line('Weighted histogram', bin_summary),
                  line('Grid', f"Global LUT; selected Grid {calculated.get('requested_grid', 1)} retained while bypassed"),
                  heading('Background'),
                  line('Profile', calculated['balanced_profile']),
                  line('Center', f"{calculated['background_center_dn']:.3f} input DN"),
                  line('Estimation', calculated['background_estimation']),
                  line('Global median', f"{calculated['global_median_dn']:.3f} input DN (diagnostic only when a cool group is found)"),
                  line('Low-temperature group', f"{100*calculated['background_group_fraction']:.3f}% of pixels; split={calculated['background_group_split_dn']} DN"),
                  line('Shadow protection', f"Smooth compression toward {calculated['background_shadow_floor_gray']:g} Gray; no hard black clipping"),
                  line('Target brightness', f"{calculated['background_target_gray']:.3f} Gray; maximum darkening 20 Gray"),
                  line('Background contrast', f"{calculated['background_gain_gray_per_dn']:g} Gray/input DN"),
                  heading('Hot region'),
                  line('Tail active', calculated['hot_tail_active']),
                  line('Tail fraction', f"{100*calculated['hot_fraction']:.3f}% above {calculated['hot_detection_dn']:.3f} DN"),
                  line('Knee anchor', f"{calculated['hot_knee_dn']} DN -> {calculated['hot_knee_gray']:.3f} Gray"),
                  line('Hot histogram', f"Clip {hot['clip_count_per_bin']} px/bin; Bright P{hot['bright_percentile']:g}={hot['bright_threshold_dn']:.3f} DN; Weight={hot['bright_weight']:g}" if hot else 'Not applied; no qualifying hot tail'),
                  line('Gain Limit', f"{calculated['gain_limit']:g} Gray/input DN" if calculated['gain_limit'] else 'Off'),
                  line('Processing order', 'Low-temperature group; protected shadows; hot Clip/Redistribution and Bright Weight; anchored composite LUT; slope limit without global compensation; round to 8-bit'),
                  line('Linear Mixing', 'Bypassed; selected value retained'),
                  line('Input domain', f"0..{source_info['value_max']}; DN thresholds are not temperatures"),
                  line('Additional processing', 'No DDE or temporal smoothing added by this switch'),
                  '</body></html>']
        return ''.join(parts)
    parts += [heading('1. Input / Output'),
              line('Input', f"{source_info['bit_depth']}-bit {source_info['value_name']}, 0..{source_info['value_max']}"),
              line('Actual output', f"{calculated['output_min']}..{calculated['output_max']} (8-bit)"),
              line('Weighted histogram', bin_summary),
              line('Grid', f"{calculated['grid']} x {calculated['grid']}")]
    sample = calculated
    if calculated['grid'] > 1:
        tiles = calculated['tiles']
        automatic = [tile for tile in tiles if 'aci_ratio' in tile]
        sample = min(automatic, key=lambda tile: tile['clip_count_per_bin']) if automatic else tiles[0]
        caps = [tile['clip_count_per_bin'] for tile in tiles if tile['clip_count_per_bin'] is not None]
        parts.append(line('Clip across tiles', f'{min(caps)}..{max(caps)} px/bin' if caps else 'Off'))
        parts.append(line('Details below', f"Tile ({sample['tile_y']}, {sample['tile_x']}); smallest automatic Clip" if automatic else 'First tile'))

    if 'aci_ratio' in sample:
        settings = sample['aci_settings']
        parts.append(heading('2. ACI Conditions'))
        if settings.get('parameter_mode', 'dual') == 'single':
            parts += [line('P99 - P1', f"{sample['aci_range']:.4f}"),
                      line('Mean', f"{sample['aci_mean']:.4f}"),
                      line('Zero mean', 'Uses 0 for (P99-P1) / mean')]
        for name, label in weighted_aci_statistics(sample):
            value, low, high = sample['aci_' + name], settings[name + '_thl'], settings[name + '_thh']
            condition = 'Low (<= THL)' if value <= low else 'High (>= THH)' if value >= high else 'Middle (THL < value < THH)'
            parts += [line(label, f'{value:.4f} — {condition}'),
                      line('Thresholds', f'THL={low:g}, THH={high:g}'),
                      line('Normalized ratio', f"clamp(({value:.4f} - {low:g}) / ({high:g} - {low:g}), 0, 1) = {sample['aci_' + name + '_ratio']:.4f}")]
        parts.append(heading('3. Automatic Clip Calculation'))
        ratio = sample['aci_ratio']
        branch = 'Low: Clip minimum' if ratio == 0 else 'High: Clip max' if ratio == 1 else 'Middle: linear Clip'
        operation, expression, driver = selected_ratio_description(sample)
        parts += [line('Ratio combination', operation),
                  line('Selected ratio', f"{expression} = {ratio:.4f}"),
                  line('Controlling condition', f'{driver}; {branch}'),
                  line('Clip max', f"2 x {sample['aci_pixel_count']:,} pixels / {sample['unique_levels']} UniqueLevels = {sample['aci_clip_max']:.3f} px/bin"),
                  line('Clip formula', f"{sample['aci_clip_min']:g} + {ratio:.4f} x ({sample['aci_clip_max']:.3f} - {sample['aci_clip_min']:g}) = {sample['aci_clip_count']:.3f}")]
    else:
        parts += [heading('2. Manual Clip'), line('Clip setting', parameters['histogram_weighted_clip'])]
    cap = sample['clip_count_per_bin']
    parts.append('<p style="margin-top:8px; margin-bottom:8px; color:#ffd479; font-size:18px;"><b>'
                 + escape(f'Actual Clip: {cap} px/bin (rounded)' if cap is not None else 'Actual Clip: Off') + '</b></p>')
    parts.append(heading('4. Mapping Settings'))
    parts += [line('Redistribution', 'On - originally populated levels only' if parameters['histogram_weighted_redistribute'] else 'Off'),
              line('Bright Weight', f"{parameters['histogram_weighted_bright_weight']:g}; threshold after Clip/Redistribution: P{parameters['histogram_weighted_bright_percentile']:g}"),
              line('LUT Gain Limit', f"{sample['gain_limit']:g} Gray/DN" if sample['gain_limit'] else 'Off')]
    parts.append(line('Processing order', 'Bright Weight, selected mapping blend, then Gain Limit; preserve lower-median brightness without rescaling after limiting.'))
    if sample.get('linear_blend_enabled', False):
        parts += [line('Scene Min/Max Linear Mixing',
                       f"{sample['linear_percent']:g}% linear + {100-sample['linear_percent']:g}% weighted"),
                  line('Linear input range', f"{sample['linear_min_dn']}..{sample['linear_max_dn']} DN (full image, shared by tiles)"),
                  line('Linear gain', f"{sample['linear_gain_gray_per_dn']:.6g} Gray/DN before Gain Limit; constant scene uses 128")]
        if 'aci_ratio' in sample:
            parts.append(line('Automatic mode', 'ACI still controls Clip; explicit Linear Percent replaces ACI mapping blending.'))
    elif 'aci_ratio' in sample:
        parts.append(line('Automatic mode', 'Manual Clip overridden. Ratio 0 = fixed-domain linear; ratio 1 = Weighted mapping; intermediate ratios blend both before Gain Limit.'))
        parts.append(line('Mapping blend', f"{1-sample['aci_ratio']:.4f} x linear + {sample['aci_ratio']:.4f} x weighted"))
    if sample.get('single_bin_linear_fallback'):
        parts.append(line('One occupied bin', "Linear fallback over the source DN range"))
    parts += [heading('5. Histogram Statistics'),
              line('Occupied histogram bins', sample['unique_levels']),
              line('Hmax / Havg', f"{sample['histogram_peak_count']:,} / {sample['histogram_average_count']:.3f}"),
              line('PeakRatio', f"{sample['peak_ratio']:.3f}"), '</body></html>']
    if calculated.get('simple_mode'):
        parts.insert(-1, heading('6. Brightness + Local Contrast'))
        parts.insert(-1, line('Mode', calculated['simple_mode']))
        parts.insert(-1, line('Brightness', 'Weighted output 0..255 -> 5..211, then Medium shadow/midtone curve'))
        parts.insert(-1, line('Scope', 'Global Weighted LUT; selected Grid retained while bypassed. LUT/interval values above are BEFORE brightness/local correction.'))
        if calculated['simple_mode'] != 'brightness':
            parts.insert(-1, line('One guided residual',
                f"radius 24 px; epsilon {calculated['simple_epsilon_dn']:.3f} input DN; "
                f"gain {calculated['simple_gain_gray_per_dn']:.6g} Gray/input DN; "
                f"limit +/-{calculated['simple_limit_gray']:g} Gray; final clip 3..246"))
        parts.insert(-1, line('Gain Limit', 'Applies to Weighted LUT before this processing; does not bound the added local contrast.'))
    return ''.join(parts)
