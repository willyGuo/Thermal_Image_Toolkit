"""Native-DN histogram-only contrast with protected Background and Q8 guide.

Versioned adaptive profile matches the offline 20261106 candidates. No object
recognition, denoising or spatial detail synthesis; native precision matters.
"""
import numpy as np
from thermal_toolkit.algorithms.soc_large_scale import (
    _mapping_parameters, _histogram_transform, _q8, _round_div,
    _gaussian_q8, _upsample_q8,
)


PARAMS=dict(tail_sigma=4.0,min_tail_fraction=0.003,min_tail_span=30.0,
            black=16,knee_gray=70,white=240,background_max_slope=1.0,
            max_slope=3.0,distribution_mix=0.85,min_full_span=90.0)

def adaptive_tail_u8(raw, input_max=16383, params=None):
    p=PARAMS if params is None else params
    a=np.asarray(raw)
    if (not isinstance(input_max, (int, np.integer)) or not 1 <= input_max <= 65535
            or a.ndim != 2 or a.size == 0 or not np.isfinite(a).all()
            or np.any(a < 0) or np.any(a > input_max) or np.any(a != np.floor(a))):
        raise ValueError('Adaptive Tail requires finite integer DN in 0..input_max (1..65535).')
    a=a.astype(np.int64, copy=False)
    h=np.bincount(a.ravel().astype(np.int64),minlength=input_max+1)
    cdf=np.cumsum(h)
    ranks=(a.size-1)*np.array([.002,.25,.5,.75,.9995])
    lower=np.floor(ranks).astype(np.int64);upper=np.ceil(ranks).astype(np.int64)
    q=np.searchsorted(cdf,lower,side='right')*(1-(ranks-lower))+np.searchsorted(cdf,upper,side='right')*(ranks-lower)
    low,q25,median,q75,high=map(float,q)
    sigma=max((q75-q25)/1.349,1.0)
    knee=int(np.ceil(median+p['tail_sigma']*sigma))
    fraction=float(h[min(knee+1,input_max+1):].sum()/a.size)
    tail_active=(fraction>=p['min_tail_fraction'] and high-knee>=p['min_tail_span'])
    x=np.arange(input_max+1,dtype=float)
    if tail_active:
        lo=int(np.floor(low));hi=int(np.ceil(high));knee=min(knee,hi-1)
        bg_gain=min((p['knee_gray']-p['black'])/max(knee-lo,1),p['background_max_slope'])
        lut=p['knee_gray']+(x-knee)*bg_gain
        hist=h[knee:hi+1].astype(float)
        hist=np.convolve(np.pad(hist,(2,2),mode='edge'),np.array([1,2,3,2,1])/9,mode='valid')
        # Clip peaks and mix uniform DN allocation with a normalized tail CDF.
        cap=max(1.0,float(hist.sum())/len(hist)*2.0)
        hist=np.minimum(hist,cap)
        interval=(hist[:-1]+hist[1:])/2
        cdf=np.r_[0,np.cumsum(interval)]
        cdf=cdf/cdf[-1] if cdf[-1]>0 else np.linspace(0,1,len(hist))
        curve=(1-p['distribution_mix'])*np.linspace(0,1,len(hist))+p['distribution_mix']*cdf
        values=p['knee_gray']+(p['white']-p['knee_gray'])*curve
        # Cap output gain per input DN without mean-brightness compensation.
        steps=np.minimum(np.diff(values),p['max_slope'])
        values=np.r_[p['knee_gray'],p['knee_gray']+np.cumsum(steps)]
        lut[knee:hi+1]=values;lut[hi+1:]=values[-1]
    else:
        gain=min((p['white']-p['black'])/max(high-low,p['min_full_span']),p['max_slope'])
        lut=112+(x-median)*gain
    lut=np.clip(np.floor(lut+.5),0,255).astype(np.uint8)
    assert np.all(np.diff(lut.astype(int))>=0)
    return lut[a],lut,dict(tail_active=bool(tail_active),low=low,median=median,high=high,
                          robust_sigma=sigma,knee_dn=knee,tail_fraction=fraction)


def adaptive_background_u8(image, input_max, low=10.0, high=90.0, target=70.0,
                           span=120.0, maximum=1.0, strength=0.0, protect=True):
    """Tail LUT -> protected Background -> optional original Q8 large-scale guide."""
    low, high, target, span, maximum, strength = _mapping_parameters(
        low, high, target, span, maximum, strength)
    source, native_lut, tail = adaptive_tail_u8(image, input_max)
    hist = np.bincount(source.ravel(), minlength=256)
    low_q8, median_q8, high_q8, gain_q8 = _histogram_transform(
        hist, low, high, target, span, maximum)
    x = np.arange(256, dtype=np.float64)
    gain = gain_q8 / 256
    offset = target - median_q8 / 256 * gain
    weight = np.ones(256)
    if protect:
        if offset > 0:
            weight = np.clip((240 - x) / 170, 0, 1)
        elif offset < 0:
            weight = np.clip(x / 70, 0, 1)
    # Cumulative maximum preserves a valid LUT for extreme user parameters.
    mapped = np.maximum.accumulate(x * gain + offset * weight)
    background_lut = np.clip(np.floor(mapped + .5), 0, 255).astype(np.uint8)
    output = background_lut[source]
    height, width = source.shape
    sh, sw = (height + 7) // 8, (width + 7) // 8
    center = None
    strength_q8 = _q8(strength)
    if strength_q8:
        guide = np.clip(source.astype(np.int64) * 256, low_q8, high_q8)
        guide = np.pad(guide, ((0, sh*8-height), (0, sw*8-width)), mode="edge")
        reduced = _round_div(guide.reshape(sh, 8, sw, 8).sum(axis=(1, 3)), 64)
        blurred = _gaussian_q8(reduced)
        ordered = np.sort(blurred.ravel())
        center = int(_round_div(int(ordered[(ordered.size-1)//2]) +
                                int(ordered[ordered.size//2]), 2))
        large = _upsample_q8(blurred, height, width)
        delta = _round_div((large-center)*strength_q8, 256)
        output = np.clip(_round_div(output.astype(np.int64)*256+delta, 256), 0, 255).astype(np.uint8)
    return np.ascontiguousarray(output), {
        **tail, "adaptive_profile": "tail_v1_protected_bg_v2",
        "background_mode": "adaptive_tail", "background_protect_extremes": bool(protect),
        "background_low_dn": low_q8/256, "background_median_dn": median_q8/256,
        "background_high_dn": high_q8/256, "background_range_dn": (high_q8-low_q8)/256,
        "background_gain": gain, "background_gain_q8": gain_q8,
        "large_scale_gain": strength_q8/256, "large_scale_gain_q8": strength_q8,
        "guide_median_dn": center/256 if center is not None else None,
        "reference_version": "adaptive_tail_background_v1", "downsample": 8,
        "guide_width": sw, "guide_height": sh,
        "output_min": int(output.min()), "output_max": int(output.max()),
        "output_median": float(np.median(output)),
        "black_percent": float(np.mean(output == 0)*100),
        "white_percent": float(np.mean(output == 255)*100),
    }
