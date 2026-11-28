"""Global background/hot-tail LUT with low-temperature group and shadow protection.

No object recognition, spatial enhancement or temporal state. All DN thresholds
are in the supplied input domain (native DN for Tone Mapping, gray for Enhancement).
"""
import numpy as np


BALANCED_BACKGROUND_TOOLTIP = (
    "平衡背景：從低溫分布群估計背景，避免高溫占大部分畫面時背景被壓黑；"
    "暗部平滑壓縮並保留至少 16 Gray。有高溫區時背景中心最多降低 20 Gray；"
    "高溫段獨立 Weighted Mapping，不包含 DDE。使用全圖 LUT，暫停 Grid 與 Linear Mixing，"
    "關閉後恢復原設定。Clip／Redistribution／Bright Weight 用於高溫段，Gain Limit 限制最終斜率。"
    "判斷使用目前輸入 DN（RAW Tone Mapping）或灰階（8-bit Enhancement），不是溫度或物件辨識。"
)


def _background_group(histogram):
    """Prefer a separated cool group, independent of the hot majority.

    Require >=0.3% (and >=2 samples) in both groups and mean separation >=70
    input DN. A >=12-DN empty gap is strongest evidence; otherwise use Otsu's
    histogram split with >=85% explained variance. Ambiguous histograms fall
    back to their median while the protected shadow curve remains active.
    The group is a DN distribution, never a semantic background classification.
    """
    from thermal_toolkit.algorithms.histogram import _histogram_percentile

    total = int(histogram.sum())
    center = _histogram_percentile(histogram, 50)
    result = dict(background_estimation='global_median_fallback',
                  global_median_dn=center, background_group_split_dn=None,
                  background_group_fraction=1.0)
    populated = np.flatnonzero(histogram)
    if populated.size < 2:
        return center, result
    counts = histogram[populated].astype(np.float64)
    cumulative = np.cumsum(counts)
    weighted = np.cumsum(counts * populated)
    lower_n, upper_n = cumulative[:-1], total-cumulative[:-1]
    low_mean = weighted[:-1] / lower_n
    high_mean = (weighted[-1]-weighted[:-1]) / upper_n
    minimum = max(2, int(np.ceil(total * 0.003)))
    eligible = (lower_n >= minimum) & (upper_n >= minimum) & (high_mean-low_mean >= 70)
    scores = lower_n*upper_n*(high_mean-low_mean)**2
    variance = float(np.sum(counts*(populated-weighted[-1]/total)**2)/total)
    separation = scores/(total*total*variance) if variance else np.zeros_like(scores)
    gaps = np.flatnonzero(eligible & (np.diff(populated)-1 >= 12))
    if gaps.size:
        index = int(gaps[0])
        method = 'low_group_gap'
    elif np.any(eligible & (separation >= 0.85)):
        index = int(np.argmax(np.where(eligible & (separation >= 0.85), scores, -1)))
        method = 'low_group_otsu'
    else:
        return center, result
    split = int(populated[index])
    center = _histogram_percentile(histogram[:split+1], 50)
    result.update(background_estimation=method, background_group_split_dn=split,
                  background_group_fraction=float(lower_n[index]/total))
    return center, result


