"""Create internal alerts and advance their independent review status."""

from dataclasses import asdict, replace

from agent.repositories.alert_repository import AlertRepository
from agent.repositories.event_repository import EventRepository
from agent.repositories.task_repository import TaskRepository
from agent.schema import now
from .schema import ACTIVE_ALERT_STATUSES, ALERT_PRIORITY_ORDER, AlertAction, AlertRecord, TRANSITIONS, higher_priority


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
        return self.apply_pending(scope)["alerts_created"]

    def apply_pending(self, scope):
        result = {"alerts_created": 0, "alerts_escalated": 0}
        while True:
            with self.store.transaction(write=True):
                request = self.repository.pending(scope)
                if request is None:
                    return result
                if request.target_alert_id is not None:
                    result["alerts_escalated"] += self._apply_escalation(scope, request)
                    continue
                alert = AlertRecord(
                    alert_id=f"requested:{request.request_id}", alert_version=1,
                    patient_id=request.patient_id, monitoring_context_id=request.monitoring_context_id,
                    alert_type=request.alert_type, status="open", priority=request.priority,
                    delivery_mode=request.delivery_mode, event_time=request.event_time, available_at=now(),
                    source_window_id=request.source_window_id, evidence_refs=request.evidence_refs,
                    trigger_refs=[request.trigger_id], actor="rule_engine", reason=request.requested_action,
                )
                self.repository.append(alert)
                self.repository.complete(scope, request.request_id)
                result["alerts_created"] += 1

    def _apply_escalation(self, scope, request):
        alert = self.repository.get(scope, request.target_alert_id)
        if alert is None or alert.status not in ACTIVE_ALERT_STATUSES:
            self.repository.complete(scope, request.request_id, cancelled=True, reason="target_alert_inactive")
            return False
        if not higher_priority(request.priority, alert.priority):
            self.repository.complete(scope, request.request_id, reason="priority_already_met")
            return False
        expected, = request.evidence_refs
        matching_event = any(ref.get("event_id") == expected.get("event_id") for ref in alert.evidence_refs)
        episode = EventRepository(self.store).get(scope, expected["event_id"], "~", now()) if matching_event else None
        if episode is None or episode.event_version != expected["event_version"] or episode.status in ("retracted", "superseded"):
            self.repository.complete(scope, request.request_id, cancelled=True, reason="escalation_evidence_superseded")
            return False
        window = self.store.window(request.source_window_id)
        if (window is None or (window["patient"], window["stream"]) != scope
                or (window["id"] not in episode.source_window_refs and window["id"] not in (
                    episode.payload.get("anchor_window_id"), episode.payload.get("last_window_id")
                )) or window["end"] > request.event_time):
            self.repository.complete(scope, request.request_id, cancelled=True, reason="escalation_source_window_invalid")
            return False
        revision = self._priority_revision(alert, request.priority, "rule_engine", request.requested_action,
                                           request=request)
        self.repository.append(revision)
        self.repository.complete(scope, request.request_id, reason="priority_raised")
        return True

    def escalate(self, scope, alert_id, expected_version, priority, *, actor, reason):
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected alert version must be a positive integer")
        if priority not in ALERT_PRIORITY_ORDER:
            raise ValueError("unsupported alert workflow priority")
        if not all(isinstance(value, str) and value.strip() for value in (actor, reason)):
            raise ValueError("alert escalation requires an actor and a reason")
        with self.store.transaction(write=True):
            alert = self.repository.get(scope, alert_id)
            if alert is None:
                raise ValueError("alert is outside the monitoring scope or missing")
            if alert.alert_version != expected_version:
                written = self.repository.get(scope, alert_id, version=expected_version + 1)
                if written and written.priority_change and written.priority_change["source"] == "manual" and (
                    written.priority, written.actor, written.reason
                ) == (priority, actor, reason):
                    return written
                raise ValueError("alert version changed")
            if alert.status not in ACTIVE_ALERT_STATUSES:
                raise ValueError("only an active alert can be escalated")
            if not higher_priority(priority, alert.priority):
                raise ValueError("the new priority must be higher than the current alert priority")
            revision = self._priority_revision(alert, priority, actor, reason)
            self.repository.append(revision)
            return revision

    @staticmethod
    def _priority_revision(alert, priority, actor, reason, *, request=None):
        evidence = list(alert.evidence_refs)
        triggers = list(alert.trigger_refs)
        watermark = alert.decision_watermark
        change = {"previous_priority": alert.priority, "source": "manual", "clinical_urgency": "not_assessed"}
        if request:
            watermark = max(watermark or alert.event_time, request.event_time)
            if request.trigger_id not in triggers:
                triggers.append(request.trigger_id)
            ref, = request.evidence_refs
            if not any(all(item.get(key) == value for key, value in ref.items()) for item in evidence):
                evidence.append(ref | {"source_window_id": request.source_window_id})
            change.update(source="rule", request_id=request.request_id, trigger_id=request.trigger_id,
                          event_time=request.event_time, source_window_id=request.source_window_id)
        return replace(alert, alert_version=alert.alert_version + 1, priority=priority,
                       available_at=now(), actor=actor, reason=reason, evidence_refs=evidence,
                       trigger_refs=triggers, decision_watermark=watermark, priority_change=change)

    def transition(self, scope, alert_id, expected_version, status, *, actor, reason,
                   action_taken=None, review_task_id=None, review_revision=None):
        if not all(isinstance(value, str) and value.strip() for value in (actor, reason)):
            raise ValueError("alert transition requires an actor and a reason")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected alert version must be a positive integer")
        if (review_task_id is None) != (review_revision is None) or (
            review_revision is not None and (type(review_revision) is not int or review_revision < 1)
        ):
            raise ValueError("alert action review requires a task ID and positive review revision")
        if status != "action_recorded" and any(
            value is not None for value in (action_taken, review_task_id, review_revision)
        ):
            raise ValueError("action details are only accepted when recording an action")
        with self.store.transaction(write=True):
            current = self.repository.get(scope, alert_id)
            if current is None:
                raise ValueError("alert is outside the monitoring scope or missing")
            matches_version = current.alert_version == expected_version
            target = current if matches_version else self.repository.get(scope, alert_id, version=expected_version + 1)
            if not matches_version and (target is None or target.priority_change is not None or (
                target.status, target.actor, target.reason
            ) != (status, actor, reason)):
                raise ValueError("alert version changed")
            if matches_version and status not in TRANSITIONS[current.status]:
                raise ValueError("invalid alert status transition")
            available_at = now() if matches_version else target.available_at
            action = target.recorded_action
            if status == "action_recorded":
                action = self._record_action(target, actor, available_at, action_taken, review_task_id, review_revision)
            if not matches_version:
                if target.recorded_action != action:
                    raise ValueError("alert version changed")
                return target
            alert = replace(current, alert_version=expected_version + 1, status=status,
                            available_at=available_at, actor=actor, reason=reason, recorded_action=action, priority_change=None)
            self.repository.append(alert)
            return alert

    def _record_action(self, alert, actor, at, description, task_id, revision):
        reference = None
        if task_id is not None:
            review = TaskRepository(self.store).scoped_review(alert.scope, task_id, revision)
            if review is None or review["reviewed_at"] > at or review["reviewed_event_id"] is None or not any(
                ref.get("event_id") == review["reviewed_event_id"] and
                ref.get("event_version") == review["reviewed_event_version"] for ref in alert.evidence_refs
            ):
                raise ValueError("the referenced review does not cover this alert's event version")
            reference = {"task_id": task_id, "review_revision": revision, "review_id": review["review_id"]}
            if description is None:
                description = review["feedback"]["action_taken"]
        return asdict(AlertAction(description, actor, at, reference))
