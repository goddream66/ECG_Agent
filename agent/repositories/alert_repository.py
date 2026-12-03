"""Scoped alert history and snapshot notifications."""

import json

from agent.alerts.schema import ACTIVE_ALERT_STATUSES, AlertRecord, AlertRequest
from agent.schema import encode, now
from .alert_delivery_repository import AlertDeliveryRepository
from .projection_repository import ProjectionRepository


class AlertRepository:
    def __init__(self, store):
        self.store = store

    def enqueue(self, scope, request):
        if not self.store.db.in_transaction:
            raise RuntimeError("an alert request requires a transaction")
        if (request.patient_id, request.monitoring_context_id) != scope:
            raise ValueError("alert request scope mismatch")
        self.store.db.execute("INSERT INTO alert_requests VALUES (?,?,?,?,'pending',?)", (
            request.request_id, *scope, request.trigger_id, encode(request.to_dict()),
        ))

    def pending(self, scope):
        row = self.store.db.execute(
            """SELECT body FROM alert_requests WHERE patient=? AND stream=? AND status='pending'
               ORDER BY rowid LIMIT 1""", scope,
        ).fetchone()
        return AlertRequest(**json.loads(row["body"])) if row else None

    def pending_request_ids(self, scope):
        return [row["request_id"] for row in self.store.db.execute(
            """SELECT request_id FROM alert_requests WHERE patient=? AND stream=?
               AND status='pending' ORDER BY rowid""", scope,
        )]

    def complete(self, scope, request_id, *, cancelled=False, reason=None):
        outcome = encode({"reason": reason, "recorded_at": now()}) if reason else None
        self.store.db.execute(
            """UPDATE alert_requests SET status=?,
                   body=CASE WHEN ? IS NULL THEN body ELSE json_set(body,'$.resolution',json(?)) END
               WHERE patient=? AND stream=? AND request_id=? AND status='pending'""",
            ("cancelled" if cancelled else "applied", outcome, outcome, *scope, request_id),
        )

    def cancel_pending(self, scope, trigger_id):
        self.store.db.execute(
            """UPDATE alert_requests SET status='cancelled'
               WHERE patient=? AND stream=? AND trigger_id=? AND status='pending'""", (*scope, trigger_id),
        )

    def get(self, scope, alert_id, *, version=None):
        row = self.store.db.execute(
            """SELECT body FROM alert_versions WHERE patient=? AND stream=? AND alert_id=?
               AND (? IS NULL OR alert_version=?) ORDER BY alert_version DESC LIMIT 1""",
            (*scope, alert_id, version, version),
        ).fetchone()
        return AlertRecord(**json.loads(row["body"])) if row else None

    def history(self, scope, alert_id, available_by):
        return [AlertRecord(**json.loads(row["body"])) for row in self.store.db.execute(
            """SELECT body FROM alert_versions WHERE patient=? AND stream=? AND alert_id=?
               AND available_at<=? ORDER BY alert_version""", (*scope, alert_id, available_by),
        )]

    def as_of(self, scope, alert_id, until, available_by, *, version=None):
        row = self.store.db.execute(
            """SELECT body FROM alert_versions WHERE patient=? AND stream=? AND alert_id=?
               AND event_time<=? AND available_at<=?
               AND coalesce(json_extract(body,'$.decision_watermark'),event_time)<=?
               AND (? IS NULL OR alert_version=?) ORDER BY alert_version DESC LIMIT 1""",
            (*scope, alert_id, until, available_by, until, version, version),
        ).fetchone()
        return AlertRecord(**json.loads(row["body"])) if row else None

    def recent(self, scope, until, available_by, *, for_state=False):
        rows = self.store.db.execute(
            """WITH ranked AS (
                   SELECT body,event_time,alert_id,available_at,
                          row_number() OVER(PARTITION BY alert_id ORDER BY alert_version DESC) AS rank
                   FROM alert_versions WHERE patient=? AND stream=? AND event_time<=? AND available_at<=?
                     AND coalesce(json_extract(body,'$.decision_watermark'),event_time)<=?
               ), heads AS (
                   SELECT body,event_time,alert_id,
                          row_number() OVER(ORDER BY event_time DESC,alert_id) AS recent_rank,
                          row_number() OVER(ORDER BY available_at DESC,alert_id) AS newest_version_rank
                   FROM ranked WHERE rank=1
               ) SELECT body FROM heads WHERE recent_rank<=20 OR
                   (? AND (newest_version_rank=1 OR json_extract(body,'$.status') IN (SELECT value FROM json_each(?))))
               ORDER BY recent_rank""",
            (*scope, until, available_by, until, for_state, encode(sorted(ACTIVE_ALERT_STATUSES))),
        )
        return [AlertRecord(**json.loads(row["body"])) for row in rows]

    def append(self, alert):
        if not self.store.db.in_transaction:
            raise RuntimeError("an alert version requires a transaction")
        window = self.store.window(alert.source_window_id)
        if window is None or (window["patient"], window["stream"]) != alert.scope:
            raise ValueError("alert source window is outside its scope")
        body = alert.to_dict()
        self.store.db.execute("INSERT INTO alert_versions VALUES (?,?,?,?,?,?,?)", (
            alert.alert_id, alert.alert_version, *alert.scope, alert.event_time, alert.available_at, encode(body),
        ))
        AlertDeliveryRepository(self.store).enqueue(alert)
        repo = ProjectionRepository(self.store)
        source = json.loads(window["body"]) | {"processed_at": alert.available_at}
        seq, _ = repo.append(source, "alert_record_version", body, identity=[alert.alert_id, alert.alert_version])
        repo.enqueue(alert.scope, seq)
