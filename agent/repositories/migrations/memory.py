"""Persistent rehabilitation context and opt-in conversation history."""

SQL = """
CREATE INDEX IF NOT EXISTS window_record_progress ON windows(patient, stream, record, end DESC, id DESC);
CREATE TABLE IF NOT EXISTS rehab_context_versions (
    patient TEXT NOT NULL,
    stream TEXT NOT NULL,
    session_id TEXT NOT NULL,
    version TEXT NOT NULL,
    available_at TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY(patient, stream, session_id, version)
);
CREATE INDEX IF NOT EXISTS rehab_context_as_of
    ON rehab_context_versions(patient, stream, session_id, available_at);
CREATE TABLE IF NOT EXISTS conversation_threads (
    thread_id TEXT PRIMARY KEY,
    patient TEXT NOT NULL,
    stream TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversation_turns (
    sequence INTEGER PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES conversation_threads(thread_id),
    run_id TEXT NOT NULL UNIQUE REFERENCES runs(id),
    question TEXT NOT NULL,
    alert_id TEXT,
    alert_version INTEGER
);
CREATE INDEX IF NOT EXISTS conversation_turn_order ON conversation_turns(thread_id, sequence);
CREATE INDEX IF NOT EXISTS conversation_alert_order ON conversation_turns(thread_id, sequence)
    WHERE alert_id IS NOT NULL;
"""
