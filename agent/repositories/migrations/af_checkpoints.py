"""Checkpoint the scoped rhythm changes seen by AF assessment."""

SQL = """
CREATE TABLE rhythm_changes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT NOT NULL UNIQUE REFERENCES rhythm_observations(id)
);
INSERT INTO rhythm_changes(observation_id) SELECT id FROM rhythm_observations ORDER BY rowid;
CREATE TRIGGER record_rhythm_change AFTER INSERT ON rhythm_observations
BEGIN
    INSERT INTO rhythm_changes(observation_id) VALUES (NEW.id);
END;
CREATE INDEX rhythm_guard_release ON rhythm_guards(required_end);
CREATE TABLE af_processing_checkpoints (
    patient TEXT NOT NULL, stream TEXT NOT NULL, profile_key TEXT NOT NULL,
    last_processed_window_id TEXT NOT NULL REFERENCES windows(id),
    last_processed_change_seq INTEGER NOT NULL,
    event_watermark TEXT NOT NULL,
    complete INTEGER NOT NULL,
    episode_count INTEGER NOT NULL,
    PRIMARY KEY(patient, stream, profile_key)
);
"""
