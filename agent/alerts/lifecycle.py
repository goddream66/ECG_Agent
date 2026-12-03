"""Create internal alerts and advance their independent review status."""

from dataclasses import replace

from agent.repositories.alert_repository import AlertRepository
from agent.repositories.event_repository import EventRepository
from agent.schema import now
from .schema import AlertRecord, TRANSITIONS


class AlertLifecycle:
    def __init__(self, store):
        self.store = store
        self.repository = AlertRepository(store)

    def open_operational(self, scope, event_id, notice):
        episode = EventRepository(self.store).get(scope, event_id, notice["observed_until"], notice["created_at"])
        if episode is None:
            raise ValueError("operational alert requires a committed event version")
        alert = AlertRecord(
            alert_id=f"operational:{event_id}", alert_version=1,
            patient_id=scope[0], monitoring_context_id=scope[1], alert_type=episode.event_type,
            status="open", priority="informational", delivery_mode="internal_only",
            event_time=notice["observed_until"], available_at=notice["created_at"],
            source_window_id=notice["window_id"],
            evidence_refs=[{"event_id": event_id, "event_version": episode.event_version}],
            trigger_refs=[], actor="operational_monitor", reason="operational_monitoring_threshold",
        )
        self.repository.append(alert)

    def drain_requests(self, scope):
        count = 0
        while True:
            with self.store.transaction(write=True):
                request = self.repository.pending(scope)
                if request is None:
                    return count
                alert = AlertRecord(
                    alert_id=f"requested:{request.request_id}", alert_version=1,
                    patient_id=request.patient_id, monitoring_context_id=request.monitoring_context_id,
                    alert_type=request.alert_type, status="open", priority="informational",
                    delivery_mode=request.delivery_mode, event_time=request.event_time, available_at=now(),
                    source_window_id=request.source_window_id, evidence_refs=request.evidence_refs,
                    trigger_refs=[request.trigger_id], actor="rule_engine", reason=request.requested_action,
                )
                self.repository.append(alert)
                self.repository.complete(scope, request.request_id)
                count += 1

    def transition(self, scope, alert_id, expected_version, status, *, actor, reason):
        if not all(isinstance(value, str) and value.strip() for value in (actor, reason)):
            raise ValueError("alert transition requires an actor and a reason")
        with self.store.transaction(write=True):
            current = self.repository.get(scope, alert_id)
            if current is None:
                raise ValueError("alert is outside the monitoring scope or missing")
            if current.alert_version == expected_version + 1 and (
                current.status, current.actor, current.reason
            ) == (status, actor, reason):
                return current
            if current.alert_version != expected_version:
                raise ValueError("alert version changed")
            if status not in TRANSITIONS[current.status]:
                raise ValueError("invalid alert status transition")
            alert = replace(current, alert_version=expected_version + 1, status=status,
                            available_at=now(), actor=actor, reason=reason)
            self.repository.append(alert)
            return alert
