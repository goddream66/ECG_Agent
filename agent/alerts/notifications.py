"""Dispatch alert notifications to a local, idempotent simulator."""

import json
import sqlite3

from agent.repositories.alert_delivery_repository import AlertDeliveryRepository
from .schema import AlertRecord


class SimulatedNotificationAdapter:
    def __init__(self, store):
        self.store = store
        self.repository = AlertDeliveryRepository(store)

    def deliver(self, scope, notification):
        with self.store.transaction(write=True):
            self.repository.simulated_receipt(scope, notification)


class AlertNotificationDispatcher:
    def __init__(self, store, adapter=None):
        self.store = store
        self.repository = AlertDeliveryRepository(store)
        self.adapter = adapter if adapter is not None else SimulatedNotificationAdapter(store)

    def drain(self, scope, *, limit):
        self._validate_limit(limit)
        result = {"delivered": 0, "failed": 0}
        for row in self.repository.pending(scope, limit):
            alert = AlertRecord(**json.loads(row["body"]))
            notification = self.repository.message(row["delivery_id"], alert)
            error = None
            try:
                self.adapter.deliver(scope, notification)
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                error = str(exc) or type(exc).__name__
            # Keep the receiver write separate so a retry after an interrupted
            # acknowledgement exercises the same idempotency contract.
            with self.store.transaction(write=True):
                if self.repository.record_result(scope, row["delivery_id"], error=error):
                    result["failed" if error is not None else "delivered"] += 1
            if error is not None:
                # Resume at the earliest pending version on the next run.
                break
        return result | {"pending": self.repository.count_pending(scope)}

    def audit(self, scope, *, alert_id=None, limit=100):
        self._validate_limit(limit)
        with self.store.transaction():
            return self.repository.audit(scope, alert_id, limit)

    @staticmethod
    def _validate_limit(limit):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("notification limit must be between 1 and 1000")
