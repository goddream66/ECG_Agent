"""SQLite state, event history and restart checkpoints."""

from contextlib import contextmanager
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from agent.schema import MonitoringProfile, encode
from .af_repository import DDL as AF_DDL
from .projection_repository import DDL as PROJECTION_DDL
from .rule_repository import DDL as RULE_DDL
from .source_asset_repository import DDL as SOURCE_ASSET_DDL
from .migrations import Migration, migrate
from .migrations.waveform_monitoring_end import SQL as MONITORING_END_DDL
from .monitoring_end_repository import MonitoringEndRepository
from .migrations.waveform_ingress import WAVEFORM_INGRESS_DDL
from .migrations.waveform_delivery import SQL as WAVEFORM_DELIVERY_DDL
from .migrations.alert_deliveries import SQL as ALERT_DELIVERY_DDL
from .migrations.alert_records import SQL as ALERT_RECORD_DDL
from .migrations.af_aggregation_ranges import SQL as AF_AGGREGATION_DDL
from .migrations.af_continuations import SQL as AF_CONTINUATION_DDL
from .migrations.af_projection import SQL as AF_PROJECTION_DDL
from .migrations.af_worker_jobs import SQL as AF_WORKER_DDL
from .migrations.af_temporal_cells import SQL as AF_CELL_DDL
from .migrations.af_checkpoints import SQL as AF_CHECKPOINT_DDL
from .migrations.operational_events import SQL as OPERATIONAL_EVENT_DDL
from .migrations.rhythm_ingress import SQL as RHYTHM_INGRESS_DDL
from .migrations.replay_releases import SQL as REPLAY_RELEASE_DDL
from .migrations.task_lifecycle import SQL as TASK_LIFECYCLE_DDL
from .migrations.task_review import SQL as TASK_REVIEW_DDL
from .migrations.memory import SQL as MEMORY_DDL
from .migrations.specialty import SQL as SPECIALTY_DDL


DDL = """
CREATE TABLE IF NOT EXISTS streams (
    patient TEXT, stream TEXT, profile TEXT NOT NULL, time_basis TEXT NOT NULL,
    PRIMARY KEY (patient, stream)
);
CREATE TABLE IF NOT EXISTS records (
    patient TEXT, stream TEXT, record TEXT, metadata TEXT NOT NULL,
    PRIMARY KEY (patient, stream, record)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    patient TEXT, stream TEXT, source TEXT, cursor INTEGER NOT NULL,
    PRIMARY KEY (patient, stream, source)
);
CREATE TABLE IF NOT EXISTS replay_manifests (
    patient TEXT, stream TEXT, record TEXT, checksum TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (patient, stream, record)
);
CREATE TABLE IF NOT EXISTS windows (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    record TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
    processed TEXT NOT NULL, fingerprint TEXT NOT NULL, contiguous_start TEXT NOT NULL,
    hr_count INTEGER NOT NULL, hr_sum REAL NOT NULL,
    baseline_count INTEGER NOT NULL, baseline_sum REAL NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS window_timeline ON windows (patient, stream, end);
CREATE INDEX IF NOT EXISTS window_start ON windows (patient, stream, start);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    kind TEXT NOT NULL, start TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_timeline ON events (patient, stream, start);
CREATE UNIQUE INDEX IF NOT EXISTS open_event ON events (patient, stream, kind)
    WHERE status IN ('candidate', 'active');
CREATE TABLE IF NOT EXISTS event_history (
    event_id TEXT NOT NULL REFERENCES events(id), window_id TEXT NOT NULL REFERENCES windows(id),
    status TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (event_id, window_id)
);
CREATE INDEX IF NOT EXISTS event_history_window ON event_history(window_id);
CREATE TABLE IF NOT EXISTS alerts (
    event_id TEXT PRIMARY KEY REFERENCES events(id), body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    recorded TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_jobs (
    event_id TEXT PRIMARY KEY REFERENCES events(id),
    patient TEXT NOT NULL, stream TEXT NOT NULL, anchor TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', run_id TEXT REFERENCES runs(id), error TEXT
);
CREATE INDEX IF NOT EXISTS pending_reviews ON review_jobs (patient, stream, anchor)
    WHERE status='pending';
"""


