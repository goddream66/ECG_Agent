"""Independent versions for internal alerts, including legacy operational notices."""

SQL = """
CREATE TABLE alert_requests (
    request_id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    trigger_id TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','applied','cancelled')),
    body TEXT NOT NULL
);
CREATE INDEX alert_requests_pending ON alert_requests(patient,stream,status);
CREATE TABLE alert_versions (
    alert_id TEXT NOT NULL, alert_version INTEGER NOT NULL,
    patient TEXT NOT NULL, stream TEXT NOT NULL,
    event_time TEXT NOT NULL, available_at TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(alert_id,alert_version)
);
CREATE INDEX alert_versions_scope ON alert_versions(patient,stream,event_time,available_at);
INSERT INTO alert_versions
SELECT 'operational:' || a.event_id, 1, e.patient, e.stream,
       json_extract(a.body,'$.observed_until'), json_extract(a.body,'$.created_at'),
       json_object(
           'schema_version','1.0', 'alert_id','operational:' || a.event_id, 'alert_version',1,
           'patient_id',e.patient, 'monitoring_context_id',e.stream, 'alert_type',e.kind,
           'status','open', 'priority','informational', 'delivery_mode','internal_only',
           'event_time',json_extract(a.body,'$.observed_until'),
           'available_at',json_extract(a.body,'$.created_at'),
           'source_window_id',h.window_id,
           'evidence_refs',json_array(json_object('event_id',e.id,'event_version',h.event_version)),
           'trigger_refs',json_array(), 'actor','operational_monitor',
           'reason','operational_monitoring_threshold'
       )
FROM alerts a JOIN events e ON e.id=a.event_id
JOIN event_history h ON h.event_id=e.id AND h.window_id=json_extract(a.body,'$.window_id');
"""
