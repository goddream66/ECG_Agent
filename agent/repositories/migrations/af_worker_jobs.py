"""AF input feed, subscriptions and resumable worker handoffs."""

SQL = """
CREATE TABLE af_worker_subscriptions (
    patient TEXT NOT NULL, stream TEXT NOT NULL, profile_key TEXT NOT NULL,
    analysis_profile TEXT NOT NULL, rule_profile TEXT NOT NULL,
    PRIMARY KEY(patient,stream,profile_key)
);
CREATE TABLE af_runtime_inputs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, patient TEXT NOT NULL, stream TEXT NOT NULL,
    kind TEXT NOT NULL, source_ref TEXT NOT NULL, event_start TEXT NOT NULL, event_end TEXT NOT NULL,
    available_at TEXT NOT NULL
);
CREATE INDEX af_runtime_inputs_scope ON af_runtime_inputs(patient,stream,seq);
CREATE TABLE af_worker_jobs (
    patient TEXT NOT NULL, stream TEXT NOT NULL, profile_key TEXT NOT NULL,
    requested_seq INTEGER NOT NULL, processed_seq INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL CHECK(phase IN ('aggregate','downstream','idle')),
    generation INTEGER NOT NULL DEFAULT 0,
    failed_attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
    PRIMARY KEY(patient,stream,profile_key),
    FOREIGN KEY(patient,stream,profile_key) REFERENCES af_worker_subscriptions(patient,stream,profile_key)
);
CREATE TRIGGER af_runtime_queue_input AFTER INSERT ON af_runtime_inputs
BEGIN
    INSERT INTO af_worker_jobs(patient,stream,profile_key,requested_seq,phase)
    SELECT patient,stream,profile_key,NEW.seq,'aggregate' FROM af_worker_subscriptions
    WHERE patient=NEW.patient AND stream=NEW.stream
    ON CONFLICT(patient,stream,profile_key) DO UPDATE SET requested_seq=excluded.requested_seq,
        phase=CASE WHEN phase='idle' THEN 'aggregate' ELSE phase END;
END;
CREATE TRIGGER af_runtime_window AFTER INSERT ON windows
WHEN EXISTS(SELECT 1 FROM af_worker_subscriptions WHERE patient=NEW.patient AND stream=NEW.stream)
BEGIN
    INSERT INTO af_runtime_inputs(patient,stream,kind,source_ref,event_start,event_end,available_at)
    VALUES(NEW.patient,NEW.stream,'window',NEW.id,NEW.start,NEW.end,NEW.processed);
END;
CREATE TRIGGER af_runtime_rhythm AFTER INSERT ON rhythm_observations
BEGIN
    INSERT INTO af_runtime_inputs(patient,stream,kind,source_ref,event_start,event_end,available_at)
    SELECT w.patient,w.stream,'rhythm',NEW.id,w.start,w.end,NEW.available_at FROM windows w
    WHERE w.id=NEW.window_id AND EXISTS(
        SELECT 1 FROM af_worker_subscriptions s WHERE s.patient=w.patient AND s.stream=w.stream
    );
END;
CREATE TRIGGER af_runtime_release AFTER INSERT ON replay_source_releases
WHEN EXISTS(SELECT 1 FROM af_worker_subscriptions WHERE patient=NEW.patient AND stream=NEW.stream)
BEGIN
    INSERT INTO af_runtime_inputs(patient,stream,kind,source_ref,event_start,event_end,available_at)
    VALUES(NEW.patient,NEW.stream,'release',NEW.record,NEW.event_time,NEW.event_time,NEW.available_at);
END;
"""
