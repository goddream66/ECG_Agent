"""Single-lead R-peak measurement at the native sampling rate."""

import numpy as np
from scipy.signal import butter, find_peaks, sosfiltfilt


def r_peaks(signal, fs):
    band = butter(3, [5, 20], btype="bandpass", fs=fs, output="sos")
    qrs = np.abs(sosfiltfilt(band, signal))
    floor = float(np.median(qrs))
    noise = float(np.median(np.abs(qrs - floor)))
    peaks, _ = find_peaks(
        qrs, distance=max(1, round(0.25 * fs)),
        height=max(0.025, floor + 6 * noise), prominence=max(0.02, 4 * noise),
    )
    peaks = peaks[(peaks >= 0.15 * fs) & (peaks < len(signal) - 0.15 * fs)]
    return peaks
