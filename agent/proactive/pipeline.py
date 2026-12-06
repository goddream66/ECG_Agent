"""Compatibility facade for the proactive monitoring entry point."""

from agent.events.lifecycle import OperationalLifecycle
from agent.ingestion.service import WindowIngestionService
from agent.processing.pipeline_orchestrator import analyze
from agent.reviews.dispatcher import drain_reviews
from .specialty_monitor import SpecialtyMonitor, apply_specialty_alerts

__all__ = ["ProactiveEngine", "drain_reviews"]


class ProactiveEngine:
    def __init__(self, store, profile):
        self.store = store
        self.profile = profile
        self.ingestion = WindowIngestionService(store, profile)
        self.lifecycle = OperationalLifecycle(store, profile)
        self.specialty = SpecialtyMonitor(store, profile.specialty) if profile.specialty is not None else None
        self.profile_json = self.ingestion.profile_json

    def _update_events(self, scope, body, active_kind, boundary):
        self.lifecycle.apply(scope, body, active_kind, boundary)

    def recover_specialty_alerts(self, scope):
        if self.specialty is not None and self.specialty.profile.alerts:
            apply_specialty_alerts(self.store, scope)

    def ingest(self, window, *, source, cursor):
        specialty_event = False

        def commit_events(scope, body, active_kind, boundary):
            nonlocal specialty_event
            self._update_events(scope, body, active_kind, boundary)
            if self.specialty is not None:
                specialty_event = self.specialty.process(scope, body, window, boundary)

        inserted = self.ingestion.ingest(window, source=source, cursor=cursor, analyzer=analyze, commit_events=commit_events)
        if specialty_event:
            self.recover_specialty_alerts((window.patient_id, window.stream_id))
        return inserted
