"""Preview of SoC-oriented LUT arithmetic, independent of spatial filters.

NumPy indexing is used to verify approximation quality, not to claim a faster
desktop path. Tables fit in about 12 KiB; C can use exponent bits for reciprocal.
"""
import numpy as np

TANH_Q15 = np.floor(np.tanh(np.arange(-2048, 2049) / 512.) * 32767. + .5).astype(np.int16)
RECIPROCAL_MANTISSA = (1. / (1. + (np.arange(1024) + .5) / 1024.)).astype(np.float32)
TANH_Q15.setflags(write=False)
RECIPROCAL_MANTISSA.setflags(write=False)


def _reciprocal_positive(values):
    """Positive normal float32 denominators only; ensured by mapping bounds."""
    bits = np.asarray(values, dtype=np.float32).view(np.uint32)
    exponent = (bits >> 23) & 255
    mantissa = (bits >> 13) & 1023
    power = ((254 - exponent) << 23).astype(np.uint32).view(np.float32)
    return RECIPROCAL_MANTISSA[mantissa] * power


def _tanh_q15(values):
    indices = np.floor(np.clip(values, -4., 4.) * np.float32(512.) + np.float32(2048.5)).astype(np.int32)
    return TANH_Q15[indices]


def bounded_band_lut(band, gain, limit):
    normalized = np.asarray(band, np.float32) * np.float32(gain / limit)
    return _tanh_q15(normalized).astype(np.float32) * np.float32(limit / 32767.)


def support_lut(energy, gate_dn):
    energy = np.asarray(energy, np.float32)
    denominator = energy + np.float32(gate_dn * gate_dn)
    return np.clip(energy * _reciprocal_positive(denominator), 0., 1.)


def headroom_lut(base, residual):
    base = np.asarray(base, np.float32)
    residual = np.asarray(residual, np.float32)
    room = np.where(residual >= 0., np.maximum(246. - base, 1.), np.maximum(base - 3., 1.))
    normalized = residual * _reciprocal_positive(room)
    return base + room * (_tanh_q15(normalized).astype(np.float32) * np.float32(1. / 32767.))
