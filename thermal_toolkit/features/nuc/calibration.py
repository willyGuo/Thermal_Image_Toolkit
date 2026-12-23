"""features / nuc / calibration."""

import numpy as np
import os
from thermal_toolkit.core.constants import NOVATEK_NUC_GAIN_SHIFT
from thermal_toolkit.features.bpr.calibration import encode_dpc_table
from thermal_toolkit.features.bpr.static_calibration import static_bad_pixels


NT533_K_NAME = "K_q7.bin"
NT533_B_NAME = "B_x8.bin"
NT533_SCALE = 8
NT533_SEED = 533


def validate_nt533_names(k_path, b_path):
    if not (k_path.name.lower().endswith(NT533_K_NAME.lower())
            and b_path.name.lower().endswith(NT533_B_NAME.lower())):
        raise ValueError("Select NT533 K_q7.bin and B_x8.bin. Recalculate legacy tables before upload.")


def _nt533_mean(raw):
    # Live calibration keeps fractional means. Offline callers supply packed UINT16.
    if isinstance(raw, np.ndarray):
        image = np.asarray(raw, dtype=np.float64)
    else:
        image = np.frombuffer(raw, dtype="<u2").astype(np.float64)
    if image.size != 640 * 480 or not np.isfinite(image).all():
        raise ValueError("Both averaged RAW frames must be 640 × 480.")
    return image.reshape(480, 640)


def build_masked_nt533_nuc_pair(low_raw, high_raw, low_std, bpr_params, *, include_bpr=False, raw_max=4095):
    """Build K/B and optionally append a DPC table from the exact same static mask."""
    low, high = _nt533_mean(low_raw), _nt533_mean(high_raw)
    if include_bpr and low_std is None:
        raise ValueError("NUC + BPR requires at least two frames per point for temporal noise.")
    std = None if low_std is None else np.asarray(low_std).reshape(low.shape)
    mask = static_bad_pixels(low, high, std, bpr_params, raw_max=raw_max)["mask"]
    payload = build_nt533_nuc_pair(low, high, bad_pixel_mask=mask)
    if include_bpr:
        y, x = np.nonzero(mask)
        payload += encode_dpc_table(zip(x.tolist(), y.tolist()))
    return payload, int(mask.sum())


def build_nt533_nuc_pair(low_raw, high_raw, *, bad_pixel_mask=None):
    """Dither Q7 gains and compensate at the midpoint. Masked pixels use unity K and zero B."""
    low_image, high_image = _nt533_mean(low_raw), _nt533_mean(high_raw)
    low, high = low_image.ravel(), high_image.ravel()
    if bad_pixel_mask is None:
        good = np.ones(low.size, dtype=bool)
    else:
        mask = np.asarray(bad_pixel_mask)
        if mask.shape != low_image.shape or mask.dtype != np.bool_:
            raise ValueError("NT533 bad pixel mask must be a 640 × 480 boolean image.")
        good = ~mask.ravel()
        if not good.any():
            raise ValueError("No usable pixels remain after masking. Check both blackbody samples.")
    low_mean, high_mean = low[good].mean(), high[good].mean()
    target_delta = high_mean - low_mean
    if target_delta == 0:
        raise ValueError("Low and High have the same mean. Check the blackbody temperatures and coverage.")
    delta = high - low
    if np.any(good & (delta * target_delta < 0)):
        raise ValueError("Some pixels respond in the wrong direction. Check BPR and both blackbody samples.")

    # One draw per sensor coordinate, even for invalid pixels. Never re-dither live frames.
    valid = good & (delta != 0)
    ideal = np.divide(128.0 * target_delta, delta, out=np.zeros_like(delta), where=valid)
    if np.any(ideal > 255):
        raise ValueError("Calculated gain exceeds the device Q7 range. Check BPR and both blackbody samples.")
    valid &= ideal >= 1
    lower = np.floor(ideal)
    draws = np.random.Generator(np.random.PCG64(NT533_SEED)).random(low.size)
    k = np.where(valid, lower + (draws < ideal - lower), 128).astype("<u2")

    # Compute the offset AFTER the same product truncation as the SoC.
    # Retain the half-DN input midpoint and the full precision frame mean.
    if np.any(good & (np.maximum(low, high) * k >= 65536 * 16)):
        raise ValueError("NT533 gain product overflows 16 bits. Use unscaled input RAW.")
    midpoint = (low + high) * 0.5
    target_x8 = round(midpoint[good].mean() * NT533_SCALE)
    if max(low_mean, high_mean) * NT533_SCALE > 65535:
        raise ValueError("NT533 reference overflows 16 bits. Use unscaled input RAW.")
    b = np.where(valid, target_x8 - np.floor(midpoint * k / 16.0), 0)
    if np.any((b < -32768) | (b > 32767)):
        raise ValueError("NT533 B exceeds signed 16-bit range at 1/8 DN.")
    return k.tobytes() + b.astype("<i2").tobytes()


def apply_nt533_nuc_x8(raw, stored_k, b_x8):
    """Mirror the two GFX stages, returning uint16 counts in 1/8 DN."""
    if raw.shape != stored_k.shape or raw.shape != b_x8.shape:
        raise ValueError("NT533 input and K/B dimensions must match.")
    if np.any((stored_k < 1) | (stored_k > 255)):
        raise ValueError("NT533 Q7 K must be in 1..255.")
    product = (raw.astype(np.int32) * stored_k.astype(np.int32)) >> 4
    return np.clip(np.minimum(product, 65535) + b_x8.astype(np.int32), 0, 65535).astype("<u2")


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
