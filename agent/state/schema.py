"""Version 1 monitoring-context snapshots and their value types."""

from dataclasses import asdict, dataclass
from math import isfinite
from typing import Literal, TypedDict


class WaveformDeliveryState(TypedDict):
    record_id: str
    status: Literal["waiting_for_data", "receiving", "timeout_not_evaluated", "interrupted", "monitoring_ended"]
    timeout_seconds: float
    last_new_chunk_at: str | None
    deadline_at: str | None
    interruption_id: str | None
    available_at: str


class _SignalDeliveryContext(TypedDict, total=False):
    waveform_delivery: WaveformDeliveryState


class CurrentSignalState(_SignalDeliveryContext):
    window_id: str
    end: str
    lead: str
    quality: str
    gap_since: str | None


class CurrentPhysiologicalState(TypedDict):
    heart_rate_bpm: float | None
    median_rr_ms: float | None
    source_window_id: str | None
    source_observation_id: str | None
    age_seconds: float | None
    freshness: Literal["fresh", "stale", "unavailable"]


class MeasurementSummary(TypedDict):
    since: str
    until: str
    window_count: int
    contributed_seconds: float
    mean_hr_bpm: float | None
    min_hr_bpm: float | None
    max_hr_bpm: float | None
    contribution_policy: str
    source_window_ids: list[str]


class _HRVFields(TypedDict, total=False):
    sdnn_ms: float | None
    rmssd_ms: float | None


class RRSummary(_HRVFields):
    valid_interval_count: int
    median_rr_ms: float | None


class _ShortWindowFeatures(TypedDict, total=False):
    tachycardia_sample_count: int
    tachycardia_ratio: float | None


class TemporalSummary(MeasurementSummary, _ShortWindowFeatures):
    rr_summary: RRSummary


class TrendSummary(MeasurementSummary):
    status: str


class _AdaptiveBaselineFields(TypedDict, total=False):
    policy: str


class BaselineSummary(MeasurementSummary, _AdaptiveBaselineFields):
    ready: bool
    status: str
    computed_through: str


@dataclass(frozen=True)
class AFBurdenProfile:
    period_seconds: int
    denominator_definition: str = "configured_eligible_duration"
    included_statuses: tuple[str, ...] = ("closed",)
    minimum_coverage_ratio: float = 0

    def __post_init__(self):
        if type(self.period_seconds) is not int or self.period_seconds < 5:
            raise ValueError("AF burden period must be an integer of at least five seconds")
        if self.denominator_definition not in {
            "configured_eligible_duration", "elapsed_monitoring_duration", "valid_monitoring_duration",
        }:
            raise ValueError("unsupported AF burden denominator")
        statuses = self.included_statuses
        allowed = {"closed", "active", "interrupted", "censored"}
        if not isinstance(statuses, (list, tuple)) or not statuses or any(
            not isinstance(status, str) or status not in allowed for status in statuses
        ):
            raise ValueError("AF burden requires at least one supported episode status")
        threshold = self.minimum_coverage_ratio
        if type(threshold) not in (int, float) or not isfinite(threshold) or not 0 <= threshold <= 1:
            raise ValueError("AF burden coverage threshold must be in [0,1]")
        object.__setattr__(self, "included_statuses", tuple(sorted(set(statuses))))


class BurdenMetric(TypedDict):
    af_profile_id: str
    af_profile_version: str
    metric_code: str
    unit: str
    value: float | None
    numerator_seconds: float
    denominator_seconds: float | None
    denominator_definition: str
    period_start_time: str
    period_end_time: str
    included_event_ids: list[str]
    included_event_versions: list[dict]
    excluded_intervals: list[dict]
    coverage_ratio: float
    determinate_rhythm_seconds: float
    quality_status: Literal["complete", "partial", "not_estimable"]
    calculation_method: str
    calculation_version: str
    uncertainty: dict
    evidence_object_id: str
    coverage_decision_watermark: str


class LongTermState(TypedDict):
    baseline: BaselineSummary
    af_burden: float | None
    af_burden_metrics: list[BurdenMetric]


class EventReference(TypedDict):
    event_id: str
    event_type: str
    event_version: int
    status: str


