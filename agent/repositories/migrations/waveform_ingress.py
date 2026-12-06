"""Durable staging, released waveform segments and ingestion conflicts."""

WAVEFORM_INGRESS_DDL = """
CREATE TABLE waveform_journals (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL, settings TEXT NOT NULL,
    released_until INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (patient, stream, record),
    FOREIGN KEY (patient, stream, record) REFERENCES records(patient, stream, record)
);
CREATE TABLE waveform_chunks (
    sequence INTEGER PRIMARY KEY,
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL, chunk_id TEXT NOT NULL,
    sample_start INTEGER NOT NULL, sample_end INTEGER NOT NULL,
    asset_id TEXT NOT NULL, source_name TEXT NOT NULL, source_start INTEGER NOT NULL,
    checksum TEXT NOT NULL, samples BLOB, byte_offset INTEGER NOT NULL, received_at TEXT NOT NULL,
    UNIQUE (patient, stream, record, chunk_id),
    FOREIGN KEY (patient, stream, record) REFERENCES waveform_journals(patient, stream, record)
);
CREATE INDEX waveform_chunks_by_start ON waveform_chunks(patient, stream, record, sample_start, sequence);
CREATE TABLE waveform_segments (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    sample_start INTEGER NOT NULL, sample_end INTEGER NOT NULL,
    PRIMARY KEY (patient, stream, record, sample_start),
    FOREIGN KEY (patient, stream, record) REFERENCES waveform_journals(patient, stream, record)
);
CREATE INDEX waveform_segments_by_end ON waveform_segments(patient, stream, record, sample_end);
CREATE TABLE waveform_conflicts (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL, byte_offset INTEGER NOT NULL,
    chunk_id TEXT NOT NULL, sample_start INTEGER NOT NULL, sample_end INTEGER NOT NULL,
    asset_id TEXT NOT NULL, source_name TEXT NOT NULL, source_start INTEGER NOT NULL,
    checksum TEXT NOT NULL, reason TEXT NOT NULL, received_at TEXT NOT NULL,
    PRIMARY KEY (patient, stream, record, byte_offset),
    FOREIGN KEY (patient, stream, record) REFERENCES waveform_journals(patient, stream, record)
);
"""
