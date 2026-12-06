"""Run acquisition delivery checks and publish changes for patient state."""

import json
from math import isfinite

from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.waveform_delivery_repository import WaveformDeliveryRepository
from agent.schema import now, shift
from agent.trackers.health_state_tracker import project_pending


class WaveformDeliveryMonitor:
    def __init__(self, store, scope, record):
        self.store = store
        self.scope = scope
        self.record = record
        self.repository = WaveformDeliveryRepository(store, scope, record)

    def bind(self, timeout_seconds, time_basis):
        if time_basis != "acquisition":
            raise ValueError("the waveform idle timeout requires acquisition time basis")
        if not isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("waveform idle timeout must be a finite positive number of seconds")
        at = now()
        try:
            if shift(at, timeout_seconds) == at:
                raise ValueError("waveform idle timeout is below clock resolution")
        except OverflowError as exc:
            raise ValueError("waveform idle timeout exceeds the supported clock range") from exc
        self.repository.bind(timeout_seconds, at)

    def poll(self, at=None):
        if not self.repository.due(at or now()):
            return None
        with self.store.transaction(write=True):
            checked_at = at or now()
            interruption = self.repository.detect(checked_at)
            if interruption:
                self._project(interruption, "interrupted", checked_at)
        if interruption:
            project_pending(self.store, self.scope)
        return interruption

    def accept_receipt(self, at, chunk_id):
        interruption = self.repository.recover(at, chunk_id)
        if interruption:
            self._project(interruption, "receiving", interruption["resolved_at"])
        return interruption is not None

    def _project(self, interruption, status, at):
        latest = self.store.latest(self.scope)
        if latest is None or latest["record"] != self.record:
            return
        window = json.loads(latest["body"])
        projection = ProjectionRepository(self.store)
        change, _ = projection.append(
            dict(window, processed_at=at), "waveform_delivery",
            dict(interruption, record_id=self.record, status=status),
            identity=[interruption["interruption_id"], status],
        )
        projection.enqueue(self.scope, change)
