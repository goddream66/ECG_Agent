"""Track closure independently from raw-sample and model cursors."""

SQL = """
CREATE TABLE waveform_monitoring_ends (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    sample_end INTEGER NOT NULL, event_time TEXT NOT NULL, declared_at TEXT NOT NULL,
    ready_at TEXT, PRIMARY KEY (patient,stream),
    FOREIGN KEY (patient,stream,record) REFERENCES waveform_journals(patient,stream,record)
);
CREATE TABLE waveform_rhythm_ends (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    producer TEXT NOT NULL, producer_version TEXT NOT NULL, ready_at TEXT NOT NULL,
    PRIMARY KEY (patient,stream,record,producer,producer_version),
    FOREIGN KEY (patient,stream,record) REFERENCES waveform_journals(patient,stream,record),
    FOREIGN KEY (patient,stream) REFERENCES waveform_monitoring_ends(patient,stream)
);
"""
