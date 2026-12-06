"""Index two-time queries for AF state evidence."""
SQL = """
CREATE INDEX af_coverage_evidence_asof
    ON evidence_objects(patient,stream,available_at,event_end) WHERE object_type='af_coverage_update';
CREATE INDEX af_episode_evidence_identity
    ON evidence_objects(patient,stream,json_extract(body,'$.payload.event_id'),
                        json_extract(body,'$.payload.event_version'))
    WHERE object_type='af_episode_version';
"""
