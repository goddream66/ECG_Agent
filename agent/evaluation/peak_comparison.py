"""Opt-in peak-detector comparisons for offline measurements."""

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from math import isfinite

import numpy as np

from agent.processing.measurements import EDGE_EXCLUSION_SECONDS, match_beats
from agent.processing.pipeline_orchestrator import ANALYZER_VERSION, analyze, publish_measurement
from agent.processing.quality import UNIT_TO_MV


MODES = ("native", "neurokit2", "fallback", "agreement")


class NeuroKitUnavailable(ValueError):
    """The optional detector dependency could not be loaded."""


def neurokit_peaks(signal, fs):
    try:
        import neurokit2 as nk
    except ImportError as exc:
        raise NeuroKitUnavailable("install the signal-evaluation extra to compare NeuroKit2") from exc
    cleaned = nk.ecg_clean(signal, sampling_rate=fs, method="neurokit")
    _, info = nk.ecg_peaks(cleaned, sampling_rate=fs, method="neurokit", correct_artifacts=False)
    peaks = np.unique(np.asarray(info["ECG_R_Peaks"], dtype=np.int64))
    edge = EDGE_EXCLUSION_SECONDS * fs
    return peaks[(peaks >= edge) & (peaks < len(signal) - edge)]


@dataclass(frozen=True)
class PeakComparison:
    mode: str
    agreement_ms: float = 80.0
    minimum_agreement: float | None = None

    def __post_init__(self):
        if self.mode not in MODES or not isfinite(self.agreement_ms) or self.agreement_ms <= 0:
            raise ValueError("choose a supported detector and a positive agreement tolerance")
        if self.mode == "agreement":
            if self.minimum_agreement is None or not 0 < self.minimum_agreement <= 1:
                raise ValueError("agreement requires an explicitly selected minimum peak agreement")
        elif self.minimum_agreement is not None:
            raise ValueError("minimum peak agreement applies only to the agreement policy")

    def provenance(self):
        try:
            candidate_version = version("neurokit2") if self.mode != "native" else None
        except PackageNotFoundError as exc:
            raise NeuroKitUnavailable("install the signal-evaluation extra to compare NeuroKit2") from exc
        return {
            "version": "peak-comparison-1", "mode": self.mode, "native": ANALYZER_VERSION,
            "neurokit2_version": candidate_version, "method": "neurokit" if candidate_version else None,
            "edge_exclusion_seconds": EDGE_EXCLUSION_SECONDS,
            "agreement_tolerance_ms": self.agreement_ms, "minimum_agreement": self.minimum_agreement,
            "polarity": "recorded_without_signal_inversion",
        }

    def measure(self, window):
        native = analyze(window)
        if self.mode == "native" or native["raw_quality_status"] != "usable":
            return native
        signal = window.samples * UNIT_TO_MV[window.unit.lower()]
        try:
            peaks = neurokit_peaks(signal, window.fs)
            candidate = publish_measurement(window, peaks, native["raw_quality_assessment"])
        except NeuroKitUnavailable:
            raise
        except (ValueError, RuntimeError, IndexError, FloatingPointError):
            peaks = np.array([], dtype=int)
            candidate = publish_measurement(window, peaks, native["raw_quality_assessment"],
                                            reason="neurokit2_peak_detection_failed")
        native_ok, candidate_ok = (result["quality"] == "usable" for result in (native, candidate))
        native_indices = [peak - window.sample_start for peak in native.get("stream_rpeak_sample_indices", ())]
        matched = sum(1 for _ in match_beats(native_indices, peaks, self.agreement_ms * window.fs / 1000))
        total_peaks = len(native_indices) + len(peaks)
        agreement = 2 * matched / total_peaks if total_peaks and native_ok and candidate_ok else None
        if self.mode == "agreement" and (agreement is None or agreement < self.minimum_agreement):
            selected = publish_measurement(window, np.asarray(native_indices), native["raw_quality_assessment"],
                                           reason="peak_detectors_disagree" if agreement is not None
                                           else "peak_detector_unavailable")
            method = None
        else:
            use_candidate = self.mode == "neurokit2" or (self.mode == "fallback" and not native_ok)
            method, selected = ("neurokit2", candidate) if use_candidate else (ANALYZER_VERSION, native)
        offsets = [peak - window.sample_start for peak in selected.get("stream_rpeak_sample_indices", ())]
        signed = signal[offsets] - np.median(signal) if offsets else np.array([])
        polarity = float(np.mean(signed > 0)) if signed.size else None
        return selected | {
            "peak_comparison": {
                "selected_method": method, "native_peak_count": native["peak_count"],
                "neurokit2_peak_count": candidate["peak_count"], "matched_peaks": matched,
                "peak_agreement": agreement, "native_reason": native["reason"],
                "neurokit2_reason": candidate["reason"], "positive_peak_fraction": polarity,
            },
        }


def add_detector_argument(parser):
    parser.add_argument("--detector", choices=MODES, default="native")
    parser.add_argument("--peak-agreement-ms", type=float, default=80.0)
    parser.add_argument("--minimum-peak-agreement", type=float)
