"""Normalized rhythm evidence produced by the processing layer."""

from dataclasses import dataclass
from math import isfinite

@dataclass(frozen=True)
class RhythmObservation:
    observation_id: str
    window_id: str
    producer: str
    producer_version: str
    quality: str
    label: str | None = None
    score: float | None = None
    score_semantics: str | None = None
    status: str = "success"
    supersedes: str | None = None
    required_input_end_sample: int | None = None
    provenance: dict | None = None

    def __post_init__(self):
        for value in (self.observation_id, self.window_id, self.producer, self.producer_version):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("rhythm observation requires IDs and producer provenance")

        if self.provenance is not None and not isinstance(self.provenance, dict):
            raise ValueError("rhythm observation provenance must be an object")
        if self.quality not in ("usable", "usable_with_caution", "unusable", "unknown"):
            raise ValueError("invalid rhythm quality")
        if self.label not in (None, "AF_suspected", "non_AF_or_other", "indeterminate", "analysis_unavailable"):
            raise ValueError("invalid rhythm label")
        guard = self.required_input_end_sample
        if guard is not None and (type(guard) is not int or guard < 0):
            raise ValueError("required_input_end_sample must be a nonnegative integer")
        if self.status not in ("success", "failed", "retracted"):
            raise ValueError("invalid rhythm observation status")
        if self.score is not None and (
            type(self.score) not in (int, float) or not isfinite(self.score)
        ):
            raise ValueError("rhythm score must be finite")
