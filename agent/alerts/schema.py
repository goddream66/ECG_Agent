"""Versioned internal alerts with scoped source references."""

from dataclasses import asdict, dataclass


ACTIVE_ALERT_STATUSES = frozenset({"open", "acknowledged", "under_review", "action_recorded"})


TRANSITIONS = {
    "open": {"acknowledged", "resolved", "dismissed", "retracted"},
    "acknowledged": {"under_review", "resolved", "dismissed", "retracted"},
    "under_review": {"action_recorded", "dismissed", "retracted"},
    "action_recorded": {"under_review", "resolved", "dismissed", "retracted"},
    "resolved": {"closed", "retracted"},
    "dismissed": {"closed", "retracted"},
    "closed": {"retracted"},
    "retracted": set(),
}


REVIEW_ACTIONS = {"review", "acknowledge", "investigate", "monitor"}
DELIVERY_MODES = frozenset({"internal_only", "simulated"})
ALERT_PRIORITY_ORDER = {priority: rank for rank, priority in enumerate(("P0", "P1", "P2", "P3", "informational"))}


def higher_priority(target, current):
    return ALERT_PRIORITY_ORDER[target] < ALERT_PRIORITY_ORDER[current]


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
    priority: str = "informational"
    target_alert_id: str | None = None

    def __post_init__(self):
        if self.requested_action not in REVIEW_ACTIONS or self.delivery_mode not in DELIVERY_MODES:
            raise ValueError("invalid alert request action or delivery mode")
        if self.priority not in ALERT_PRIORITY_ORDER or (
            self.target_alert_id is not None and (
                not isinstance(self.target_alert_id, str) or not self.target_alert_id.strip()
            )
        ):
            raise ValueError("invalid alert request priority or escalation target")
        if not self.evidence_refs:
            raise ValueError("an alert request must reference its evidence")
        if self.target_alert_id is not None:
            if len(self.evidence_refs) != 1 or not isinstance(self.evidence_refs[0], dict):
                raise ValueError("an escalation requires one event version reference")
            ref = self.evidence_refs[0]
            if (not isinstance(ref.get("event_id"), str) or not ref["event_id"]
                    or type(ref.get("event_version")) is not int or ref["event_version"] < 1):
                raise ValueError("an escalation requires one event version reference")

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class AlertAction:
    description: str
    actor: str
    recorded_at: str
    review: dict | None = None

    def __post_init__(self):
        if not all(isinstance(value, str) and value.strip() for value in (self.description, self.actor, self.recorded_at)):
            raise ValueError("recorded alert action requires a description, actor and time")
        if self.review is not None and (
            not isinstance(self.review, dict)
            or not all(isinstance(self.review.get(key), str) and self.review[key].strip() for key in ("task_id", "review_id"))
            or type(self.review.get("review_revision")) is not int or self.review["review_revision"] < 1
        ):
            raise ValueError("invalid alert action review reference")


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
    recorded_action: dict | None = None
    decision_watermark: str | None = None
    priority_change: dict | None = None

    def __post_init__(self):
        if self.alert_version < 1 or self.status not in TRANSITIONS:
            raise ValueError("invalid alert version or status")
        if self.delivery_mode not in DELIVERY_MODES:
            raise ValueError("unsupported alert delivery mode")
        if self.priority not in ALERT_PRIORITY_ORDER:
            raise ValueError("invalid alert workflow priority")
        if not self.evidence_refs:
            raise ValueError("an alert must reference its evidence")
        if self.status == "action_recorded" and self.recorded_action is None:
            raise ValueError("alert status action_recorded requires a recorded action")
        if self.recorded_action is not None:
            AlertAction(**self.recorded_action)

    @property
    def scope(self):
        return self.patient_id, self.monitoring_context_id

    def reference(self):
        return {"alert_id": self.alert_id, "alert_version": self.alert_version, "status": self.status}

    def to_dict(self):
        result = asdict(self)
        for key in ("recorded_action", "decision_watermark", "priority_change"):
            if result[key] is None:
                result.pop(key)
        return result
