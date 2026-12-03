"""The guarded Lead I input contract for the IRIDIA ECGFounder research path."""

from dataclasses import asdict, dataclass
from fractions import Fraction

import numpy as np
import scipy
from scipy.signal import butter, filtfilt, iirnotch, medfilt, resample_poly


UPSTREAM_COMMIT = "04edac702b61c91face519774ddcc0cd712fef23"
UPSTREAM_REPOSITORY = "https://github.com/PKUDigitalHealth/ECGFounder"
PREPROCESSING_PROFILE_ID = "ecgfounder_1lead_iridia_v1"
PREPROCESSING_VERSION = "1.0"
SOURCE_HZ = 200
MODEL_HZ = 500
WINDOW_SAMPLES = 2000
MODEL_SAMPLES = 5000


@dataclass(frozen=True)
class ECGFounderInputProfile:
    left_guard_samples: int
    right_guard_samples: int

    def __post_init__(self):
        for guard in (self.left_guard_samples, self.right_guard_samples):
            if type(guard) is not int or not 0 <= guard <= WINDOW_SAMPLES or guard % 2:
                raise ValueError("ECGFounder guard sizes must be even source sample counts between 0 and 2000")

    def input_range(self, window_start):
        return window_start - self.left_guard_samples, window_start + WINDOW_SAMPLES + self.right_guard_samples

    def provenance(self):
        return asdict(self) | {
            "profile_id": PREPROCESSING_PROFILE_ID, "profile_version": PREPROCESSING_VERSION,
            "source_lead": "I", "source_sampling_rate_hz": SOURCE_HZ,
            "model_sampling_rate_hz": MODEL_HZ, "model_input_shape": [1, 1, MODEL_SAMPLES],
            "resampler": {"name": "scipy.signal.resample_poly", "version": scipy.__version__,
                          "up": 5, "down": 2, "window": ["kaiser", 5.0], "padtype": "constant"},
            "normalization_scope": "emitted_window", "temporal_mode": "bounded_lookahead",
            "upstream_repository": UPSTREAM_REPOSITORY, "upstream_commit": UPSTREAM_COMMIT,
        }

    @staticmethod
    def model_to_stream_sample(window_start, model_index):
        if type(model_index) is not int or not 0 <= model_index <= MODEL_SAMPLES:
            raise ValueError("model index outside the window boundary")
        return Fraction(window_start) + Fraction(model_index * SOURCE_HZ, MODEL_HZ)


def prepare_input(samples, profile):
    """Resample and filter within explicit guards, then crop and normalize the 10-second core."""
    samples = np.asarray(samples, dtype=np.float64)
    expected = WINDOW_SAMPLES + profile.left_guard_samples + profile.right_guard_samples
    if samples.shape != (expected,) or not np.isfinite(samples).all():
        raise ValueError("ECGFounder requires finite input with the full declared guards")
    filtered = filter_waveform(samples)
    start = profile.left_guard_samples * 5 // 2
    return normalize_core(filtered[start:start + MODEL_SAMPLES])


def filter_waveform(samples):
    """Apply the fixed filter chain to one uninterrupted calibrated waveform."""
    model = resample_poly(samples, 5, 2, window=("kaiser", 5.0), padtype="constant")
    return filter_model_waveform(model)


def filter_model_waveform(model):
    """Apply the fixed band filters and baseline correction at 500 Hz."""
    notch_b, notch_a = iirnotch(50, 30, fs=MODEL_HZ)
    band_b, band_a = butter(4, (0.67, 40), btype="bandpass", fs=MODEL_HZ)
    filtered = filtfilt(band_b, band_a, filtfilt(notch_b, notch_a, model))
    filtered -= medfilt(filtered, kernel_size=201)
    return filtered


def normalize_core(core):
    normalized = (core - core.mean()) / (core.std() + 1e-8)
    if not np.isfinite(normalized).all():
        raise ValueError("ECGFounder preprocessing produced nonfinite values")
    return normalized.astype(np.float32).reshape(1, 1, MODEL_SAMPLES)
