"""Raw waveform qualification independent of rhythm and QRS results."""

import numpy as np


UNIT_TO_MV = {"mv": 1.0, "uv": 0.001, "\u00b5v": 0.001, "\u03bcv": 0.001, "v": 1000.0}
MAX_ABSOLUTE_MV = 100


def qualify(signal, unit_name):
    unit = UNIT_TO_MV.get(unit_name.lower())
    if unit is None:
        return None, "unsupported_unit"
    if not np.isfinite(signal).all() or np.max(np.abs(signal)) > MAX_ABSOLUTE_MV / unit:
        return None, "non_finite_or_out_of_range"
    signal = signal * unit
    if np.ptp(signal) < 0.02:
        return None, "flat_signal"
    return signal, None
