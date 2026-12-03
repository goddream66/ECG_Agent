"""Schedule a one-time rebuild of existing temporal-cell episode details."""

SQL = """
DELETE FROM af_aggregation_boundaries AS b
WHERE EXISTS (
    SELECT 1 FROM af_temporal_cell_heads h
    WHERE h.patient=b.patient AND h.stream=b.stream AND h.profile_key=b.profile_key
);
INSERT INTO af_runtime_inputs(patient,stream,kind,source_ref,event_start,event_end,available_at)
SELECT p.patient,p.stream,'migration','af-unobservable-continuations',max(p.watermark),max(p.watermark),
       strftime('%Y-%m-%dT%H:%M:%f000+00:00','now')
FROM af_profiles p JOIN af_worker_subscriptions s USING(patient,stream,profile_key)
WHERE p.watermark IS NOT NULL AND EXISTS (
    SELECT 1 FROM af_temporal_cell_heads h
    WHERE h.patient=p.patient AND h.stream=p.stream AND h.profile_key=p.profile_key
)
GROUP BY p.patient,p.stream;
"""
