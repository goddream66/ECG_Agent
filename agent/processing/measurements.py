"""Single-lead R-peak measurement at the native sampling rate."""

import numpy as np
from scipy.signal import butter, find_peaks, sosfiltfilt


EDGE_EXCLUSION_SECONDS = 0.15


def r_peaks(signal, fs):
    band = butter(3, [5, 20], btype="bandpass", fs=fs, output="sos")
    qrs = np.abs(sosfiltfilt(band, signal))
    floor = float(np.median(qrs))
    noise = float(np.median(np.abs(qrs - floor)))
    peaks, _ = find_peaks(
        qrs, distance=max(1, round(0.25 * fs)),
        height=max(0.025, floor + 6 * noise), prominence=max(0.02, 4 * noise),
    )
    edge = EDGE_EXCLUSION_SECONDS * fs
    peaks = peaks[(peaks >= edge) & (peaks < len(signal) - edge)]
    return peaks


def peak_measurements(stream_peaks, fs):
    """Derive the native RR intervals and median-based HR from source indices."""
    rr_ms = np.diff(stream_peaks) * 1000 / fs
    median_rr_ms = round(float(np.median(rr_ms)), 3)
    return {
        "heart_rate_bpm": round(60000 / median_rr_ms, 3), "median_rr_ms": median_rr_ms,
        "peak_count": len(stream_peaks), "stream_rpeak_sample_indices": list(stream_peaks),
        "rr_intervals_ms": np.round(rr_ms, 3).tolist(),
    }



def measurement_diagnostics(peaks, fs, reason):
    """Describe peak and RR support without changing the qualification policy."""
    peaks = np.asarray(peaks)
    rr = np.diff(peaks) * (1000 / fs)
    valid = rr[(rr >= 200) & (rr <= 2500)]
    median = np.median(valid) if valid.size else None
    return {
        "version": "qrs-diagnostics-1", "reason": reason, "peak_count": len(peaks),
        "rr_count": len(rr), "valid_rr_count": len(valid),
        "valid_rr_ratio": len(valid) / len(rr) if rr.size else None,
        "median_absolute_rr_deviation_ms": float(np.median(np.abs(valid - median))) if valid.size else None,
    }


def match_beats(predictions, references, tolerance_samples):
    """Ordered one-to-one maximum-count matching within the declared tolerance."""
    p = r = 0
    while p < len(predictions) and r < len(references):
        delta = predictions[p] - references[r]
        if delta < -tolerance_samples:
            p += 1
        elif delta > tolerance_samples:
            r += 1
        else:
            yield p, r
            p += 1
            r += 1
