"""Persist version-scoped notification work and simulator receipts."""

import json

from agent.alerts.schema import AlertRecord
from agent.repositories.projection_repository import payload_hash
from agent.schema import encode, now


class AlertDeliveryRepository:
    def __init__(self, store):
        self.db = store.db

    def enqueue(self, alert):
        if alert.delivery_mode != "simulated":
            return
        delivery_id = f"simulated:{alert.alert_id}:{alert.alert_version}"
        self.db.execute(
            """INSERT INTO alert_delivery_outbox(delivery_id,patient,stream,alert_id,alert_version,queued_at)
               VALUES (?,?,?,?,?,?)""",
            (delivery_id, *alert.scope, alert.alert_id, alert.alert_version, alert.available_at),
        )

    def pending(self, scope, limit):
        return self.db.execute(
            """SELECT o.delivery_id,o.alert_id,o.alert_version,v.body
               FROM alert_delivery_outbox o JOIN alert_versions v USING(alert_id,alert_version)
               WHERE o.patient=? AND o.stream=? AND v.patient=o.patient AND v.stream=o.stream
                 AND o.dispatched_at IS NULL
               ORDER BY o.queued_at,o.alert_id,o.alert_version LIMIT ?""", (*scope, limit),
        ).fetchall()

    def count_pending(self, scope):
        return self.db.execute(
            """SELECT count(*) FROM alert_delivery_outbox
               WHERE patient=? AND stream=? AND dispatched_at IS NULL""", scope,
        ).fetchone()[0]

    def simulated_receipt(self, scope, notification):
        delivery_id = notification["delivery_id"]
        row = self.db.execute(
            """SELECT o.alert_id,o.alert_version,v.body FROM alert_delivery_outbox o
               JOIN alert_versions v USING(alert_id,alert_version)
               WHERE o.delivery_id=? AND o.patient=? AND o.stream=?""", (delivery_id, *scope),
        ).fetchone()
        if row is None:
            raise ValueError("notification is outside the monitoring scope")
        alert = AlertRecord(**json.loads(row["body"]))
        if alert.scope != scope or alert.delivery_mode != "simulated" or notification != self.message(delivery_id, alert):
            raise ValueError("notification disagrees with the committed simulated alert")
        digest = payload_hash(notification)
        self.db.execute(
            """INSERT OR IGNORE INTO simulated_alert_receipts VALUES (?,?,?,?)""",
            (delivery_id, now(), digest, encode(notification)),
        )
        receipt = self.db.execute(
            "SELECT payload_hash FROM simulated_alert_receipts WHERE delivery_id=?", (delivery_id,),
        ).fetchone()
        if receipt["payload_hash"] != digest:
            raise ValueError("notification receipt payload conflict")

    def record_result(self, scope, delivery_id, *, error=None):
        row = self.db.execute(
            """SELECT dispatched_at FROM alert_delivery_outbox
               WHERE patient=? AND stream=? AND delivery_id=?""", (*scope, delivery_id),
        ).fetchone()
        if row is None:
            raise ValueError("notification is outside the monitoring scope")
        if row["dispatched_at"] is not None:
            return False
        at = now()
        outcome = "failed" if error is not None else "delivered"
        if error is None:
            receipt = self.db.execute(
                "SELECT 1 FROM simulated_alert_receipts WHERE delivery_id=?", (delivery_id,),
            ).fetchone()
            if receipt is None:
                raise ValueError("notification requires a simulator receipt before acknowledgement")
            self.db.execute(
                "UPDATE alert_delivery_outbox SET dispatched_at=? WHERE delivery_id=?", (at, delivery_id),
            )
        self.db.execute(
            """INSERT INTO alert_delivery_attempts
               SELECT ?,coalesce(max(attempt),0)+1,?,?,?
               FROM alert_delivery_attempts WHERE delivery_id=?""", (delivery_id, at, outcome, error, delivery_id),
        )
        return True

    def audit(self, scope, alert_id, limit):
        rows = self.db.execute(
            """SELECT o.delivery_id,o.alert_id,o.alert_version,o.queued_at,o.dispatched_at,
                      r.received_at,r.payload_hash
               FROM alert_delivery_outbox o LEFT JOIN simulated_alert_receipts r USING(delivery_id)
               WHERE o.patient=? AND o.stream=? AND (? IS NULL OR o.alert_id=?)
               ORDER BY o.queued_at DESC,o.alert_id,o.alert_version DESC LIMIT ?""",
            (*scope, alert_id, alert_id, limit),
        )
        return [dict(row) | {
            "delivery_mode": "simulated",
            "delivery_status": "delivered" if row["dispatched_at"] else "pending",
            "attempts": [dict(attempt) for attempt in self.db.execute(
                """SELECT attempt,attempted_at,outcome,error FROM alert_delivery_attempts
                   WHERE delivery_id=? ORDER BY attempt""", (row["delivery_id"],),
            )],
        } for row in rows]

    @staticmethod
    def message(delivery_id, alert):
        return {
            "delivery_id": delivery_id, "patient_id": alert.patient_id,
            "monitoring_context_id": alert.monitoring_context_id, "alert_id": alert.alert_id,
            "alert_version": alert.alert_version, "alert_type": alert.alert_type, "status": alert.status,
            "priority": alert.priority, "event_time": alert.event_time,
            "alert_available_at": alert.available_at, "delivery_mode": alert.delivery_mode,
            **({"decision_watermark": alert.decision_watermark} if alert.decision_watermark else {}),
        }
