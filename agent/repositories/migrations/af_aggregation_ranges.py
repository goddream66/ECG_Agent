"""Index effective AF heads and proven aggregation boundaries."""

SQL = """
CREATE TABLE af_episode_heads (
    event_id TEXT PRIMARY KEY, version INTEGER NOT NULL, patient TEXT NOT NULL, stream TEXT NOT NULL,
    profile_key TEXT NOT NULL, anchor_window_end TEXT NOT NULL, status TEXT NOT NULL,
    FOREIGN KEY(event_id,version) REFERENCES af_episode_versions(event_id,version)
);
CREATE INDEX af_heads_by_anchor ON af_episode_heads(patient,stream,profile_key,anchor_window_end);
WITH heads AS (
    SELECT *, row_number() OVER(PARTITION BY event_id ORDER BY version DESC) AS rank
    FROM af_episode_versions
)
INSERT INTO af_episode_heads
SELECT h.event_id,h.version,h.patient,h.stream,h.profile_key,w.end,json_extract(h.body,'$.status')
FROM heads h JOIN windows w ON w.id=json_extract(h.body,'$.anchor_window_id') WHERE rank=1;
CREATE TABLE af_aggregation_boundaries (
    patient TEXT NOT NULL, stream TEXT NOT NULL, profile_key TEXT NOT NULL, window_end TEXT NOT NULL,
    PRIMARY KEY(patient,stream,profile_key,window_end)
) WITHOUT ROWID;
"""
