"""Research-only single-lead measurement with explicit quality abstention."""

from agent.schema import SignalWindow
from .measurements import measurement_diagnostics, peak_measurements, r_peaks
from .quality import assess_raw_window

ANALYZER_VERSION = "qrs-bandpass-1"


def analyze(window: SignalWindow) -> dict:
    fs = window.fs
    signal, reason, raw_assessment = assess_raw_window(window)
    empty = {"quality": "unusable", "heart_rate_bpm": None, "median_rr_ms": None, "peak_count": None,
             "raw_quality_assessment": raw_assessment}
    if reason is not None:
        return {**empty, "reason": reason, "raw_quality_status": "unusable",
                "measurement_quality": measurement_diagnostics([], fs, reason)}
    peaks = r_peaks(signal, fs)
    return publish_measurement(window, peaks, raw_assessment)


def publish_measurement(window, peaks, raw_assessment, *, reason=None):
    fs = window.fs
    reason = reason or ("insufficient_qrs_peaks" if len(peaks) < 3 else None)
    diagnostics = measurement_diagnostics(peaks, fs, reason)
    if reason:
        return {"quality": "unusable", "raw_quality_status": "usable", "reason": reason,
                "heart_rate_bpm": None, "median_rr_ms": None, "peak_count": len(peaks),
                "raw_quality_assessment": raw_assessment, "measurement_quality": diagnostics}
    return {
        "quality": "usable", "raw_quality_status": "usable", "reason": None,
        "raw_quality_assessment": raw_assessment, "measurement_quality": diagnostics,
        **peak_measurements((peaks + window.sample_start).tolist(), fs),
    }
