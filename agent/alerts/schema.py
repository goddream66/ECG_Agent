"""Versioned internal alerts with scoped source references."""

from dataclasses import asdict, dataclass


TRANSITIONS = {
    "open": {"acknowledged", "resolved", "dismissed", "retracted"},
    "acknowledged": {"resolved", "dismissed", "retracted"},
    "resolved": {"retracted"},
    "dismissed": {"retracted"},
    "retracted": set(),
}


REVIEW_ACTIONS = {"review", "acknowledge", "investigate", "monitor"}


@dataclass(frozen=True)
class AlertRequest:
    request_id: str
    trigger_id: str
    patient_id: str
    monitoring_context_id: str
    alert_type: str
    event_time: str
    source_window_id: str
    evidence_refs: list[dict]
    requested_action: str
    created_at: str
    delivery_mode: str = "internal_only"

    def __post_init__(self):
        if self.requested_action not in REVIEW_ACTIONS or self.delivery_mode not in ("internal_only", "simulated"):
            raise ValueError("invalid alert request action or delivery mode")
        if not self.evidence_refs:
            raise ValueError("an alert request must reference its evidence")

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class AlertRecord:
    alert_id: str
    alert_version: int
    patient_id: str
    monitoring_context_id: str
    alert_type: str
    status: str
    priority: str
    delivery_mode: str
    event_time: str
    available_at: str
    source_window_id: str
    evidence_refs: list[dict]
    trigger_refs: list[str]
    actor: str
    reason: str
    schema_version: str = "1.0"

    def __post_init__(self):
        if self.alert_version < 1 or self.status not in TRANSITIONS:
            raise ValueError("invalid alert version or status")
        if self.delivery_mode not in ("internal_only", "simulated"):
            raise ValueError("unsupported alert delivery mode")
        if not self.evidence_refs:
            raise ValueError("an alert must reference its evidence")

    @property
    def scope(self):
        return self.patient_id, self.monitoring_context_id

    def reference(self):
        return {"alert_id": self.alert_id, "alert_version": self.alert_version, "status": self.status}

    def to_dict(self):
        return asdict(self)
