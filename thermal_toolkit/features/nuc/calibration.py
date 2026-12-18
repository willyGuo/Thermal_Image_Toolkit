"""features / nuc / calibration."""

import numpy as np
import os
from thermal_toolkit.core.constants import NOVATEK_NUC_GAIN_SHIFT


def build_nt533_nuc_pair(low_raw, high_raw):
    """Return Q7 uint16 K followed by midpoint-compensated additive int16 B."""
    frame_bytes = 640 * 480 * 2
    if len(low_raw) != frame_bytes or len(high_raw) != frame_bytes:
        raise ValueError("Both averaged RAW frames must be 640 × 480, 16-bit.")
    low = np.frombuffer(low_raw, dtype="<u2").astype(np.int64)
    high = np.frombuffer(high_raw, dtype="<u2").astype(np.int64)
    low_sum = int(low.sum())
    high_sum = int(high.sum())
    delta_sum = high_sum - low_sum
    if delta_sum == 0:
        raise ValueError("Low and High have the same mean. Check the blackbody temperatures and coverage.")
    delta = high - low
    if np.any((delta != 0) & ((delta < 0) != (delta_sum < 0))):
        raise ValueError("Some pixels respond in the wrong direction. Check BPR and both blackbody samples.")

    unity = 128
    k = np.full(low.size, unity, dtype="<u2")
    b = np.zeros(low.size, dtype="<i2")
    pixels = np.flatnonzero(delta)
    denominator = low.size * np.abs(delta[pixels])
    # Retain the fractional whole-frame means through both rounding operations.
    rounded_k = (abs(delta_sum) * unity + denominator // 2) // denominator
    if np.any(rounded_k > 255):
        raise ValueError("Calculated gain exceeds the device Q7 range. Check BPR and both blackbody samples.")
    # Preserve identity for zero deltas and gains that quantize to zero.
    valid = rounded_k > 0
    pixels, rounded_k = pixels[valid], rounded_k[valid]
    k[pixels] = rounded_k
    # B = frame midpoint - (K / 128) * pixel midpoint. Round only the final
    # offset so fractional means and half-DN pixel midpoints are preserved.
    numerator = (low_sum + high_sum) * unity - low.size * rounded_k * (low[pixels] + high[pixels])
    denominator = 2 * low.size * unity
    rounded_b = np.sign(numerator) * ((np.abs(numerator) + denominator // 2) // denominator)
    b[pixels] = np.clip(rounded_b, -32768, 32767)
    return k.tobytes() + b.tobytes()


def calculate_nuc(low, high, min_delta):
    low_f = low.astype(np.float64)
    high_f = high.astype(np.float64)
    low_avg = low_f.mean()
    high_avg = high_f.mean()
    target_delta = high_avg - low_avg
    pixel_delta = high_f - low_f

    valid = pixel_delta > min_delta
    gain = np.ones_like(low_f, dtype=np.float64)
    offset = np.zeros_like(low_f, dtype=np.float64)
    gain[valid] = target_delta / pixel_delta[valid]
    offset[valid] = low_avg - gain[valid] * low_f[valid]
    return gain, offset, valid, pixel_delta, low_avg, high_avg


def convert_additive_b_to_gfx_b(old_b, stored_k, gain_shift=NOVATEK_NUC_GAIN_SHIFT):
    old_b_i64 = np.asarray(old_b, dtype=np.int64)
    stored_k_i64 = np.asarray(stored_k, dtype=np.int64)
    gfx_b = np.zeros(old_b_i64.shape, dtype=np.int64)
    nonzero = stored_k_i64 != 0
    numerator = -(old_b_i64[nonzero] * (1 << gain_shift))
    denominator = stored_k_i64[nonzero]
    rounded = (np.abs(numerator) + denominator // 2) // denominator
    gfx_b[nonzero] = np.where(numerator < 0, -rounded, rounded)
    return np.clip(gfx_b, -32768, 32767).astype(np.int16)


def build_novatek_nuc_tables(low, high, min_delta, gain_shift=NOVATEK_NUC_GAIN_SHIFT):
    """Build uint16 QN K and int16 B, preserving legacy Q8 integer rounding."""
    if not isinstance(gain_shift, (int, np.integer)) or not 0 <= gain_shift <= 15:
        raise ValueError("NUC N must be an integer from 0 to 15 for uint16 K (including unity gain).")
    gain_shift = int(gain_shift)
    low_i64 = np.asarray(low, dtype=np.int64)
    high_i64 = np.asarray(high, dtype=np.int64)
    pixel_count = low_i64.size
    low_avg = int(low_i64.sum() // pixel_count)
    high_avg = int(high_i64.sum() // pixel_count)
    target_delta = high_avg - low_avg
    if target_delta <= 0:
        raise ValueError(
            f"Novatek NUC requires HIGH average > LOW average; got LOW={low_avg}, HIGH={high_avg}."
        )

    pixel_delta = high_i64 - low_i64
    valid = pixel_delta > min_delta
    stored_k_i64 = np.full(low_i64.shape, 1 << gain_shift, dtype=np.int64)
    raw_k = np.zeros(low_i64.shape, dtype=np.int64)
    raw_k[valid] = (target_delta << gain_shift) // pixel_delta[valid]
    table_valid = valid & (raw_k > 0)
    stored_k_i64[table_valid] = np.clip(raw_k[table_valid], 1, 65535)

    old_b = np.zeros(low_i64.shape, dtype=np.int64)
    old_b[table_valid] = low_avg - (
        (stored_k_i64[table_valid] * low_i64[table_valid]) >> gain_shift
    )
    gfx_b = np.zeros(low_i64.shape, dtype=np.int16)
    gfx_b[table_valid] = convert_additive_b_to_gfx_b(
        old_b[table_valid], stored_k_i64[table_valid], gain_shift
    )
    stored_k = stored_k_i64.astype(np.uint16)
    return stored_k, gfx_b, table_valid, low_avg, high_avg


def apply_novatek_nuc(raw, stored_k, gfx_b, raw_max, gain_shift=NOVATEK_NUC_GAIN_SHIFT):
    corrected = (
        stored_k.astype(np.int64) * (raw.astype(np.int64) - gfx_b.astype(np.int64))
    ) >> gain_shift
    return np.clip(corrected, 0, raw_max).astype(np.uint16)


def load_novatek_nuc_bin(path, width, height, dtype, table_name):
    if not path:
        raise ValueError(f"Select the Novatek {table_name} BIN file.")
    expected_bytes = width * height * np.dtype(dtype).itemsize
    actual_bytes = os.path.getsize(path)
    if actual_bytes != expected_bytes:
        raise ValueError(
            f"{table_name} BIN size error:\n{path}\nActual: {actual_bytes:,} bytes\n"
            f"Expected: {expected_bytes:,} bytes ({width}x{height}x2)"
        )
    return np.fromfile(path, dtype=dtype).reshape((height, width))
