"""Research-only single-lead measurement with explicit quality abstention."""

import numpy as np

from agent.schema import SignalWindow
from .measurements import r_peaks
from .quality import assess_raw_window

ANALYZER_VERSION = "qrs-bandpass-1"


def analyze(window: SignalWindow) -> dict:
    fs = window.fs
    signal, reason, raw_assessment = assess_raw_window(window)
    empty = {"quality": "unusable", "heart_rate_bpm": None, "median_rr_ms": None, "peak_count": None,
             "raw_quality_assessment": raw_assessment}
    if reason is not None:
        return {**empty, "reason": reason, "raw_quality_status": "unusable"}
    peaks = r_peaks(signal, fs)
    if len(peaks) < 3:
        return {**empty, "reason": "insufficient_qrs_peaks", "peak_count": len(peaks), "raw_quality_status": "usable"}
    rr_ms = np.diff(peaks) * 1000 / fs
    median_rr_ms = round(float(np.median(rr_ms)), 3)
    return {
        "quality": "usable", "raw_quality_status": "usable", "reason": None, "peak_count": len(peaks),
        "raw_quality_assessment": raw_assessment,
        "heart_rate_bpm": round(60000 / median_rr_ms, 3), "median_rr_ms": median_rr_ms,
        "stream_rpeak_sample_indices": (peaks + window.sample_start).tolist(),
        "rr_intervals_ms": np.round(rr_ms, 3).tolist(),
    }
