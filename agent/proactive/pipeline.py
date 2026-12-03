"""Compatibility facade for the proactive monitoring entry point."""

from agent.events.lifecycle import OperationalLifecycle
from agent.ingestion.service import WindowIngestionService
from agent.processing.pipeline_orchestrator import analyze
from agent.reviews.dispatcher import drain_reviews

__all__ = ["ProactiveEngine", "drain_reviews"]


class ProactiveEngine:
    def __init__(self, store, profile):
        self.store = store
        self.profile = profile
        self.ingestion = WindowIngestionService(store, profile)
        self.lifecycle = OperationalLifecycle(store, profile)
        self.profile_json = self.ingestion.profile_json

    def ingest(self, window, *, source, cursor):
        return self.ingestion.ingest(window, source=source, cursor=cursor, analyzer=analyze,
                                     commit_events=self._update_events)

    def _update_events(self, scope, body, active_kind, boundary):
        self.lifecycle.apply(scope, body, active_kind, boundary)
