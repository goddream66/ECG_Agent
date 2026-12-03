"""Research-only single-lead measurement with explicit quality abstention."""

import numpy as np
from scipy.signal import butter, find_peaks, sosfiltfilt

from .schema import SignalWindow

ANALYZER_VERSION = "qrs-bandpass-1"


def analyze(window: SignalWindow) -> dict:
    signal = window.samples
    fs = window.fs
    units = {"mv": 1.0, "uv": 0.001, "µv": 0.001, "μv": 0.001, "v": 1000.0}
    unit = units.get(window.unit.lower())
    empty = {"quality": "unusable", "heart_rate_bpm": None, "median_rr_ms": None, "peak_count": None}
    if unit is None:
        return {**empty, "reason": "unsupported_unit"}
    if not np.isfinite(signal).all() or np.max(np.abs(signal)) > 100 / unit:
        return {**empty, "reason": "non_finite_or_out_of_range"}
    signal = signal * unit
    if np.ptp(signal) < 0.02:
        return {**empty, "reason": "flat_signal"}
    band = butter(3, [5, 20], btype="bandpass", fs=fs, output="sos")
    qrs = np.abs(sosfiltfilt(band, signal))
    floor = float(np.median(qrs))
    noise = float(np.median(np.abs(qrs - floor)))
    peaks, _ = find_peaks(
        qrs, distance=max(1, round(0.25 * fs)),
        height=max(0.025, floor + 6 * noise), prominence=max(0.02, 4 * noise),
    )
    peaks = peaks[(peaks >= 0.15 * fs) & (peaks < len(signal) - 0.15 * fs)]
    if len(peaks) < 3:
        return {**empty, "reason": "insufficient_qrs_peaks", "peak_count": len(peaks)}
    rr_ms = np.diff(peaks) * 1000 / fs
    median_rr_ms = round(float(np.median(rr_ms)), 3)
    return {
        "quality": "usable", "reason": None, "peak_count": len(peaks),
        "heart_rate_bpm": round(60000 / median_rr_ms, 3), "median_rr_ms": median_rr_ms,
        "stream_rpeak_sample_indices": (peaks + window.sample_start).tolist(),
        "rr_intervals_ms": np.round(rr_ms, 3).tolist(),
    }
