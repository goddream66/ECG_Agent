"""SQLite persistence for imported rhythm evidence, detection and episode revisions."""

from dataclasses import asdict
import json

from .af_aggregation import aggregate, reconcile
from .af_detection import RhythmObservation, assess
from .projection_store import ProjectionRepository
from .schema import encode, now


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
    body = encode(asdict(observation))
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


def replay_af(store, scope, profile, *, until=None, complete=False, observations=()):
    with store.transaction(write=True):
        imported = sum(import_observation(store, scope, item) for item in observations)
        db = store.db
        latest = store.latest(scope, until)
        if latest is None:
            raise ValueError("AF replay requires committed ECG windows")
        final = store.latest(scope)
        if until and until > final["end"]:
            raise ValueError("AF decision watermark exceeds committed ECG evidence")
        if complete and latest["id"] != final["id"]:
            raise ValueError("only the latest committed window can end this replay")
        watermark = until or latest["end"]
        key = (*scope, profile.profile_id, profile.version)
        db.execute(
            "INSERT OR IGNORE INTO af_profiles(patient,stream,profile_id,version,profile_key) VALUES (?,?,?,?,?)",
            (*key, profile.key),
        )
        state = db.execute(
            "SELECT * FROM af_profiles WHERE patient=? AND stream=? AND profile_id=? AND version=?", key,
        ).fetchone()
        if state["profile_key"] != profile.key:
            raise ValueError("AF profile changed without a new version")
        if state["watermark"] and watermark < state["watermark"]:
            raise ValueError("AF replay watermark cannot move backwards")
        if state["complete"] and watermark != state["watermark"]:
            raise ValueError("a completed AF replay may be revised only at its final watermark")
        complete = complete or bool(state["complete"])
        settings = json.loads(db.execute("SELECT profile FROM streams WHERE patient=? AND stream=?", scope).fetchone()[0])
        assessments, steps = [], {}
        updated = 0
        for row in db.execute(
            "SELECT id,body FROM windows WHERE patient=? AND stream=? AND end<=? ORDER BY end",
            (*scope, watermark),
        ):
            window = json.loads(row["body"])
            current = [
                RhythmObservation(**json.loads(item["body"])) for item in db.execute(
                    """SELECT body FROM rhythm_observations r WHERE window_id=? AND NOT EXISTS
                       (SELECT 1 FROM rhythm_observations revised WHERE revised.supersedes=r.id)""",
                    (row["id"],),
                )
            ]
            result = assess(window, current, profile)
            prev = db.execute(
                """SELECT assessment_id FROM af_assessments WHERE profile_key=? AND window_id=?
                   ORDER BY seq DESC LIMIT 1""", (profile.key, row["id"]),
            ).fetchone()
            if not prev or prev["assessment_id"] != result["assessment_id"]:
                body = result | {"supersedes_assessment_id": prev["assessment_id"] if prev else None}
                inserted = db.execute(
                    "INSERT INTO af_assessments(assessment_id,profile_key,window_id,available_at,body) VALUES (?,?,?,?,?)",
                    (result["assessment_id"], profile.key, row["id"], now(), encode(body)),
                )
                if result["candidate_id"]:
                    db.execute("INSERT OR IGNORE INTO af_candidates VALUES (?,?,?,?,?)", (
                        result["candidate_id"], profile.key, row["id"], inserted.lastrowid,
                        encode(result | {"event_type": "atrial_fibrillation", "boundary_semantics": "window_support"}),
                    ))
                updated += 1
            assessments.append(result)
            steps[row["id"]] = round((settings.get("stride_seconds") or settings["window_seconds"])
                                    * window["sampling_rate_hz"])
        heads = {
            item["event_id"]: item for item in latest_episodes(store, scope, watermark, now(),
                                                                profile_key=profile.key, include_inactive=True)
        }
        drafts = aggregate(assessments, profile, step_by_window=steps, watermark=watermark, complete=complete)
        changed = 0
        pending = []
        repo = ProjectionRepository(store)
        anchor = json.loads(latest["body"])
        for change in reconcile(scope, profile, drafts, heads):
            old = heads.get(change["event_id"])
            metadata = {"event_version", "available_at", "decision_watermark", "previous_status",
                        "first_detection_available_at", "activated_available_at", "closed_available_at"}
            change = {k: v for k, v in change.items() if k not in metadata}
            change.update(profile_id=profile.profile_id, profile_version=profile.version)
            if old and change == {k: v for k, v in old.items() if k not in metadata}:
                continue
            version = (old["event_version"] if old else 0) + 1
            written = now()
            prior_status = old["status"] if old else None
            status = change["status"]
            body = change | {
                "event_version": version, "available_at": written, "decision_watermark": watermark,
                "previous_status": prior_status,
                "first_detection_available_at": old["first_detection_available_at"] if old else written,
                "activated_available_at": written if status == "active" and prior_status != "active"
                else old.get("activated_available_at") if old else None,
                "closed_available_at": written if status == "closed" and prior_status != "closed"
                else old.get("closed_available_at") if old else None,
            }
            db.execute("INSERT INTO af_episode_versions VALUES (?,?,?,?,?,?,?,?)",
                       (change["event_id"], version, *scope, profile.key, written, watermark, encode(body)))
            if status != prior_status:
                db.execute("INSERT INTO af_lifecycle_transitions VALUES (?,?,?,?,?,?,?)",
                           (change["event_id"], version, prior_status, status, change["reason"], written, watermark))
            seq, _ = repo.append(dict(anchor, processed_at=written), "af_episode_version", body,
                                 identity=[change["event_id"], version])
            pending.append(seq)
            changed += 1
        if pending:
            repo.enqueue(scope, max(pending))
        db.execute("UPDATE af_profiles SET watermark=?,complete=? WHERE patient=? AND stream=? AND profile_id=? AND version=?",
                   (watermark, complete, *key))
        return {"imported_observations": imported, "updated_assessments": updated,
                "episode_versions_written": changed, "decision_watermark": watermark,
                "episode_count": len(drafts)}
