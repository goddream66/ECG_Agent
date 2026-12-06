"""Durable acquisition delivery windows, separate from ECG sample coverage."""

SQL = """
CREATE TABLE waveform_watches (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    timeout_seconds REAL NOT NULL, started_at TEXT NOT NULL,
    PRIMARY KEY (patient,stream,record),
    FOREIGN KEY (patient,stream,record) REFERENCES waveform_journals(patient,stream,record)
);
CREATE TABLE waveform_delivery_interruptions (
    interruption_id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    last_chunk_id TEXT, last_chunk_received_at TEXT, deadline_at TEXT NOT NULL, detected_at TEXT NOT NULL,
    resolved_at TEXT, resolution TEXT, resumed_chunk_id TEXT,
    FOREIGN KEY (patient,stream,record) REFERENCES waveform_watches(patient,stream,record)
);
CREATE UNIQUE INDEX one_open_waveform_delivery_interruption
    ON waveform_delivery_interruptions(patient,stream,record) WHERE resolved_at IS NULL;
CREATE INDEX waveform_delivery_history ON waveform_delivery_interruptions(patient,stream,record,detected_at);
CREATE INDEX waveform_chunk_receipts ON waveform_chunks(patient,stream,record,sequence)
    WHERE samples IS NOT NULL;
"""
