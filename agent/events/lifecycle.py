"""Operational event revisions and internal notice registration."""

from agent.alerts.lifecycle import AlertLifecycle
from agent.schema import now, stable_id


class OperationalLifecycle:
    def __init__(self, store, profile):
        self.store = store
        self.profile = profile
        self.alerts = AlertLifecycle(store)

    def apply(self, scope, body, active_kind, boundary):
        opened = {event["kind"]: event for event in self.store.open_events(scope)}
        for kind, event in opened.items():
            if boundary:
                self._save(scope, event, body, "interrupted")
            elif kind != active_kind:
                if event["status"] == "candidate":
                    status = "dismissed"
                elif active_kind == "signal_unusable":
                    status = "interrupted"
                else:
                    event["recovery_windows"] += 1
                    status = "resolved" if event["recovery_windows"] >= self.profile.recover_windows else "active"
                self._save(scope, event, body, status)
        if body["gap_since"] is not None:
            event = self._new_event(scope, body, "stream_gap", body["gap_since"])
            event["last_matching_end"] = body["gap_end"]
            event["gap_basis"] = body["gap_basis"]
            self._save(scope, event, body, "recorded", notify=True)
        if active_kind is None:
            return
        event = opened.get(active_kind) if not boundary else None
        if event is None:
            event = self._new_event(scope, body, active_kind, body["start"])
        was_active = event["status"] == "active"
        event["matching_windows"] += 1
        event["recovery_windows"] = 0
        event["last_matching_end"] = body["end"]
        confirmed = event["matching_windows"] >= self.profile.confirm_windows
        self._save(scope, event, body, "active" if confirmed else "candidate", notify=confirmed and not was_active)

    @staticmethod
    def _new_event(scope, body, kind, start):
        return {
            "event_id": stable_id(*scope, kind, body["window_id"]), "kind": kind, "start": start,
            "status": "candidate", "first_window_id": body["window_id"],
            "matching_windows": 0, "recovery_windows": 0,
        }

    def _save(self, scope, event, body, status, *, notify=False):
        event.update(status=status, last_window_id=body["window_id"], observed_until=body["end"])
        self.store.save_event(scope, event)
        if notify:
            alert = {
                "channel": "internal_research_log", "created_at": now(),
                "observed_until": body["end"], "window_id": body["window_id"],
            }
            self.store.save_operational_notice(scope, event["event_id"], alert)
            self.alerts.open_operational(scope, event["event_id"], alert)
