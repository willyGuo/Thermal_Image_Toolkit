"""Build a native NT533 per-pixel temperature-slope table."""

import math

import numpy as np


TDC_WIDTH = 640
TDC_HEIGHT = 480
TDC_PIXELS = TDC_WIDTH * TDC_HEIGHT
TDC_RAW_BYTES = TDC_PIXELS * 2
TDC_TABLE_BYTES = TDC_PIXELS * 4
TDC_MIN_DELTA_C = 0.1
TDC_TARGETS = {"Sensor": "tdc_sensor", "Lens": "tdc_lens"}
TDC_FILENAMES = {TDC_TARGETS["Sensor"]: "DCC_value.bin", TDC_TARGETS["Lens"]: "LC_value.bin"}
TDC_UPLOAD_KINDS = frozenset(TDC_TARGETS.values())


def validate_tdc_table(payload):
    if len(payload) != TDC_TABLE_BYTES:
        raise ValueError(f"TDC table must be {TDC_TABLE_BYTES:,} bytes.")
    slopes = np.frombuffer(payload, dtype="<f4")
    max_slope = np.iinfo(np.uint16).max / TDC_MIN_DELTA_C
    if not np.isfinite(slopes).all() or (np.abs(slopes) > max_slope).any():
        raise ValueError("TDC coefficients must be finite float32 values within the device slope range.")


def build_tdc_table(low_raw, high_raw, low_temperature, high_temperature):
    """Return little-endian float32 DN/°C in RAW pixel order."""
    if len(low_raw) != TDC_RAW_BYTES or len(high_raw) != TDC_RAW_BYTES:
        raise ValueError("TDC calibration requires 640 × 480 RAW16 samples.")
    delta = high_temperature - low_temperature
    if not math.isfinite(delta) or abs(delta) < TDC_MIN_DELTA_C:
        raise ValueError("Temperature difference must be at least 0.1 °C.")
    low = np.frombuffer(low_raw, dtype="<u2")
    high = np.frombuffer(high_raw, dtype="<u2")
    return ((high.astype(np.float64) - low) / delta).astype("<f4").tobytes()
