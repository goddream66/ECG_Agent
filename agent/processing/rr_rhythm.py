"""Versioned, interpretable window screening from native R-peak measurements."""

from dataclasses import asdict, dataclass
from math import isfinite, log2

import numpy as np

from agent.schema import stable_id
from .observations import RhythmObservation


ALGORITHM = "rr-heuristic-1"
ENTROPY_BINS = 16
UNAVAILABLE = "analysis_unavailable"


@dataclass(frozen=True)
class RRProfile:
    method: str = "vitalagent"
    min_rr: int = 5
    rr_min_ms: float = 200.0
    rr_max_ms: float = 2500.0
    regular_cv: float = 0.05
    af_cv: float = 0.06
    af_entropy: float = 0.50
    tpr_min: float = 0.45
    tpr_max: float = 0.80

    def __post_init__(self):
        settings = asdict(self)
        settings.pop("method")
        settings.pop("min_rr")
        if self.method not in ("vitalagent", "gap_aware") or type(self.min_rr) is not int or self.min_rr < 3:
            raise ValueError("invalid RR screening method or minimum interval count")
        if not all(type(value) in (float, int) and isfinite(value) for value in settings.values()):
            raise ValueError("RR profile limits must be finite numbers")
        if not (0 < self.rr_min_ms < self.rr_max_ms and 0 <= self.regular_cv <= self.af_cv
                and 0 <= self.af_entropy < 1 and 0 <= self.tpr_min <= self.tpr_max <= 1):
            raise ValueError("invalid RR screening limits")
        if self.method == "vitalagent" and any(
            value != self.__dataclass_fields__[key].default for key, value in asdict(self).items()
        ):
            raise ValueError("VitalAgent replication uses the original frozen thresholds")

    @property
    def version(self):
        return stable_id(ALGORITHM, asdict(self))

    def producer(self, source):
        return f"rr-heuristic:{self.method}:{source}:{self.version}"


def interval_metrics(rr, profile):
    valid = np.isfinite(rr) & (rr >= profile.rr_min_ms) & (rr <= profile.rr_max_ms)
    accepted = rr[valid]
    if profile.method == "vitalagent":
        neighbors = accepted
        pairs = np.ones(max(0, len(neighbors) - 1), dtype=bool)
    else:
        neighbors = rr
        pairs = valid[:-1] & valid[1:]
    differences = np.diff(neighbors)[pairs]
    triple = pairs[:-1] & pairs[1:]
    turning = ((neighbors[1:-1] > neighbors[:-2]) & (neighbors[1:-1] > neighbors[2:])
               | (neighbors[1:-1] < neighbors[:-2]) & (neighbors[1:-1] < neighbors[2:]))
    entropy = None
    if differences.size:
        counts, _ = np.histogram(differences, bins=ENTROPY_BINS)
        probabilities = counts[counts > 0] / differences.size
        entropy = -float(np.sum(probabilities * np.log2(probabilities))) / log2(ENTROPY_BINS)
        if np.ptp(differences) < 1e-6:
            entropy = 0.0
    sd = float(accepted.std(ddof=0)) if accepted.size else None
    return {
        "valid_rr_count": int(valid.sum()), "invalid_rr_count": int((~valid).sum()),
        "valid_rr_ratio": float(valid.mean()) if valid.size else None, "valid_rr_mask": valid.tolist(),
        "adjacent_difference_count": len(differences), "eligible_turning_point_count": int(triple.sum()),
        "rr_sd_ms": sd, "rr_cv": sd / float(accepted.mean()) if accepted.size else None,
        "rr_rmssd_ms": float(np.sqrt(np.mean(np.square(differences)))) if differences.size else None,
        "delta_rr_entropy": entropy,
        "delta_rr_entropy_max": log2(min(len(differences), ENTROPY_BINS)) / log2(ENTROPY_BINS)
        if differences.size else None,
        "turning_point_ratio": int((turning & triple).sum()) / int(triple.sum()) if triple.any() else None,
    }


def classify(window, measurement, profile):
    if measurement["quality"] != "usable":
        return UNAVAILABLE, measurement.get("reason") or "measurement_unavailable", {}, {}, []
    peaks = measurement.get("stream_rpeak_sample_indices") or []
    if not peaks:
        return UNAVAILABLE, "rpeak_samples_unavailable", {}, {}, []
    if any(type(peak) is not int or not window["sample_start"] <= peak < window["sample_end"] for peak in peaks
           ) or any(left >= right for left, right in zip(peaks, peaks[1:])):
        raise ValueError("invalid_committed_rpeak_samples")
    rr = np.diff(peaks) * (1000 / window["sampling_rate_hz"])
    # The reproduction analyzes the rounded RR measurements published by the native producer.
    if profile.method == "vitalagent":
        rr = np.round(rr, 3)
    features = interval_metrics(rr, profile)
    if features["valid_rr_count"] < profile.min_rr:
        return UNAVAILABLE, "insufficient_valid_rr", features, {}, peaks
    cv, entropy, tpr = (features[key] for key in ("rr_cv", "delta_rr_entropy", "turning_point_ratio"))
    gates = {
        "af_cv": cv > profile.af_cv, "af_entropy": entropy is not None and entropy > profile.af_entropy,
        "af_turning_point_ratio": tpr is not None and profile.tpr_min <= tpr <= profile.tpr_max,
        "regular_cv": cv < profile.regular_cv,
    }
    if all(gates[key] for key in ("af_cv", "af_entropy", "af_turning_point_ratio")):
        return "AF_suspected", "rr_af_criteria_met", features, gates, peaks
    if gates["regular_cv"]:
        return "non_AF_or_other", "regular_rr", features, gates, peaks
    if profile.method == "gap_aware" and (
        tpr is None or features["delta_rr_entropy_max"] is None
        or features["delta_rr_entropy_max"] <= profile.af_entropy
    ):
        return UNAVAILABLE, "insufficient_contiguous_rr_evidence", features, gates, peaks
    return "indeterminate", "rr_af_criteria_not_met", features, gates, peaks


def rr_observation(window, measurement, source_id, source_available_at, profile, source, *, supersedes=None):
    producer = profile.producer(source)
    status = "success"
    try:
        label, reason, features, gates, peaks = classify(window, measurement, profile)
    except (ValueError, FloatingPointError) as exc:
        status, label, reason, features, gates, peaks = "failed", None, str(exc), {}, {}, []
    quality = "unknown" if label in (None, UNAVAILABLE) else measurement["quality"]
    return RhythmObservation(
        stable_id(producer, window["window_id"], source_id), window["window_id"], producer, profile.version,
        quality, label=label, status=status, supersedes=supersedes, required_input_end_sample=window["sample_end"],
        provenance={
            "algorithm": ALGORITHM, "config": asdict(profile), "reason": reason, "features": features,
            "criteria": gates, "peak_samples": peaks, "measurement_observation_id": source_id,
            "measurement_source_available_at": source_available_at,
            "measurement_method": measurement.get("revision_provenance", {}).get("method", window["analyzer_version"]),
            "window_sample_interval": [window["sample_start"], window["sample_end"]],
        },
    )
