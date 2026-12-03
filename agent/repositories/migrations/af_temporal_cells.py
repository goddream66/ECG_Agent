"""Persist immutable cell decisions and scope-local temporal cell heads."""

SQL = """
CREATE TABLE af_temporal_cell_versions (
    cell_id TEXT NOT NULL, version INTEGER NOT NULL, revision_id TEXT NOT NULL,
    patient TEXT NOT NULL, stream TEXT NOT NULL, profile_key TEXT NOT NULL,
    cell_end TEXT NOT NULL, decision_watermark TEXT NOT NULL, available_at TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY(cell_id,version)
);
CREATE INDEX af_cell_versions_timeline ON af_temporal_cell_versions(patient,stream,profile_key,cell_end);
CREATE TABLE af_temporal_cell_heads (
    patient TEXT NOT NULL, stream TEXT NOT NULL, profile_key TEXT NOT NULL,
    cell_end TEXT NOT NULL, cell_id TEXT NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY(patient,stream,profile_key,cell_end),
    FOREIGN KEY(cell_id,version) REFERENCES af_temporal_cell_versions(cell_id,version)
) WITHOUT ROWID;
"""
