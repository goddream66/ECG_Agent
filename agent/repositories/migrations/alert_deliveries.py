"""Durable work and receipts for the local alert notification simulator."""

SQL = """
CREATE TABLE alert_delivery_outbox (
    delivery_id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    alert_id TEXT NOT NULL, alert_version INTEGER NOT NULL,
    queued_at TEXT NOT NULL, dispatched_at TEXT,
    UNIQUE(alert_id,alert_version),
    FOREIGN KEY(alert_id,alert_version) REFERENCES alert_versions(alert_id,alert_version)
);
CREATE INDEX alert_delivery_pending ON alert_delivery_outbox(patient,stream,dispatched_at,queued_at);
CREATE TABLE alert_delivery_attempts (
    delivery_id TEXT NOT NULL REFERENCES alert_delivery_outbox(delivery_id),
    attempt INTEGER NOT NULL, attempted_at TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('failed','delivered')), error TEXT,
    PRIMARY KEY(delivery_id,attempt)
);
CREATE TABLE simulated_alert_receipts (
    delivery_id TEXT PRIMARY KEY REFERENCES alert_delivery_outbox(delivery_id),
    received_at TEXT NOT NULL, payload_hash TEXT NOT NULL, body TEXT NOT NULL
);
INSERT INTO alert_delivery_outbox(delivery_id,patient,stream,alert_id,alert_version,queued_at)
SELECT 'simulated:' || alert_id || ':' || alert_version,patient,stream,alert_id,alert_version,available_at
FROM alert_versions WHERE json_extract(body,'$.delivery_mode')='simulated';
"""
