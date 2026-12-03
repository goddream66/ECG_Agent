"""Evidence linked to a committed source window."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class EvidenceEnvelope:
    object_id: str
    object_type: str
    patient_id: str
    monitoring_context_id: str
    event_time_start: str
    event_time_end: str
    time_domain_id: str
    availability_time: str
    source_window_ids: list[str]
    producer_name: str
    producer_version: str
    payload_hash: str
    payload: dict
    created_at_utc: str
    schema_version: str = "1.0"

    def __post_init__(self):
        if not self.source_window_ids or self.event_time_start > self.event_time_end:
            raise ValueError("invalid evidence source interval")
        if self.availability_time > self.created_at_utc:
            raise ValueError("evidence availability cannot be later than creation")

    def to_dict(self):
        return asdict(self)
