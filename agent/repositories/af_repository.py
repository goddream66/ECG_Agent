"""SQLite persistence for imported rhythm evidence, detection and episode revisions."""

from dataclasses import asdict
import json

from agent.schema import encode, now, shift
from .projection_repository import ProjectionRepository


DDL = """
CREATE TABLE IF NOT EXISTS af_profiles (
    patient TEXT, stream TEXT, profile_id TEXT, version TEXT,
    profile_key TEXT NOT NULL, watermark TEXT, complete INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(patient,stream,profile_id,version)
);
CREATE TABLE IF NOT EXISTS rhythm_observations (
    id TEXT PRIMARY KEY, window_id TEXT NOT NULL REFERENCES windows(id),
    producer TEXT NOT NULL, available_at TEXT NOT NULL, body TEXT NOT NULL,
    supersedes TEXT UNIQUE REFERENCES rhythm_observations(id)
);
CREATE INDEX IF NOT EXISTS rhythm_window ON rhythm_observations(window_id,producer);
CREATE TABLE IF NOT EXISTS rhythm_guards (
    observation_id TEXT PRIMARY KEY REFERENCES rhythm_observations(id), required_end TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS af_assessments (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, assessment_id TEXT NOT NULL, profile_key TEXT NOT NULL,
    window_id TEXT NOT NULL REFERENCES windows(id), available_at TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS af_assessment_history ON af_assessments(profile_key,window_id,seq);
CREATE TABLE IF NOT EXISTS af_candidates (
    id TEXT PRIMARY KEY, profile_key TEXT NOT NULL, window_id TEXT NOT NULL REFERENCES windows(id),
    assessment_seq INTEGER NOT NULL REFERENCES af_assessments(seq), body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS af_episode_versions (
    event_id TEXT NOT NULL, version INTEGER NOT NULL, patient TEXT NOT NULL, stream TEXT NOT NULL,
    profile_key TEXT NOT NULL, available_at TEXT NOT NULL, decision_watermark TEXT NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY(event_id,version)
);
CREATE INDEX IF NOT EXISTS af_episode_scope ON af_episode_versions(patient,stream,available_at,decision_watermark);
CREATE TABLE IF NOT EXISTS af_lifecycle_outbox (
    event_id TEXT NOT NULL, event_version INTEGER NOT NULL,
    PRIMARY KEY(event_id,event_version),
    FOREIGN KEY(event_id,event_version) REFERENCES af_episode_versions(event_id,version)
);
CREATE TABLE IF NOT EXISTS af_lifecycle_transitions (
    event_id TEXT NOT NULL, event_version INTEGER NOT NULL, before_status TEXT,
    after_status TEXT NOT NULL, reason TEXT NOT NULL, available_at TEXT NOT NULL,
    decision_watermark TEXT NOT NULL, PRIMARY KEY(event_id,event_version),
    FOREIGN KEY(event_id,event_version) REFERENCES af_episode_versions(event_id,version)
);
"""


def import_observation(store, scope, observation):
    row = store.window(observation.window_id)
    if row is None or (row["patient"], row["stream"]) != scope:
        raise ValueError("rhythm observation window is outside the monitoring scope")
    db = store.db
    payload = asdict(observation)
    input_end = payload.get("required_input_end_sample")
    if input_end is None:
        payload.pop("required_input_end_sample")
    if payload.get("provenance") is None:
        payload.pop("provenance", None)
    body = encode(payload)
    window = json.loads(row["body"])
    if input_end is not None and input_end < window["sample_end"]:
        raise ValueError("rhythm evidence must cover the complete source window")
    prior = db.execute("SELECT body FROM rhythm_observations WHERE id=?", (observation.observation_id,)).fetchone()
    if prior:
        if prior["body"] != body:
            raise ValueError("conflicting rhythm observation ID")
        return False
    head = db.execute(
        """SELECT r.id FROM rhythm_observations r WHERE r.window_id=? AND r.producer=?
           AND NOT EXISTS (SELECT 1 FROM rhythm_observations next WHERE next.supersedes=r.id)""",
        (observation.window_id, observation.producer),
    ).fetchone()
    if (head["id"] if head else None) != observation.supersedes:
        raise ValueError("rhythm revision must supersede the current observation from this producer")
    if not head and observation.status == "retracted":
        raise ValueError("retraction requires an existing observation")
    db.execute("INSERT INTO rhythm_observations VALUES (?,?,?,?,?,?)", (
        observation.observation_id, observation.window_id, observation.producer,
        now(), body, observation.supersedes,
    ))
    if input_end is not None:
        db.execute("INSERT INTO rhythm_guards VALUES (?,?)", (
            observation.observation_id, shift(window["record_start"], input_end / window["sampling_rate_hz"]),
        ))
    return True


