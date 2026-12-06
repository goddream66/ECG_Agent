"""Window-level AF evidence contracts and deterministic detection."""

from dataclasses import asdict, dataclass
from math import isfinite

from agent.processing.observations import RhythmObservation
from agent.schema import stable_id
from agent.state.schema import AFBurdenProfile
from .temporal_cells import CELL_SECONDS, TemporalCellProfile


@dataclass(frozen=True)
class AFProfile:
    profile_id: str
    version: str
    activation_windows: int
    activation_seconds: float
    termination_windows: int
    termination_seconds: float
    stability_seconds: float
    activation_coverage: float = 1.0
    termination_coverage: float = 1.0
    mode: str = "label"
    score_semantics: str | None = None
    score_threshold: float | None = None
    producer: str | None = None
    producer_version: str | None = None
    allow_caution: bool = False
    allowed_lateness_seconds: float = 0
    allow_reopen: bool = True
    allowed_producers: tuple[tuple[str, str], ...] = ()
    temporal_cells: TemporalCellProfile | None = None
    af_burden: AFBurdenProfile | None = None
    minimum_episode_duration_seconds: float = 0

    def __post_init__(self):
        if isinstance(self.temporal_cells, dict):
            object.__setattr__(self, "temporal_cells", TemporalCellProfile(**self.temporal_cells))
        if self.temporal_cells is not None and not isinstance(self.temporal_cells, TemporalCellProfile):
            raise ValueError("temporal_cells must be a fusion profile")
        if isinstance(self.af_burden, dict):
            object.__setattr__(self, "af_burden", AFBurdenProfile(**self.af_burden))
        if self.af_burden is not None and (
            not isinstance(self.af_burden, AFBurdenProfile) or self.temporal_cells is None
        ):
            raise ValueError("AF burden requires a burden policy and Temporal Cells")
        if self.temporal_cells and self.temporal_cells.fusion == "calibrated_probability" and (
            self.mode != "score" or self.score_semantics != "af_probability"
        ):
            raise ValueError("calibrated cell fusion requires the af_probability score contract")
        if not self.profile_id or not self.version:
            raise ValueError("AF profile ID and version are required")
        for value in (self.activation_windows, self.termination_windows):
            if type(value) is not int or value < 1:
                raise ValueError("confirmation counts must be positive integers")
        for value in (self.activation_seconds, self.termination_seconds, self.stability_seconds,
                      self.allowed_lateness_seconds, self.minimum_episode_duration_seconds):
            if type(value) not in (float, int) or not isfinite(value) or value < 0:
                raise ValueError("durations must be finite and nonnegative")
        for value in (self.activation_coverage, self.termination_coverage):
            if type(value) not in (float, int) or not 0 < value <= 1:
                raise ValueError("coverage must be in (0, 1]")
        if self.mode not in ("label", "score"):
            raise ValueError("AF detection mode must be label or score")
        declared = (self.producer, self.producer_version)
        if declared != (None, None) and not all(isinstance(value, str) and value.strip() for value in declared):
            raise ValueError("producer ID and version must be declared together")
        if not isinstance(self.allowed_producers, (tuple, list)) or any(
            not isinstance(pair, (tuple, list)) or len(pair) != 2
            or not all(isinstance(value, str) and value.strip() for value in pair)
            for pair in self.allowed_producers
        ):
            raise ValueError("allowed_producers must contain producer ID and version pairs")
        if self.allowed_producers and (self.mode != "label" or self.producer is not None):
            raise ValueError("allowed_producers requires label mode with no single producer")
        object.__setattr__(self, "allowed_producers", tuple(sorted({tuple(pair) for pair in self.allowed_producers})))
        if self.mode == "score" and not (
            self.producer and self.producer_version and self.score_semantics
            and type(self.score_threshold) in (int, float) and isfinite(self.score_threshold)
        ):
            raise ValueError("score mode requires a producer, version, semantics and frozen threshold")

    @property
    def key(self):
        settings = asdict(self)
        # Preserve the identity of profiles saved before these options were introduced.
        if not self.allowed_lateness_seconds:
            settings.pop("allowed_lateness_seconds")
        if self.allow_reopen is True:
            settings.pop("allow_reopen")
        if not self.allowed_producers:
            settings.pop("allowed_producers")
        if self.temporal_cells is None:
            settings.pop("temporal_cells")
        elif not self.temporal_cells.max_bridge_indeterminate_seconds:
            settings["temporal_cells"].pop("max_bridge_indeterminate_seconds")
        if not self.minimum_episode_duration_seconds:
            settings.pop("minimum_episode_duration_seconds")
        if self.af_burden is None:
            settings.pop("af_burden")
        return stable_id(settings)



def assess(window, observations, profile):
    allowed = profile.allowed_producers
    if profile.producer is not None:
        allowed = ((profile.producer, profile.producer_version),)
    eligible = [item for item in observations if not allowed or (item.producer, item.producer_version) in allowed]
    active = [item for item in eligible if item.status != "retracted"]
    qualities = {"usable", "usable_with_caution"} if profile.allow_caution else {"usable"}
    labels = set()
    probability = None
    for item in active:
        if item.status != "success" or item.quality not in qualities:
            continue
        if profile.mode == "label":
            if item.label is not None:
                labels.add(item.label)
        elif (
            item.score_semantics == profile.score_semantics and item.score is not None
        ):
            if profile.temporal_cells and profile.temporal_cells.fusion == "calibrated_probability":
                if not 0 <= item.score <= 1:
                    continue
                probability = item.score
            labels.add("AF_suspected" if item.score >= profile.score_threshold else "non_AF_or_other")
    measurement = window["measurement"]
    if measurement.get("raw_quality_status", measurement["quality"]) not in qualities:
        status, reason = "not_evaluable", "signal_quality"
    elif "indeterminate" in labels or {"AF_suspected", "non_AF_or_other"} <= labels:
        status, reason = "indeterminate", "ambiguous_or_conflicting_rhythm"
    elif "AF_suspected" in labels:
        status, reason = "candidate", "primary_rhythm_support"
    elif "non_AF_or_other" in labels:
        status, reason = "not_candidate", "eligible_primary_rhythm_negative"
    elif any(item.status == "failed" for item in active):
        status, reason = "failed", "rhythm_processing_failed"
    else:
        status, reason = "not_evaluable", "missing_eligible_primary_rhythm"
    ids = sorted(item.observation_id for item in eligible)
    assessment_id = stable_id("af-assessment-v1", window["window_id"], profile.key, ids, status, reason)
    cell_fields = {}
    if profile.temporal_cells:
        step = window["sampling_rate_hz"] * CELL_SECONDS
        if not step.is_integer():
            raise ValueError("temporal cells require an integer number of source samples per five seconds")
        cell_fields = {"af_probability": probability, "stride_samples": int(step)}
    return {
        **cell_fields, "assessment_id": assessment_id, "window_id": window["window_id"], "status": status,
        "reason": reason, "observation_ids": ids, "start": window["start"], "end": window["end"],
        "candidate_id": stable_id("af-candidate-v1", assessment_id) if status == "candidate" else None,
        "stream_key": [window["record_id"], window.get("stream_segment_id"), window["lead"], window["time_basis"]],
        "sample_start": window["sample_start"], "gap": window["gap_since"] is not None,
    }
