"""The event contract shared by state projection, queries and rule evaluation."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class EventEpisode:
    event_id: str
    event_type: str
    patient_id: str
    monitoring_context_id: str
    event_time_start: str
    event_time_end: str | None
    availability_time: str
    time_domain_id: str
    status: str
    event_version: int
    evidence_refs: tuple[str, ...]
    source_window_refs: tuple[str, ...]
    boundary_semantics: str
    confidence_assessment: dict | None
    detector_id: str
    detector_version: str
    provenance: dict
    payload: dict
    schema_version: str = "1.0"

    def __post_init__(self):
        if self.event_version < 1 or not self.source_window_refs:
            raise ValueError("an event requires a positive version and source windows")
        if self.event_time_end is not None and self.event_time_end < self.event_time_start:
            raise ValueError("event interval ends before it starts")

    def reference(self):
        return {"event_id": self.event_id, "event_version": self.event_version,
                "event_type": self.event_type, "status": self.status}

    def to_dict(self):
        result = asdict(self)
        result["evidence_refs"] = list(self.evidence_refs)
        result["source_window_refs"] = list(self.source_window_refs)
        return result