def latest_episodes(store, scope, until, available_by, *, profile_key=None, include_inactive=False):
    rows = store.db.execute(
        """WITH selected AS (
               SELECT body, row_number() OVER (PARTITION BY event_id ORDER BY version DESC) AS rank
               FROM af_episode_versions WHERE patient=? AND stream=? AND available_at<=?
               AND decision_watermark<=? AND (? IS NULL OR profile_key=?)
           ) SELECT body FROM selected WHERE rank=1""", (*scope, available_by, until, profile_key, profile_key),
    )
    events = [json.loads(row["body"]) for row in rows]
    if not include_inactive:
        events = [event for event in events if event["status"] not in ("retracted", "superseded")]
    return sorted(events, key=lambda event: (event["start"], event["event_id"]))



class AFRepository:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def bind_profile(self, scope, profile):
        key = (*scope, profile.profile_id, profile.version)
        self.db.execute(
            "INSERT OR IGNORE INTO af_profiles(patient,stream,profile_id,version,profile_key) VALUES (?,?,?,?,?)",
            (*key, profile.key),
        )
        state = self.db.execute(
            "SELECT * FROM af_profiles WHERE patient=? AND stream=? AND profile_id=? AND version=?", key,
        ).fetchone()
        if state["profile_key"] != profile.key:
            raise ValueError("AF profile changed without a new version")
        return state

    def advance_profile(self, scope, profile, watermark, complete):
        self.db.execute(
            "UPDATE af_profiles SET watermark=?,complete=? WHERE patient=? AND stream=? AND profile_id=? AND version=?",
            (watermark, complete, *scope, profile.profile_id, profile.version),
        )

    def processing_checkpoint(self, scope, profile_key):
        return self.db.execute(
            "SELECT * FROM af_processing_checkpoints WHERE patient=? AND stream=? AND profile_key=?",
            (*scope, profile_key),
        ).fetchone()

    def rhythm_change_seq(self):
        return self.db.execute("SELECT coalesce(max(seq),0) FROM rhythm_changes").fetchone()[0]

    def windows_needing_assessment(self, scope, watermark, cutoff, checkpoint):
        previous_watermark = checkpoint["event_watermark"] if checkpoint else ""
        after = checkpoint["last_processed_change_seq"] if checkpoint else 0
        return self.db.execute(
            """WITH dirty(id) AS (
                   SELECT id FROM windows WHERE patient=? AND stream=? AND end>? AND end<=?
                   UNION
                   SELECT r.window_id FROM rhythm_changes c JOIN rhythm_observations r ON r.id=c.observation_id
                     LEFT JOIN rhythm_guards g ON g.observation_id=r.id
                   WHERE c.seq>? AND c.seq<=? AND (g.required_end IS NULL OR g.required_end<=?)
                   UNION
                   SELECT r.window_id FROM rhythm_guards g JOIN rhythm_observations r ON r.id=g.observation_id
                   WHERE g.required_end>? AND g.required_end<=?
               )
               SELECT w.body FROM dirty d JOIN windows w ON w.id=d.id
               WHERE w.patient=? AND w.stream=? AND w.end<=? ORDER BY w.end,w.id""",
            (*scope, previous_watermark, watermark, after, cutoff, watermark,
             previous_watermark, watermark, *scope, watermark),
        )

    def assessment_heads(self, scope, profile_key, watermark, *, since=""):
        return self.db.execute(
            """SELECT a.body, json_extract(w.body,'$.sampling_rate_hz') AS fs
               FROM windows w JOIN af_assessments a ON a.seq=(
                   SELECT seq FROM af_assessments WHERE profile_key=? AND window_id=w.id ORDER BY seq DESC LIMIT 1
               )
               WHERE w.patient=? AND w.stream=? AND w.end>=? AND w.end<=? ORDER BY w.end,w.id""",
            (profile_key, *scope, since, watermark),
        )

    def pinned_assessments(self, scope, ids, until, cutoff):
        rows = self.db.execute(
            """SELECT a.body,a.available_at FROM af_assessments a JOIN windows w ON w.id=a.window_id
               WHERE a.assessment_id IN (SELECT value FROM json_each(?))
                 AND w.patient=? AND w.stream=? AND w.end<=? AND w.processed<=? AND a.available_at<=?
               ORDER BY w.end,w.id,a.seq""",
            (encode(list(ids)), *scope, until, cutoff, cutoff),
        )
        return [json.loads(row["body"]) | {"available_at": row["available_at"]} for row in rows]

    def covering_assessments(self, scope, profile_key, end, watermark):
        """Read only complete 10-second windows covering the requested five-second cell."""
        rows = self.db.execute(
            """SELECT a.body FROM windows w JOIN af_assessments a ON a.seq=(
                   SELECT seq FROM af_assessments WHERE profile_key=? AND window_id=w.id ORDER BY seq DESC LIMIT 1
               )
               WHERE w.patient=? AND w.stream=? AND w.end IN (?,?) AND w.end<=?
               AND w.start<=? ORDER BY w.end,w.id""",
            (profile_key, *scope, end, shift(end, 5), watermark, shift(end, -5)),
        )
        return [json.loads(row["body"]) for row in rows]

    def append_cell(self, scope, key, cell, watermark):
        row = self.db.execute(
            """SELECT v.revision_id,v.version FROM af_temporal_cell_heads h JOIN af_temporal_cell_versions v
                 ON h.cell_id=v.cell_id AND h.version=v.version
               WHERE h.patient=? AND h.stream=? AND h.profile_key=? AND h.cell_end=?""",
            (*scope, key, cell["end"]),
        ).fetchone()
        if row and row["revision_id"] == cell["revision_id"]:
            return False
        version = row["version"] + 1 if row else 1
        available = now()
        value = dict(cell, cell_version=version, decision_watermark=watermark, available_at=available)
        self.db.execute("INSERT INTO af_temporal_cell_versions VALUES (?,?,?,?,?,?,?,?,?,?)", (
            cell["cell_id"], version, cell["revision_id"], *scope, key, cell["end"], watermark, available, encode(value),
        ))
        self.db.execute(
            """INSERT INTO af_temporal_cell_heads VALUES (?,?,?,?,?,?)
               ON CONFLICT(patient,stream,profile_key,cell_end)
               DO UPDATE SET cell_id=excluded.cell_id,version=excluded.version""",
            (*scope, key, cell["end"], cell["cell_id"], version),
        )
        return True

    def temporal_cells_as_of(self, scope, profile_id, version, since, until, available_by, limit):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("temporal cell query limit must be between 1 and 1000")
        if since and since >= until:
            raise ValueError("since must precede until")
        rows = self.db.execute(
            """WITH eligible AS (
                   SELECT c.body,c.cell_end,row_number() OVER(PARTITION BY c.cell_id ORDER BY c.version DESC) rank
                   FROM af_profiles p JOIN af_temporal_cell_versions c
                     ON c.patient=p.patient AND c.stream=p.stream AND c.profile_key=p.profile_key
                   WHERE p.patient=? AND p.stream=? AND p.profile_id=? AND p.version=?
                     AND c.cell_end>? AND c.cell_end<=? AND c.decision_watermark<=? AND c.available_at<=?
               )
               SELECT body FROM eligible WHERE rank=1 ORDER BY cell_end LIMIT ?""",
            (*scope, profile_id, version, since or "", until, until, available_by, limit),
        )
        return [json.loads(row["body"]) for row in rows]

    def first_cell(self, scope, key):
        return self.db.execute(
            """SELECT cell_id AS id,cell_end AS end FROM af_temporal_cell_heads
               WHERE patient=? AND stream=? AND profile_key=? ORDER BY cell_end LIMIT 1""", (*scope, key),
        ).fetchone()

    def cell_versions_as_of(self, scope, key, since, until, cutoff):
        rows = self.db.execute(
            """WITH eligible AS (
                   SELECT body,cell_end,row_number() OVER(PARTITION BY cell_id ORDER BY version DESC) rank
                   FROM af_temporal_cell_versions WHERE patient=? AND stream=? AND profile_key=?
                   AND cell_end>? AND cell_end<=? AND decision_watermark<=? AND available_at<=?
               )
               SELECT body FROM eligible WHERE rank=1 ORDER BY cell_end""",
            (*scope, key, since, until, until, cutoff),
        )
        return [json.loads(row["body"]) for row in rows]

    def cell_heads(self, scope, key, watermark, *, since):
        return self.db.execute(
            """SELECT v.body FROM af_temporal_cell_heads h JOIN af_temporal_cell_versions v
                 ON h.cell_id=v.cell_id AND h.version=v.version
               WHERE h.patient=? AND h.stream=? AND h.profile_key=? AND h.cell_end>=? AND h.cell_end<=?
               ORDER BY h.cell_end""", (*scope, key, since, watermark),
        )

    def first_window(self, scope):
        return self.db.execute(
            "SELECT id,end FROM windows WHERE patient=? AND stream=? ORDER BY end LIMIT 1", scope,
        ).fetchone()

    def boundary_before(self, scope, key, end):
        row = self.db.execute(
            """SELECT window_end FROM af_aggregation_boundaries
               WHERE patient=? AND stream=? AND profile_key=? AND window_end<?
               ORDER BY window_end DESC LIMIT 1""", (*scope, key, end),
        ).fetchone()
        return row["window_end"] if row else None

    def boundaries_after(self, scope, key, end):
        return self.db.execute(
            """SELECT window_end FROM af_aggregation_boundaries
               WHERE patient=? AND stream=? AND profile_key=? AND window_end>? ORDER BY window_end""",
            (*scope, key, end),
        )

    def replace_boundaries(self, scope, key, left, right, boundaries):
        self.db.execute(
            """DELETE FROM af_aggregation_boundaries WHERE patient=? AND stream=? AND profile_key=?
               AND window_end>=? AND (? IS NULL OR window_end<=?)""", (*scope, key, left, right, right),
        )
        self.db.executemany(
            "INSERT INTO af_aggregation_boundaries VALUES (?,?,?,?)",
            ((*scope, key, end) for end in boundaries),
        )

    def episode_versions_after(self, scope, key, cursor):
        return self.db.execute(
            """SELECT rowid AS sequence, body FROM af_episode_versions
               WHERE patient=? AND stream=? AND profile_key=? AND rowid>? ORDER BY rowid""",
            (*scope, key, cursor),
        )

    def episode_heads(self, scope, key, left, right):
        rows = self.db.execute(
            """SELECT v.body FROM af_episode_heads h JOIN af_episode_versions v
                 ON v.event_id=h.event_id AND v.version=h.version
               WHERE h.patient=? AND h.stream=? AND h.profile_key=?
                 AND h.anchor_window_end>=? AND (? IS NULL OR h.anchor_window_end<?)
               ORDER BY h.anchor_window_end,h.event_id""", (*scope, key, left, right, right),
        )
        return {episode["event_id"]: episode for row in rows if (episode := json.loads(row["body"]))}

    def effective_episode_neighbor(self, scope, key, anchor, *, before=False):
        condition = "h.anchor_window_end<? ORDER BY h.anchor_window_end DESC" if before else (
            "h.anchor_window_end>=? ORDER BY h.anchor_window_end"
        )
        row = self.db.execute(
            f"""SELECT h.anchor_window_end,v.body FROM af_episode_heads h JOIN af_episode_versions v
                  ON v.event_id=h.event_id AND v.version=h.version
                WHERE h.patient=? AND h.stream=? AND h.profile_key=?
                AND h.status NOT IN ('retracted','superseded') AND {condition} LIMIT 1""",
            (*scope, key, anchor),
        ).fetchone()
        return (row["anchor_window_end"], json.loads(row["body"])) if row else (None, None)

    def gap_has_observed_cells(self, scope, key, start, end):
        return self.db.execute(
            """SELECT 1 FROM af_temporal_cell_heads h JOIN af_temporal_cell_versions v
                 ON v.cell_id=h.cell_id AND v.version=h.version
               WHERE h.patient=? AND h.stream=? AND h.profile_key=? AND h.cell_end>? AND h.cell_end<=?
                 AND json_extract(v.body,'$.state')!='unobservable' LIMIT 1""",
            (*scope, key, start, end),
        ).fetchone() is not None

    def previous_effective_anchor(self, scope, key, before):
        row = self.db.execute(
            """SELECT anchor_window_end FROM af_episode_heads
               WHERE patient=? AND stream=? AND profile_key=? AND anchor_window_end<?
               AND status NOT IN ('retracted','superseded') ORDER BY anchor_window_end DESC LIMIT 1""",
            (*scope, key, before),
        ).fetchone()
        return row["anchor_window_end"] if row else None

    def episode_count(self, scope, key):
        return self.db.execute(
            """SELECT count(*) FROM af_episode_heads WHERE patient=? AND stream=? AND profile_key=?
               AND status NOT IN ('retracted','superseded')""", (*scope, key),
        ).fetchone()[0]

    def save_processing_checkpoint(self, scope, profile_key, anchor, cutoff, watermark, complete, count):
        self.db.execute(
            """INSERT INTO af_processing_checkpoints VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(patient,stream,profile_key) DO UPDATE SET
                   last_processed_window_id=excluded.last_processed_window_id,
                   last_processed_change_seq=excluded.last_processed_change_seq,
                   event_watermark=excluded.event_watermark, complete=excluded.complete,
                   episode_count=excluded.episode_count""",
            (*scope, profile_key, anchor, cutoff, watermark, complete, count),
        )

    def rhythm_versions(self, window_id, watermark="~", available_by="~"):
        return [
            json.loads(row["body"]) | {"available_at": row["available_at"]}
            for row in self.db.execute(
                """WITH eligible AS (
                       SELECT r.body,r.available_at,r.producer,
                              row_number() OVER (PARTITION BY r.producer ORDER BY c.seq DESC) AS rank
                       FROM rhythm_observations r JOIN rhythm_changes c ON c.observation_id=r.id
                       LEFT JOIN rhythm_guards g ON g.observation_id=r.id
                       WHERE r.window_id=? AND r.available_at<=? AND (g.required_end IS NULL OR g.required_end<=?)
                   ) SELECT body,available_at FROM eligible WHERE rank=1 ORDER BY producer""",
                (window_id, available_by, watermark),
            )
        ]

    def effective_rhythm(self, window_id, watermark):
        rows = self.rhythm_versions(window_id, watermark)
        for row in rows:
            row.pop("available_at")
        return rows

    def append_assessment(self, profile_key, result):
        prev = self.db.execute(
            """SELECT assessment_id FROM af_assessments WHERE profile_key=? AND window_id=?
               ORDER BY seq DESC LIMIT 1""", (profile_key, result["window_id"]),
        ).fetchone()
        if prev and prev["assessment_id"] == result["assessment_id"]:
            return False
        body = result | {"supersedes_assessment_id": prev["assessment_id"] if prev else None}
        row = self.db.execute(
            "INSERT INTO af_assessments(assessment_id,profile_key,window_id,available_at,body) VALUES (?,?,?,?,?)",
            (result["assessment_id"], profile_key, result["window_id"], now(), encode(body)),
        )
        if result["candidate_id"]:
            self.db.execute("INSERT OR IGNORE INTO af_candidates VALUES (?,?,?,?,?)", (
                result["candidate_id"], profile_key, result["window_id"], row.lastrowid,
                encode(result | {"event_type": "atrial_fibrillation", "boundary_semantics": "window_support"}),
            ))
        return True

    def append_episode(self, scope, key, anchor, episode, *, transition=True):
        version_key = (episode["event_id"], episode["event_version"])
        self.db.execute("INSERT INTO af_episode_versions VALUES (?,?,?,?,?,?,?,?)", (
            *version_key, *scope, key, episode["available_at"], episode["decision_watermark"], encode(episode),
        ))
        self.db.execute(
            """INSERT INTO af_episode_heads
               SELECT ?,?,?,?,?,coalesce(?,end),? FROM windows WHERE id=?
               ON CONFLICT(event_id) DO UPDATE SET version=excluded.version,
                   anchor_window_end=excluded.anchor_window_end,status=excluded.status""",
            (*version_key, *scope, key, episode.get("anchor_cell_end"), episode["status"], episode["anchor_window_id"]),
        )
        if transition and episode["previous_status"] != episode["status"]:
            self.db.execute("INSERT INTO af_lifecycle_transitions VALUES (?,?,?,?,?,?,?)", (
                *version_key, episode["previous_status"], episode["status"], episode["reason"],
                episode["available_at"], episode["decision_watermark"],
            ))
        self.db.execute("INSERT INTO af_lifecycle_outbox VALUES (?,?)", version_key)
        seq, _ = ProjectionRepository(self.store).append(
            dict(anchor, processed_at=episode["available_at"]), "af_episode_version", episode,
            identity=list(version_key),
        )
        return seq
