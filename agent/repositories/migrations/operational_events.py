"""Versioned operational event history and an atomic downstream outbox."""

SQL = """
ALTER TABLE event_history ADD COLUMN event_version INTEGER NOT NULL DEFAULT 0;
WITH numbered AS (
    SELECT h.rowid AS history_id,
           row_number() OVER (PARTITION BY h.event_id ORDER BY w.end,h.rowid) AS version
    FROM event_history h JOIN windows w ON w.id=h.window_id
)
UPDATE event_history SET event_version=(
    SELECT numbered.version FROM numbered WHERE numbered.history_id=event_history.rowid
);
CREATE UNIQUE INDEX operational_event_version ON event_history(event_id,event_version);
CREATE TABLE operational_event_outbox (
    event_id TEXT NOT NULL, event_version INTEGER NOT NULL,
    PRIMARY KEY(event_id,event_version),
    FOREIGN KEY(event_id,event_version) REFERENCES event_history(event_id,event_version)
);
INSERT INTO operational_event_outbox SELECT event_id,event_version FROM event_history;
"""
