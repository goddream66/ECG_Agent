"""Append-only evidence and transactionally committed state projections."""

import hashlib
import json
from math import isclose, isfinite

from agent.evidence.schema import EvidenceEnvelope
from agent.schema import encode, now, stable_id, timestamp


DDL = """
CREATE TABLE IF NOT EXISTS state_repository_schema (
    id INTEGER PRIMARY KEY CHECK (id=1), version INTEGER NOT NULL
);
INSERT OR IGNORE INTO state_repository_schema VALUES (1, 1);
CREATE TABLE IF NOT EXISTS evidence_objects (
    change_seq INTEGER PRIMARY KEY AUTOINCREMENT, object_id TEXT NOT NULL UNIQUE,
    object_type TEXT NOT NULL, patient TEXT NOT NULL, stream TEXT NOT NULL,
    window_id TEXT NOT NULL REFERENCES windows(id), event_end TEXT NOT NULL,
    available_at TEXT NOT NULL, payload_hash TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_scope_changes ON evidence_objects(patient, stream, change_seq);
CREATE INDEX IF NOT EXISTS evidence_scope_availability ON evidence_objects(patient,stream,available_at,event_end);
CREATE INDEX IF NOT EXISTS evidence_window ON evidence_objects(window_id);
CREATE INDEX IF NOT EXISTS evidence_window_asof ON evidence_objects(window_id,object_type,available_at,change_seq);
CREATE TABLE IF NOT EXISTS state_update_jobs (
    patient TEXT NOT NULL, stream TEXT NOT NULL, target_change_seq INTEGER NOT NULL,
    anchor_window_id TEXT NOT NULL REFERENCES windows(id), status TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0, last_error TEXT,
    PRIMARY KEY(patient, stream)
);
CREATE TABLE IF NOT EXISTS state_snapshots (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL, version INTEGER NOT NULL,
    event_end TEXT NOT NULL, available_at TEXT NOT NULL, committed_at TEXT NOT NULL,
    payload_hash TEXT NOT NULL, body TEXT NOT NULL, UNIQUE(patient, stream, version)
);
CREATE INDEX IF NOT EXISTS state_snapshot_asof ON state_snapshots(patient, stream, committed_at, version);
CREATE TABLE IF NOT EXISTS state_heads (
    patient TEXT NOT NULL, stream TEXT NOT NULL, version INTEGER NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES state_snapshots(id), PRIMARY KEY(patient, stream)
);
CREATE TABLE IF NOT EXISTS state_indexed_scopes (
    patient TEXT NOT NULL, stream TEXT NOT NULL, PRIMARY KEY(patient, stream)
);
CREATE TABLE IF NOT EXISTS projection_checkpoints (
    patient TEXT NOT NULL, stream TEXT NOT NULL, through_change_seq INTEGER NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES state_snapshots(id), PRIMARY KEY(patient, stream)
);
CREATE TABLE IF NOT EXISTS state_snapshot_evidence (
    snapshot_id TEXT NOT NULL REFERENCES state_snapshots(id),
    object_id TEXT NOT NULL REFERENCES evidence_objects(object_id),
    PRIMARY KEY(snapshot_id, object_id)
);
CREATE TABLE IF NOT EXISTS state_components (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    kind TEXT NOT NULL, payload_hash TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reconstructed_states (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    rebuilt_at TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox_events (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES state_snapshots(id), created_at TEXT NOT NULL,
    published_at TEXT, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox_events(created_at, id) WHERE published_at IS NULL;
"""


class VersionConflict(RuntimeError):
    pass


def payload_hash(payload):
    return hashlib.sha256(encode(payload).encode()).hexdigest()