class AFEpisodeReference(TypedDict):
    event_id: str
    event_version: int
    status: str
    profile_id: str
    profile_version: str


class EventSummary(TypedDict):
    episode_refs: list[EventReference]
    recent_event_ids: list[str]
    active_recent_event_ids: list[str]
    af_episode_refs: list[AFEpisodeReference]


class AlertReference(TypedDict):
    alert_id: str
    alert_version: int
    status: str


class AlertSummary(TypedDict):
    alert_refs: list[AlertReference]
    recent_event_ids: list[str]
    active_alert_ids: list[str]
    recent_alert_ids: list[str]
    active_alert_count: int
    unresolved_alert_count: int
    latest_alert_time: str | None
    latest_alert_status: str | None
    source_event_ids: list[str]
    updated_at: str


class SourceReferences(TypedDict):
    through_window_id: str
    coverage_window_ids: list[str]
    event_window_ids: list[str]
    alert_window_ids: list[str]
    af_burden_evidence_ids: list[str]
    af_episode_evidence_ids: list[str]


class DataCoverageSummary(TypedDict):
    period_start_time: str
    period_end_time: str
    expected_duration_seconds: float
    received_duration_seconds: float
    valid_duration_seconds: float
    missing_duration_seconds: float
    unusable_duration_seconds: float
    coverage_ratio: float
    valid_coverage_ratio: float
    total_window_count: int
    valid_window_count: int


UnresolvedItem = Literal["baseline_not_ready", "insufficient_valid_coverage", "latest_signal_unusable",
                         "af_burden_not_estimable", "partial_af_burden_coverage", "waveform_delivery_interrupted"]


@dataclass(frozen=True)
class PatientStateSnapshot:
    snapshot_id: str
    patient_id: str
    monitoring_context_id: str
    snapshot_status: Literal["partial", "complete"]
    as_of_event_time: str
    as_of_availability_time: str
    event_time_watermark: str
    availability_time_watermark: str
    time_domain_id: str
    tracker_version: str
    current_signal_state: CurrentSignalState
    current_physiological_state: CurrentPhysiologicalState
    short_term_state: TemporalSummary
    medium_term_state: TemporalSummary
    long_term_state: LongTermState
    trend: TrendSummary | None
    event_summary: EventSummary
    alert_summary: AlertSummary
    data_coverage: DataCoverageSummary
    unresolved_items: list[UnresolvedItem]
    source_refs: SourceReferences
    schema_version: str = "1.0"
    scope_type: Literal["monitoring_context"] = "monitoring_context"

    def __post_init__(self):
        if self.event_time_watermark > self.as_of_event_time or (
            self.availability_time_watermark > self.as_of_availability_time
        ):
            raise ValueError("snapshot watermark exceeds its as-of time")
        self.validate_coverage(self.data_coverage)
        physiology = self.current_physiological_state
        observed = physiology["source_window_id"] is not None
        fields = (physiology["heart_rate_bpm"], physiology["median_rr_ms"], physiology["age_seconds"])
        if observed and (any(value is None for value in fields) or physiology["age_seconds"] < 0):
            raise ValueError("snapshot physiology requires measurements and nonnegative age")
        if not observed and (any(value is not None for value in fields) or physiology["freshness"] != "unavailable"):
            raise ValueError("snapshot physiology is unavailable without a source window")
        if self.current_signal_state["window_id"] != self.source_refs["through_window_id"]:
            raise ValueError("snapshot signal source and projection anchor disagree")
        if any(ref["event_version"] < 1 for ref in self.event_summary["episode_refs"]):
            raise ValueError("snapshot event references require a positive event version")

    @staticmethod
    def validate_coverage(coverage: DataCoverageSummary):
        valid = coverage["valid_duration_seconds"]
        received = coverage["received_duration_seconds"]
        expected = coverage["expected_duration_seconds"]
        if not all(isfinite(value) for value in (valid, received, expected)) or not (
            0 <= valid <= received + 1e-6 and received <= expected + 1e-6 and expected > 0
        ):
            raise ValueError("invalid snapshot coverage")
        if not 0 <= coverage["valid_window_count"] <= coverage["total_window_count"]:
            raise ValueError("invalid snapshot coverage window count")

    def to_dict(self):
        return asdict(self)
