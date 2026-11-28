"""Optional native-DN bit shift before tone mapping."""

import numpy as np


def raw_right_shift(source, input_max, bits=0):
    """Shift samples while preserving the configured full-scale input domain."""
    input_max = int(input_max)
    if input_max < 1 or int(bits) != bits or not 0 <= bits < input_max.bit_length():
        raise ValueError("RAW shift must leave at least one input bit.")
    bits = int(bits)
    if bits == 0:
        return source, input_max
    values = np.clip(source, 0, input_max).astype(np.uint16)
    return np.right_shift(values, bits), input_max