class ProjectionRepository:
    def __init__(self, store):
        self.db = store.db

    @staticmethod
    def evidence_id(kind, window_id, analyzer_version, identity=None):
        return stable_id(kind, window_id, identity, analyzer_version, "1")

    def append(self, window, kind, payload, *, identity=None, producer_name="ecg-agent", producer_version=None):
        scope = window["patient_id"], window["stream_id"]
        window_id = window["window_id"]
        object_id = self.evidence_id(kind, window_id, window["analyzer_version"], identity)
        digest = payload_hash(payload)
        existing = self.db.execute(
            "SELECT payload_hash, change_seq FROM evidence_objects WHERE object_id=?", (object_id,),
        ).fetchone()
        if existing:
            if existing["payload_hash"] != digest:
                raise ValueError("evidence idempotency conflict")
            return existing["change_seq"], False
        envelope = EvidenceEnvelope(
            object_id=object_id, object_type=kind, patient_id=scope[0], monitoring_context_id=scope[1],
            event_time_start=window["start"], event_time_end=window["end"],
            time_domain_id=window["time_basis"], availability_time=window["processed_at"],
            source_window_ids=[window_id], producer_name=producer_name,
            producer_version=producer_version or window["analyzer_version"],
            payload_hash=digest, payload=payload, created_at_utc=now(),
        )
        row = self.db.execute(
            """INSERT INTO evidence_objects
               (object_id,object_type,patient,stream,window_id,event_end,available_at,payload_hash,body)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (object_id, kind, *scope, window_id, window["end"], window["processed_at"], digest, encode(envelope.to_dict())),
        )
        return row.lastrowid, True

    def append_window(self, window):
        window_id = window["window_id"]
        measurement = window["measurement"]
        objects = [
            ("signal_window", {key: value for key, value in window.items()
                               if key not in {"measurement", "snapshot"}}, None),
            ("quality_assessment", {"quality": measurement["quality"], "reason": measurement["reason"]}, None),
        ]
        if "raw_quality_status" in measurement:
            objects.append(("raw_quality_assessment", {"quality": measurement["raw_quality_status"]}, None))
        if measurement["quality"] == "usable":
            objects.append(("ecg_observation", measurement, None))
        versions = self.db.execute(
            "SELECT event_id, body FROM event_history WHERE window_id=?", (window_id,),
        )
        objects.extend(("event_episode_version", json.loads(row["body"]), row["event_id"]) for row in versions)
        alerts = self.db.execute(
            """SELECT alerts.event_id, alerts.body FROM alerts JOIN event_history USING(event_id)
               WHERE window_id=? AND json_extract(alerts.body, '$.window_id')=?""", (window_id, window_id),
        )
        objects.extend(("alert_version", json.loads(row["body"]), row["event_id"]) for row in alerts)
        added = []
        for kind, payload, identity in objects:
            source = dict(window, processed_at=payload["created_at"]) if kind == "alert_version" else window
            seq, inserted = self.append(source, kind, payload, identity=identity)
            if inserted:
                added.append(seq)
        if added:
            self.enqueue((window["patient_id"], window["stream_id"]), max(added))

    def enqueue(self, scope, target):
        anchor = self.db.execute(
            "SELECT id FROM windows WHERE patient=? AND stream=? ORDER BY end DESC LIMIT 1", scope,
        ).fetchone()["id"]
        self.db.execute(
            """INSERT INTO state_update_jobs(patient,stream,target_change_seq,anchor_window_id,status)
               VALUES (?,?,?,?,'pending') ON CONFLICT(patient,stream) DO UPDATE SET
               target_change_seq=excluded.target_change_seq, anchor_window_id=excluded.anchor_window_id,
               status='pending', attempt_count=0, last_error=NULL""", (*scope, target, anchor),
        )

    def append_observation_revision(self, scope, window_id, measurement, *, revision_id, available_at,
                                    supersedes=None, provenance=None):
        """Append a corrected measurement and reproject without rewriting its source window."""
        if not self.db.in_transaction:
            raise RuntimeError("observation revision requires a transaction")
        if not isinstance(revision_id, str) or not revision_id.strip():
            raise ValueError("revision_id must be nonempty")
        row = self.db.execute("SELECT body, processed FROM windows WHERE id=? AND patient=? AND stream=?",
                              (window_id, *scope)).fetchone()
        if row is None:
            raise ValueError("revision window is outside the scope")
        available_at = timestamp(available_at)
        if not row["processed"] <= available_at <= now():
            raise ValueError("revision availability must be after window processing and no later than now")
        hr, rr = measurement.get("heart_rate_bpm"), measurement.get("median_rr_ms")
        quality = measurement.get("quality")
        if quality == "usable":
            if not all(type(value) in (int, float) and isfinite(value) and value > 0 for value in (hr, rr)):
                raise ValueError("usable revision requires positive finite HR and RR")
            if not isclose(hr * rr, 60000, abs_tol=1):
                raise ValueError("revision HR and RR disagree")
        elif quality != "unusable" or hr is not None or rr is not None:
            raise ValueError("unusable revision must withhold HR and RR")
        window = json.loads(row["body"])
        payload = dict(measurement, revision_id=revision_id, revision_available_at=available_at)
        producer = {}
        if provenance is not None:
            payload.update(supersedes_observation_id=supersedes, revision_provenance=provenance)
            producer = {"producer_name": "manual_measurement_revision", "producer_version": "1"}
        seq, added = self.append(dict(window, processed_at=available_at), "ecg_observation", payload,
                                 identity=revision_id, **producer)
        if added:
            self.enqueue(scope, seq)
        return added

    def pending(self, scope):
        return self.db.execute(
            "SELECT * FROM state_update_jobs WHERE patient=? AND stream=? AND status='pending'", scope,
        ).fetchone()

    def head_version(self, scope):
        row = self.db.execute("SELECT version FROM state_heads WHERE patient=? AND stream=?", scope).fetchone()
        return row["version"] if row else 0

    def evidence_for_window(self, scope, window_id, *, through, until, available_by):
        return self.evidence_for_windows(scope, (window_id,), through=through, until=until,
                                         available_by=available_by)

    def evidence_for_windows(self, scope, window_ids, *, through, until, available_by):
        return self.db.execute(
            """SELECT e.object_id FROM json_each(?) AS requested
               CROSS JOIN evidence_objects e ON e.window_id=requested.value
               WHERE e.patient=? AND e.stream=? AND e.change_seq<=? AND e.event_end<=? AND e.available_at<=?
               AND (e.object_type NOT IN ('af_episode_version','af_coverage_update')
                    OR json_extract(e.body,'$.payload.decision_watermark')<=?)
               AND (e.object_type!='alert_record_version'
                    OR coalesce(json_extract(e.body,'$.payload.decision_watermark'),
                                json_extract(e.body,'$.payload.event_time'))<=?)""",
            (encode(tuple(dict.fromkeys(window_ids))), *scope, through, until, available_by, until, until),
        )

    def changes(self, scope, after, through):
        return self.db.execute(
            """SELECT * FROM evidence_objects WHERE patient=? AND stream=? AND change_seq>? AND change_seq<=?
               ORDER BY change_seq""", (*scope, after, through),
        )

    def commit(self, scope, snapshot, *, expected_version, through, components, evidence_ids):
        if not self.db.in_transaction:
            raise RuntimeError("commit requires a transaction")
        if self.head_version(scope) != expected_version:
            raise VersionConflict("snapshot head changed")
        if (snapshot["patient_id"], snapshot["monitoring_context_id"]) != scope:
            raise ValueError("snapshot scope mismatch")
        coverage = snapshot["data_coverage"]
        valid, received, expected = (coverage[key] for key in (
            "valid_duration_seconds", "received_duration_seconds", "expected_duration_seconds",
        ))
        if not 0 <= valid <= received + 1e-6 or received > expected + 1e-6:
            raise ValueError("invalid snapshot coverage")
        job = self.pending(scope)
        if job is None or job["target_change_seq"] != through:
            raise VersionConflict("projection job changed")
        evidence_ids = tuple(dict.fromkeys(evidence_ids))
        encoded_evidence = encode(evidence_ids)
        eligibility = (*scope, through, snapshot["as_of_event_time"], snapshot["as_of_availability_time"])
        eligible = self.db.execute(
            """SELECT count(*) FROM json_each(?) AS requested
               CROSS JOIN evidence_objects e ON e.object_id=requested.value
               WHERE e.patient=? AND e.stream=? AND e.change_seq<=? AND e.event_end<=? AND e.available_at<=?""",
            (encoded_evidence, *eligibility),
        ).fetchone()[0]
        if eligible != len(evidence_ids):
            raise ValueError("snapshot references outside eligible evidence")
        version = expected_version + 1
        snapshot_id = stable_id("recorded", scope, version)
        committed = now()
        component_ids = {}
        for kind, payload in components.items():
            digest = payload_hash(payload)
            component_id = stable_id(scope, kind, digest)
            self.db.execute("INSERT OR IGNORE INTO state_components VALUES (?,?,?,?,?,?)",
                            (component_id, *scope, kind, digest, encode(payload)))
            component_ids[kind] = component_id
        body = dict(snapshot, snapshot_id=snapshot_id, state_version=version,
                    generated_at=committed, query_mode="recorded", component_refs=component_ids)
        if snapshot["long_term_state"]["baseline"].get("policy") == "vitalagent_ema":
            body["evidence_through_change_seq"] = through
        self.db.execute("INSERT INTO state_snapshots VALUES (?,?,?,?,?,?,?,?,?)", (
            snapshot_id, *scope, version, body["as_of_event_time"], body["as_of_availability_time"],
            committed, payload_hash(body), encode(body),
        ))
        self.db.execute("INSERT INTO state_snapshot_evidence SELECT ?, value FROM json_each(?)",
                        (snapshot_id, encoded_evidence))
        self.db.execute(
            """INSERT INTO state_heads VALUES (?,?,?,?) ON CONFLICT(patient,stream) DO UPDATE SET
               version=excluded.version, snapshot_id=excluded.snapshot_id""", (*scope, version, snapshot_id),
        )
        self.db.execute(
            """INSERT INTO projection_checkpoints VALUES (?,?,?,?) ON CONFLICT(patient,stream) DO UPDATE SET
               through_change_seq=excluded.through_change_seq, snapshot_id=excluded.snapshot_id""",
            (*scope, through, snapshot_id),
        )
        self.db.execute("UPDATE state_update_jobs SET status='completed' WHERE patient=? AND stream=?", scope)
        event_id = stable_id("state.updated", snapshot_id)
        event = {"outbox_id": event_id, "type": "state.updated", "snapshot_id": snapshot_id, "version": version}
        self.db.execute("INSERT INTO outbox_events VALUES (?,?,?,?,?,NULL,?)",
                        (event_id, *scope, snapshot_id, committed, encode(event)))
        return body

    def recorded(self, scope, until, available_by, *, snapshot_id=None):
        row = self.db.execute(
            """SELECT body FROM state_snapshots WHERE patient=? AND stream=? AND event_end<=?
               AND committed_at<=? AND available_at<=? AND (? IS NULL OR id=?)
               ORDER BY version DESC LIMIT 1""", (*scope, until, available_by, available_by, snapshot_id, snapshot_id),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def save_reconstruction(self, snapshot, until, available_by):
        scope = snapshot["patient_id"], snapshot["monitoring_context_id"]
        snapshot_id = stable_id("as_of_rebuild", scope, until, available_by, snapshot)
        rebuilt_at = now()
        body = dict(snapshot, snapshot_id=snapshot_id, query_mode="as_of_rebuild", generated_at=rebuilt_at)
        self.db.execute("INSERT OR IGNORE INTO reconstructed_states VALUES (?,?,?,?,?)",
                        (snapshot_id, *scope, rebuilt_at, encode(body)))
        row = self.db.execute("SELECT body FROM reconstructed_states WHERE id=?", (snapshot_id,)).fetchone()
        return json.loads(row["body"])

    def has_later_measurement_revision(self, scope, through, after_seq, available_by):
        return self.db.execute(
            """SELECT 1 FROM evidence_objects WHERE patient=? AND stream=? AND object_type='ecg_observation'
               AND event_end<=? AND change_seq>? AND available_at<=?
               AND json_extract(body,'$.payload.revision_id') IS NOT NULL LIMIT 1""",
            (*scope, through, after_seq, available_by),
        ).fetchone() is not None

    def backfill(self, scope):
        """Index historical windows from the original repository without backdating snapshots."""
        rows = self.db.execute(
            """SELECT body FROM windows WHERE patient=? AND stream=? AND NOT EXISTS (
                 SELECT 1 FROM evidence_objects WHERE window_id=windows.id AND object_type='signal_window'
               ) ORDER BY end""", scope,
        )
        for row in rows:
            self.append_window(json.loads(row["body"]))
        # Backfilled evidence can refer to windows earlier than the live projection.
        latest = self.db.execute(
            "SELECT id FROM windows WHERE patient=? AND stream=? ORDER BY end DESC LIMIT 1", scope,
        ).fetchone()
        if latest:
            self.db.execute(
                "UPDATE state_update_jobs SET anchor_window_id=? WHERE patient=? AND stream=? AND status='pending'",
                (latest["id"], *scope),
            )
            self.db.execute("INSERT OR IGNORE INTO state_indexed_scopes VALUES (?,?)", scope)

    def ensure_indexed(self, scope):
        if self.db.execute(
            "SELECT 1 FROM state_indexed_scopes WHERE patient=? AND stream=?", scope,
        ).fetchone() is None:
            self.backfill(scope)

    def pending_outbox(self, scope, limit=100):
        if not 1 <= limit <= 1000:
            raise ValueError("outbox limit must be between 1 and 1000")
        rows = self.db.execute(
            """SELECT body FROM outbox_events WHERE patient=? AND stream=? AND published_at IS NULL
               ORDER BY created_at, id LIMIT ?""", (*scope, limit),
        )
        return [json.loads(row["body"]) for row in rows]

    def acknowledge_outbox(self, scope, event_id):
        cursor = self.db.execute(
            """UPDATE outbox_events SET published_at=? WHERE patient=? AND stream=? AND id=?
               AND published_at IS NULL""", (now(), *scope, event_id),
        )
        return cursor.rowcount == 1

    def publish_pending(self, scope, deliver, limit=100):
        """Keep an item pending if delivery fails. Consumers deduplicate by outbox_id."""
        if self.db.in_transaction:
            raise RuntimeError("deliver outbox events outside the write transaction")
        count = 0
        for event in self.pending_outbox(scope, limit):
            deliver(event)
            count += self.acknowledge_outbox(scope, event["outbox_id"])
        return count

    def af_episode_evidence_ids(self, scope, references, *, until, available_by):
        rows = self.db.execute(
            """SELECT DISTINCT e.object_id FROM json_each(?) AS refs
               CROSS JOIN evidence_objects e INDEXED BY af_episode_evidence_identity
                 ON json_extract(e.body,'$.payload.event_id')=json_extract(refs.value,'$.event_id')
                AND json_extract(e.body,'$.payload.event_version')=json_extract(refs.value,'$.event_version')
               WHERE e.patient=? AND e.stream=? AND e.object_type='af_episode_version'
               AND e.event_end<=? AND e.available_at<=? AND json_extract(e.body,'$.payload.decision_watermark')<=?
               ORDER BY e.object_id""",
            (encode(references), *scope, until, available_by, until),
        )
        return [row["object_id"] for row in rows]

    def af_coverage_updates(self, scope, until, available_by):
        rows = self.db.execute(
            """WITH eligible AS (
                   SELECT body, row_number() OVER(
                       PARTITION BY json_extract(body,'$.payload.profile_key') ORDER BY change_seq DESC
                   ) rank
                   FROM evidence_objects WHERE patient=? AND stream=? AND object_type='af_coverage_update'
                   AND event_end<=? AND available_at<=? AND json_extract(body,'$.payload.decision_watermark')<=?
               ) SELECT body FROM eligible WHERE rank=1 ORDER BY json_extract(body,'$.payload.profile_key')""",
            (*scope, until, available_by, until),
        )
        return [json.loads(row["body"]) for row in rows]

    def evidence_watermark(self, scope, end, available_by):
        return self.db.execute(
            """SELECT max(available_at) AS watermark FROM evidence_objects WHERE patient=? AND stream=?
               AND event_end<=? AND available_at<=?
               AND (object_type NOT IN ('af_episode_version','af_coverage_update') OR json_extract(body,'$.payload.decision_watermark')<=?)
               AND (object_type!='alert_record_version' OR
                    coalesce(json_extract(body,'$.payload.decision_watermark'),json_extract(body,'$.payload.event_time'))<=?)""",
            (*scope, end, available_by, end, end),
        ).fetchone()["watermark"]

    def projection_cursor(self, scope):
        row = self.db.execute(
            "SELECT through_change_seq FROM projection_checkpoints WHERE patient=? AND stream=?", scope,
        ).fetchone()
        return row["through_change_seq"] if row else 0

    def record_projection_failure(self, scope, target, error):
        self.db.execute(
            """UPDATE state_update_jobs SET attempt_count=attempt_count+1, last_error=?,
               status=CASE WHEN attempt_count>=2 THEN 'failed' ELSE status END
               WHERE patient=? AND stream=? AND target_change_seq=? AND status='pending'""",
            (str(error), *scope, target),
        )

    def effective_observation(self, scope, window_id, available_by):
        row = self.db.execute(
            """SELECT body FROM evidence_objects WHERE patient=? AND stream=? AND window_id=?
               AND object_type='ecg_observation' AND available_at<=?
               ORDER BY available_at DESC,change_seq DESC LIMIT 1""", (*scope, window_id, available_by),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def observation_history(self, scope, window_id, available_by):
        return [json.loads(row["body"]) for row in self.db.execute(
            """SELECT body FROM evidence_objects WHERE patient=? AND stream=? AND window_id=?
               AND object_type='ecg_observation' AND available_at<=?
               ORDER BY available_at,change_seq""", (*scope, window_id, available_by),
        )]

    def observation(self, scope, object_id, window_id, event_end, available_by):
        row = self.db.execute(
            """SELECT body FROM evidence_objects WHERE patient=? AND stream=? AND object_id=? AND window_id=?
               AND object_type='ecg_observation' AND event_end<=? AND available_at<=?""",
            (*scope, object_id, window_id, event_end, available_by),
        ).fetchone()
        return json.loads(row["body"]) if row else None
