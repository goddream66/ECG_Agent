"""SQLite state, event history and restart checkpoints."""

from contextlib import contextmanager
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .schema import encode
from .af_store import DDL as AF_DDL
from .projection_store import DDL as PROJECTION_DDL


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
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(DDL)
        self.db.executescript(PROJECTION_DDL)
        self.db.executescript(AF_DDL)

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

    def bind_manifest(self, scope, record, checksum, body):
        self.db.execute(
            "INSERT OR IGNORE INTO replay_manifests VALUES (?, ?, ?, ?, ?)",
            (*scope, record, checksum, encode(body)),
        )
        row = self.db.execute(
            "SELECT checksum FROM replay_manifests WHERE patient=? AND stream=? AND record=?",
            (*scope, record),
        ).fetchone()
        if row["checksum"] != checksum:
            raise ValueError("replay manifest changed; use a new stream")

    def window(self, window_id):
        return self.db.execute("SELECT * FROM windows WHERE id=?", (window_id,)).fetchone()

    def latest(self, scope, until=None):
        if until is None:
            return self.db.execute(
                "SELECT * FROM windows WHERE patient=? AND stream=? ORDER BY end DESC LIMIT 1", scope,
            ).fetchone()
        return self.db.execute(
            "SELECT * FROM windows WHERE patient=? AND stream=? AND end<=? ORDER BY end DESC LIMIT 1",
            (*scope, until),
        ).fetchone()

    def summary(self, scope, since, until, *, baseline=False):
        last = self.latest(scope, until)
        if last is None or last["start"] < since:
            return {"window_count": 0, "mean_hr_bpm": None}
        # More than one overlapping window can start before the requested interval.
        before = self.db.execute(
            """SELECT * FROM windows WHERE patient=? AND stream=? AND end<=? AND start<?
               ORDER BY start DESC LIMIT 1""",
            (*scope, until, since),
        ).fetchone()
        prefix = "baseline" if baseline else "hr"
        count = last[f"{prefix}_count"] - (before[f"{prefix}_count"] if before else 0)
        total = last[f"{prefix}_sum"] - (before[f"{prefix}_sum"] if before else 0)
        return {
            "window_count": count,
            "mean_hr_bpm": round(total / count, 3) if count else None,
            "since": since, "until": until, "through_window_id": last["id"],
        }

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
            "INSERT INTO event_history VALUES (?, ?, ?, ?)",
            (event["event_id"], event["last_window_id"], event["status"], body),
        )

    def event(self, scope, event_id, until, available_by="~"):
        row = self.db.execute(
            """SELECT event_history.body AS event_body, alerts.body AS alert_body
               FROM events JOIN event_history ON events.id=event_history.event_id
               JOIN windows ON event_history.window_id=windows.id
               LEFT JOIN alerts ON events.id=alerts.event_id
               WHERE events.patient=? AND events.stream=? AND events.id=? AND windows.end<=? AND windows.processed<=?
               ORDER BY windows.end DESC LIMIT 1""", (*scope, event_id, until, available_by),
        ).fetchone()
        if row is None:
            return None
        alert = json.loads(row["alert_body"]) if row["alert_body"] else None
        return {
            **json.loads(row["event_body"]),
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
