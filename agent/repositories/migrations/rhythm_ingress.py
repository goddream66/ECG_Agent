"""Durable ingress for rhythm evidence arriving before its dependencies."""

SQL = """
CREATE TABLE rhythm_ingress (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, observation_id TEXT NOT NULL UNIQUE,
    patient TEXT NOT NULL, stream TEXT NOT NULL, window_id TEXT NOT NULL, supersedes TEXT,
    body TEXT NOT NULL, submitted_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','committed','conflict')),
    processed_at TEXT, last_error TEXT
);
CREATE INDEX rhythm_ingress_pending ON rhythm_ingress(patient,stream,seq) WHERE status='pending';
"""