class StateStore:
    def __init__(self, path, *, snapshot_evidence=None, initial_snapshot_evidence="full"):
        if snapshot_evidence not in (None, "full", "anchors"):
            raise ValueError("invalid snapshot evidence policy")
        if initial_snapshot_evidence not in ("full", "anchors"):
            raise ValueError("invalid initial snapshot evidence policy")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        try:
            # Older SQLite initializes this virtual table against sqlite_schema
            # on first use. Do so before the tool authorizer rejects writes.
            self.db.execute("SELECT value FROM json_each('[]')").fetchall()
            migrate(self.db, (
                Migration(1, "initial", (DDL, PROJECTION_DDL, AF_DDL, RULE_DDL)),
                Migration(2, "operational-event-versions", (OPERATIONAL_EVENT_DDL,)),
                Migration(3, "af-processing-checkpoints", (AF_CHECKPOINT_DDL,)),
                Migration(4, "alert-versions", (ALERT_RECORD_DDL,)),
                Migration(5, "agent-task-lifecycle", (TASK_LIFECYCLE_DDL,)),
                Migration(6, "af-aggregation-ranges", (AF_AGGREGATION_DDL,)),
                Migration(7, "replay-source-releases", (REPLAY_RELEASE_DDL,)),
                Migration(8, "af-temporal-cells", (AF_CELL_DDL,)),
                Migration(9, "af-state-evidence-indexes", (AF_PROJECTION_DDL,)),
                Migration(10, "af-worker-jobs", (AF_WORKER_DDL,)),
                Migration(11, "rhythm-ingress", (RHYTHM_INGRESS_DDL,)),
                Migration(12, "af-unobservable-continuations", (AF_CONTINUATION_DDL,)),
                Migration(13, "waveform-source-assets", (SOURCE_ASSET_DDL,)),
                Migration(14, "waveform-ingress", (WAVEFORM_INGRESS_DDL,)),
                Migration(15, "waveform-monitoring-end", (MONITORING_END_DDL,)),
                Migration(16, "waveform-delivery-watch", (WAVEFORM_DELIVERY_DDL,)),
                Migration(17, "agent-task-review-feedback", (TASK_REVIEW_DDL,)),
                Migration(18, "simulated-alert-deliveries", (ALERT_DELIVERY_DDL,)),
                Migration(19, "rehab-and-conversation-memory", (MEMORY_DDL,)),
                Migration(20, "specialty-monitoring", (SPECIALTY_DDL,)),
                Migration(21, "snapshot-evidence-policy", ("""
                    CREATE TABLE IF NOT EXISTS snapshot_storage (
                        id INTEGER PRIMARY KEY CHECK (id=1),
                        evidence_policy TEXT NOT NULL CHECK (evidence_policy IN ('full','anchors'))
                    );
                    INSERT OR IGNORE INTO snapshot_storage
                        SELECT 1,'full' WHERE EXISTS (SELECT 1 FROM state_snapshots);
                """,)),
            ))
            with self.transaction(write=True):
                self.db.execute("INSERT OR IGNORE INTO snapshot_storage VALUES (1,?)",
                                (snapshot_evidence or initial_snapshot_evidence,))
                self.snapshot_evidence = self.db.execute(
                    "SELECT evidence_policy FROM snapshot_storage WHERE id=1",
                ).fetchone()[0]
                if snapshot_evidence is not None and self.snapshot_evidence != snapshot_evidence:
                    raise ValueError("database uses a different snapshot evidence policy")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def backup_to(self, destination):
        path = Path(destination)
        with path.open("xb"):
            pass
        try:
            with closing(sqlite3.connect(path)) as backup:
                self.db.backup(backup)
                if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("backup failed integrity check")
        except Exception:
            path.unlink()
            raise

    @contextmanager
    def transaction(self, *, write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def bind_stream(self, scope, profile, time_basis):
        self.db.execute("INSERT OR IGNORE INTO streams VALUES (?, ?, ?, ?)", (*scope, profile, time_basis))
        row = self.db.execute(
            "SELECT profile, time_basis FROM streams WHERE patient=? AND stream=?", scope,
        ).fetchone()
        if tuple(row) != (profile, time_basis):
            raise ValueError("profile or time basis changed; start a new stream")

    def bind_record(self, scope, record, metadata):
        self.db.execute("INSERT OR IGNORE INTO records VALUES (?, ?, ?, ?)", (*scope, record, metadata))
        row = self.db.execute(
            "SELECT metadata FROM records WHERE patient=? AND stream=? AND record=?", (*scope, record),
        ).fetchone()
        if row["metadata"] != metadata:
            raise ValueError("record origin, format or source changed")

    def checkpoint(self, scope, source):
        row = self.db.execute(
            "SELECT cursor FROM checkpoints WHERE patient=? AND stream=? AND source=?", (*scope, source),
        ).fetchone()
        return row["cursor"] if row else 0

    def advance(self, scope, source, cursor):
        self.db.execute(
            """INSERT INTO checkpoints VALUES (?, ?, ?, ?)
               ON CONFLICT(patient, stream, source) DO UPDATE SET cursor=max(cursor, excluded.cursor)""",
            (*scope, source, cursor),
        )

    def manifest_checksum(self, scope, record):
        row = self.db.execute(
            "SELECT checksum FROM replay_manifests WHERE patient=? AND stream=? AND record=?",
            (*scope, record),
        ).fetchone()
        return row["checksum"] if row else None

    def bind_manifest(self, scope, record, checksum, body):
        self.db.execute(
            "INSERT OR IGNORE INTO replay_manifests VALUES (?, ?, ?, ?, ?)",
            (*scope, record, checksum, encode(body)),
        )
        if self.manifest_checksum(scope, record) != checksum:
            raise ValueError("replay manifest changed; use a new stream")

    def window(self, window_id):
        return self.db.execute("SELECT * FROM windows WHERE id=?", (window_id,)).fetchone()

    def latest(self, scope, until=None, *, available_by='~'):
        if until is None:
            return self.db.execute(
                "SELECT * FROM windows WHERE patient=? AND stream=? ORDER BY end DESC LIMIT 1", scope,
            ).fetchone()
        return self.db.execute(
            "SELECT * FROM windows WHERE patient=? AND stream=? AND end<=? AND processed<=? ORDER BY end DESC LIMIT 1",
            (*scope, until, available_by),
        ).fetchone()

    def summary(self, scope, since, until, *, baseline=False):
        from agent.state.temporal_aggregation import measurement_summary

        rows = self.measurements(scope, since, until, "~")
        if not rows:
            return {"window_count": 0, "mean_hr_bpm": None}
        anchor = rows[-1]["id"]
        if baseline:
            profile = self.monitoring_profile(scope)
            lower, upper = profile["experimental_hr_min"], profile["experimental_hr_max"]
            rows = [row for row in rows if row["hr"] is not None and
                    (lower is None or row["hr"] >= lower) and (upper is None or row["hr"] <= upper)]
        summary = measurement_summary(rows, since, until)
        return {"window_count": summary["window_count"], "mean_hr_bpm": summary["mean_hr_bpm"],
                "since": since, "until": until, "through_window_id": anchor}

    def open_events(self, scope):
        rows = self.db.execute(
            "SELECT body FROM events WHERE patient=? AND stream=? AND status IN ('candidate', 'active')",
            scope,
        )
        return [json.loads(row["body"]) for row in rows]

    def save_event(self, scope, event):
        body = encode(event)
        self.db.execute(
            """INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET status=excluded.status, body=excluded.body""",
            (event["event_id"], *scope, event["kind"], event["start"], event["status"], body),
        )
        self.db.execute(
            """INSERT INTO event_history(event_id,window_id,status,body,event_version)
               SELECT ?,?,?,?,coalesce(max(event_version),0)+1 FROM event_history WHERE event_id=?""",
            (event["event_id"], event["last_window_id"], event["status"], body, event["event_id"]),
        )
        self.db.execute(
            """INSERT INTO operational_event_outbox
               SELECT event_id,event_version FROM event_history WHERE event_id=? AND window_id=?""",
            (event["event_id"], event["last_window_id"]),
        )

    def event(self, scope, event_id, until, available_by="~", *, version=None):
        row = self.db.execute(
            """SELECT event_history.body AS event_body, alerts.body AS alert_body,
                      event_history.event_version, windows.processed, windows.body AS window_body
               FROM events JOIN event_history ON events.id=event_history.event_id
               JOIN windows ON event_history.window_id=windows.id
               LEFT JOIN alerts ON events.id=alerts.event_id
               WHERE events.patient=? AND events.stream=? AND events.id=? AND windows.end<=? AND windows.processed<=?
               AND (? IS NULL OR event_history.event_version=?)
               ORDER BY windows.end DESC LIMIT 1""", (*scope, event_id, until, available_by, version, version),
        ).fetchone()
        if row is None:
            return None
        alert = json.loads(row["alert_body"]) if row["alert_body"] else None
        return {
            **json.loads(row["event_body"]),
            "event_version": row["event_version"],
            "available_at": row["processed"],
            "time_domain": json.loads(row["window_body"])["time_basis"],
            "alert": alert if alert and alert["observed_until"] <= until and alert["created_at"] <= available_by else None,
        }

    def events(self, scope, until, limit, available_by="~"):
        rows = self.db.execute(
            """SELECT id FROM events WHERE patient=? AND stream=? AND start<=?
               AND EXISTS (
                   SELECT 1 FROM event_history JOIN windows ON window_id=windows.id
                   WHERE event_id=events.id AND windows.end<=? AND windows.processed<=?
               )
               ORDER BY start DESC, id LIMIT ?""", (*scope, until, until, available_by, limit),
        )
        return [self.event(scope, row["id"], until, available_by) for row in rows]

    def monitoring_profile(self, scope):
        row = self.db.execute("SELECT profile FROM streams WHERE patient=? AND stream=?", scope).fetchone()
        return json.loads(row["profile"]) if row else None

    def profile_for_ingest(self, scope, options=None, **defaults):
        settings = self.monitoring_profile(scope)
        if settings is not None:
            if options is None:
                return MonitoringProfile.from_stream(settings)
            defaults["memory_model"] = settings.get("memory_model", "legacy")
        return MonitoringProfile(**(defaults | (options or {})))

    def first_window_start(self, scope):
        row = self.db.execute(
            "SELECT start FROM windows WHERE patient=? AND stream=? ORDER BY start LIMIT 1", scope,
        ).fetchone()
        return row["start"] if row else None

    def record_run(self, scope, report):
        self.db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", (
            report["run_id"], *scope, report["recorded_at"], encode(report),
        ))

    def insert_window(self, scope, body, fingerprint, previous):
        hr = body["measurement"]["heart_rate_bpm"]
        baseline = body["baseline_eligible"]
        self.db.execute("INSERT INTO windows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            body["window_id"], *scope, body["record_id"], body["start"], body["end"], body["processed_at"],
            fingerprint, body["continuous_since"],
            (previous["hr_count"] if previous else 0) + (hr is not None),
            (previous["hr_sum"] if previous else 0) + (hr or 0),
            (previous["baseline_count"] if previous else 0) + baseline,
            (previous["baseline_sum"] if previous else 0) + (hr if baseline else 0),
            encode(body),
        ))

    def save_operational_notice(self, scope, event_id, alert):
        self.db.execute("INSERT INTO alerts VALUES (?, ?)", (event_id, encode(alert)))
        self.db.execute(
            "INSERT INTO review_jobs(event_id, patient, stream, anchor) VALUES (?, ?, ?, ?)",
            (event_id, *scope, alert["observed_until"]),
        )

    def pending_review(self, scope):
        return self.db.execute(
            """SELECT * FROM review_jobs WHERE patient=? AND stream=? AND status='pending'
               ORDER BY anchor, event_id LIMIT 1""", scope,
        ).fetchone()

    def finish_review(self, event_id, status, run_id, error):
        self.db.execute("UPDATE review_jobs SET status=?, run_id=?, error=? WHERE event_id=?",
                        (status, run_id, error, event_id))

    def record_release(self, scope, record, event_time, available_at):
        self.db.execute("INSERT OR IGNORE INTO replay_source_releases VALUES (?,?,?,?,?)", (
            *scope, record, event_time, available_at,
        ))

    def screening_windows(self, scope, *, after="", until="~", available_by="~", limit=256):
        return self.db.execute(
            """SELECT * FROM windows WHERE patient=? AND stream=? AND end>? AND end<=? AND processed<=?
               ORDER BY end LIMIT ?""", (*scope, after, until, available_by, limit),
        ).fetchall()

    def window_ends(self, scope, after, cutoff, limit):
        return [row["end"] for row in self.db.execute(
            "SELECT end FROM windows WHERE patient=? AND stream=? AND end>? AND end<=? ORDER BY end LIMIT ?",
            (*scope, after, cutoff, limit),
        )]

    def replay_release(self, scope, record, available_by="~"):
        return self.db.execute(
            """SELECT event_time,available_at FROM replay_source_releases
               WHERE patient=? AND stream=? AND record=? AND available_at<=?
               ORDER BY event_time DESC LIMIT 1""", (*scope, record, available_by),
        ).fetchone()

    def observation_horizon(self, scope, record, available_by="~"):
        release = self.replay_release(scope, record, available_by)
        end = MonitoringEndRepository(self, scope).get()
        if (end is not None and end["ready_at"] is not None and end["ready_at"] <= available_by
                and (release is None or end["event_time"] >= release["event_time"])):
            return {"event_time": end["event_time"], "available_at": end["ready_at"]}
        return release

    def record_windows(self, scope, record, first_end, last_end, *, limit):
        return self.db.execute(
            """SELECT body FROM windows WHERE patient=? AND stream=? AND record=?
               AND end>=? AND end<=? ORDER BY end LIMIT ?""",
            (*scope, record, first_end, last_end, limit),
        ).fetchall()

    def measurements(self, scope, start, end, available_by, *, latest_usable=False):
        suffix = "WHERE quality='usable' ORDER BY end DESC LIMIT 1" if latest_usable else "ORDER BY end"
        return list(self.db.execute(
            """WITH scoped AS (
                   SELECT w.id,w.record,w.start,w.end,e.object_id,
                          json_extract(w.body,'$.lead') AS lead,
                          json_extract(w.body,'$.time_basis') AS time_basis,
                          json_extract(w.body,'$.record_start') AS record_start,
                          json_extract(w.body,'$.sampling_rate_hz') AS fs,
                          coalesce(json_extract(w.body,'$.measurement.raw_quality_status'),
                               json_extract(w.body,'$.measurement.quality')) AS raw_quality,
                          CASE WHEN e.object_id IS NULL THEN json_extract(w.body,'$.measurement')
                               ELSE json_extract(e.body,'$.payload') END AS measurement
                   FROM windows w LEFT JOIN evidence_objects e ON e.change_seq=(
                       SELECT change_seq FROM evidence_objects WHERE window_id=w.id
                       AND object_type='ecg_observation' AND available_at<=?
                       ORDER BY available_at DESC,change_seq DESC LIMIT 1
                   )
                   WHERE w.patient=? AND w.stream=? AND w.end>? AND w.end<=? AND w.processed<=?
               )
               SELECT *,json_extract(measurement,'$.quality') AS quality,
                        json_extract(measurement,'$.heart_rate_bpm') AS hr
               FROM scoped """ + suffix, (available_by, *scope, start, end, available_by),
        ))
