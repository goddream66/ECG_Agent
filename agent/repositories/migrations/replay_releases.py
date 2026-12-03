"""Persist the released raw-sample frontier separately from committed windows."""

SQL = """
CREATE TABLE replay_source_releases (
    patient TEXT NOT NULL, stream TEXT NOT NULL, record TEXT NOT NULL,
    event_time TEXT NOT NULL, available_at TEXT NOT NULL,
    PRIMARY KEY(patient,stream,record,event_time),
    FOREIGN KEY(patient,stream,record) REFERENCES records(patient,stream,record)
);
"""
