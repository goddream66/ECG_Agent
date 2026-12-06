"""Scoped specialty observations, event versions and streaming checkpoints."""

SQL = """
CREATE TABLE IF NOT EXISTS specialty_observations (
    id TEXT PRIMARY KEY,
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    producer TEXT NOT NULL, source_kind TEXT NOT NULL, kind TEXT NOT NULL,
    start_sample INTEGER NOT NULL, end_sample INTEGER NOT NULL,
    event_time TEXT NOT NULL, decision_watermark TEXT NOT NULL, available_at TEXT NOT NULL,
    window_id TEXT NOT NULL REFERENCES windows(id),
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS specialty_observation_range
    ON specialty_observations(patient, stream, record, producer, kind, start_sample);
CREATE TABLE IF NOT EXISTS specialty_events (
    patient TEXT NOT NULL, stream TEXT NOT NULL, event_id TEXT NOT NULL, version INTEGER NOT NULL,
    decision_watermark TEXT NOT NULL, available_at TEXT NOT NULL, alert_enabled INTEGER NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY(event_id, version)
);
CREATE INDEX IF NOT EXISTS specialty_event_scope
    ON specialty_events(patient, stream, available_at, event_id, version);
CREATE TABLE IF NOT EXISTS specialty_checkpoints (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY(patient, stream, record)
);
"""