def balanced_background_mapping_u8(
    image, input_max, clip_limit=2.0, redistribute=True, bright_weight=1.0,
    bright_percentile=80.0, interval_data=None, lut_data=None, gain_limit=0,
    lut_only=False, linear_blend=False, linear_percent=30.0, linear_range=None, histogram_bins=0,
):
    from thermal_toolkit.algorithms.histogram import histogram_weighted_mapping_native_u8

    # Reuse the reference's parameter validation and metadata. Mapping blending
    # is not applied to the composite background LUT; selected values are retained.
    data = {}
    _, info = histogram_weighted_mapping_native_u8(
        image, input_max, clip_limit, redistribute, bright_weight, bright_percentile,
        interval_data=data, gain_limit=gain_limit, lut_only=True,
        linear_blend=False, linear_percent=linear_percent, histogram_bins=histogram_bins,
    )
    source = np.clip(image, 0, input_max).astype(np.int64)
    size = int(input_max) + 1
    x = np.arange(size, dtype=np.float64)
    histogram = np.bincount(source.ravel(), minlength=size)
    center, group_info = _background_group(histogram)
    detection = center + 40.0
    fraction = float(np.mean(source > detection)) if source.size else 0.0
    high = float(np.percentile(source, 99.95)) if source.size else 0.0
    active = bool(fraction >= 0.003 and high - detection >= 30.0)
    activation = min(1.0, fraction / 0.015) if active else 0.0
    target = 112.0 - 20.0 * activation
    background_gain = min(1.2, float(gain_limit)) if gain_limit else 1.2
    curve = target + background_gain * (x - center)
    # Smooth toe: finite shadow DN never collapses to a hard black plateau.
    # Value and derivative join the linear segment at the background center;
    # the derivative remains <= background_gain, including fractional limits.
    shadow_floor = 16.0
    shadows = x < center
    span = target-shadow_floor
    curve[shadows] = shadow_floor + span*np.exp(background_gain*(x[shadows]-center)/span)
    knee = min(int(np.ceil(center + 20.0)), int(input_max))
    anchor = float(curve[knee])
    hot_info = None
    # CSV weights describe only the independently weighted hot histogram.
    for key in ('original_weights', 'before_bright_weights', 'adjusted_weights'):
        data[key] = np.zeros(int(input_max), dtype=np.float64)
    hot_weighted = np.zeros(size, dtype=np.uint8)
    if active:
        hot = source[source > knee].reshape(1, -1)
        hot_data = {}
        _, hot_info = histogram_weighted_mapping_native_u8(
            hot, input_max, clip_limit, redistribute, bright_weight, bright_percentile,
            interval_data=hot_data, gain_limit=gain_limit, lut_only=True,
            histogram_bins=histogram_bins,
        )
        local = hot_data['limited_lut_float']
        low, upper = float(local[knee]), float(local[int(source.max())])
        if upper > low:
            normalized = np.clip((local - low) / (upper - low), 0.0, 1.0)
            desired = anchor + (245.0 - anchor) * normalized
            curve[knee:] = desired[knee:]
        for key in ('original_weights', 'before_bright_weights', 'adjusted_weights'):
            data[key] = hot_data[key]
        for key in ('bright_percentile', 'bright_threshold_dn', 'bright_weight'):
            data[key] = hot_data[key]
            info[key] = hot_data[key]
        hot_weighted = hot_data['weighted_lut']
    before_gain = np.clip(np.floor(curve + 0.5), 0, 255).astype(np.uint8)
    if gain_limit and active:
        # Anchor this segment only. No global brightness compensation or rescale.
        steps = np.clip(np.diff(curve[knee:]), 0.0, float(gain_limit))
        curve[knee:] = np.r_[anchor, anchor + np.cumsum(steps)]
    curve = np.clip(curve, 0, 255)
    lut = np.floor(curve + 0.5).astype(np.uint8)
    if not source.size:
        curve.fill(0)
        lut.fill(0)
        before_gain.fill(0)
    info.update(
        balanced_background_enabled=True, balanced_profile='balanced_background_v2',
        **group_info,
        background_center_dn=center, background_target_gray=target,
        background_shadow_floor_gray=shadow_floor,
        background_gain_gray_per_dn=background_gain, background_max_darkening_gray=20.0,
        hot_tail_active=active, hot_activation=activation, hot_detection_dn=detection,
        hot_fraction=fraction, hot_robust_high_dn=high, hot_knee_dn=knee,
        hot_knee_gray=anchor, hot_output_ceiling=245.0, hot_mapping_info=hot_info,
        weighted_component_scope='hot_tail_only' if active else 'not_applied',
        processing_order=['low_temperature_group', 'protected_shadow_curve', 'hot_tail_detection',
                          'hot_clip_redistribution_bright_weight', 'anchored_composite_lut',
                          'anchored_gain_limit', 'output_rounding'],
        linear_blend_enabled=False, linear_blend_requested=bool(linear_blend),
        linear_min_dn=None, linear_max_dn=None, linear_gain_gray_per_dn=None,
        gain_anchor_dn=knee, gain_anchor_gray=anchor,
        gain_anchor_scope='background_and_hot_knee',
    )
    if source.size:
        info.update(first_output_gray=int(lut[info['first_populated_dn']]),
                    last_output_gray=int(lut[info['last_populated_dn']]))
    data.update(before_gain_lut=before_gain, final_lut=lut,
                limited_lut_float=curve, weighted_lut=hot_weighted,
                scene_linear_lut=None, linear_blend_enabled=False,
                linear_percent=float(linear_percent), linear_min_dn=None, linear_max_dn=None,
                balanced_background_enabled=True, weighted_component_scope=info['weighted_component_scope'],
                background_target_gray=target, background_gain_gray_per_dn=background_gain,
                background_estimation=group_info['background_estimation'],
                background_group_split_dn=group_info['background_group_split_dn'],
                background_group_fraction=group_info['background_group_fraction'],
                background_center_dn=center, global_median_dn=group_info['global_median_dn'],
                background_shadow_floor_gray=shadow_floor, balanced_profile='balanced_background_v2',
                hot_knee_dn=knee, hot_knee_gray=anchor, hot_tail_active=active)
    if interval_data is not None:
        interval_data.clear()
        interval_data.update(data)
    if lut_data is not None:
        lut_data.clear()
        lut_data.update(lut=lut, histogram=histogram)
    return (None if lut_only else lut[source]), info
