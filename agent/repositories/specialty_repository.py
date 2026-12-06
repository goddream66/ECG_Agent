"""Persist specialty observations separately from AF window classifications."""

from dataclasses import asdict
import json

from agent.events.schema import EventEpisode
from agent.schema import encode, now, shift, stable_id


class SpecialtyRepository:
    def __init__(self, store):
        self.db = store.db

    def checkpoint(self, scope, record):
        row = self.db.execute(
            "SELECT body FROM specialty_checkpoints WHERE patient=? AND stream=? AND record=?", (*scope, record),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def advance(self, scope, record, state):
        self.db.execute(
            """INSERT INTO specialty_checkpoints VALUES (?,?,?,?)
               ON CONFLICT(patient,stream,record) DO UPDATE SET body=excluded.body""",
            (*scope, record, encode(state)),
        )

    def observe(self, window, producer, source_kind, kind, start, end, payload):
        scope = window["patient_id"], window["stream_id"]
        record = window["record_id"]
        identity = stable_id("specialty-observation", scope, record, producer, source_kind, kind, start, end)
        time = shift(window["record_start"], start / window["sampling_rate_hz"])
        body = {"id": identity, "kind": kind, "producer": producer, "source_kind": source_kind,
                "record_id": record, "lead": window["lead"], "window_id": window["window_id"],
                "sampling_rate_hz": window["sampling_rate_hz"],
                "start_sample": start, "end_sample": end, "event_time": time,
                "end_time": shift(window["record_start"], end / window["sampling_rate_hz"]),
                "decision_watermark": window["end"], **payload}
        encoded = encode(body)
        written = self.db.execute(
            "INSERT OR IGNORE INTO specialty_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (identity, *scope, record, producer, source_kind, kind, start, end, time,
             window["end"], now(), window["window_id"], encoded),
        ).rowcount
        if not written:
            stored = self.db.execute("SELECT body FROM specialty_observations WHERE id=?", (identity,)).fetchone()
            if stored["body"] != encoded:
                raise ValueError("specialty observation changed; use a new producer version")
        return body, bool(written)

    def event(self, window, producer, source_kind, event_type, start, end, refs, *, status, alerts, details=None):
        scope = window["patient_id"], window["stream_id"]
        origin = window["record_start"]
        fs = window["sampling_rate_hz"]
        identity = stable_id("specialty-event", scope, window["record_id"], producer, source_kind, event_type, start)
        latest = self.db.execute(
            "SELECT version, alert_enabled, body FROM specialty_events WHERE event_id=? ORDER BY version DESC LIMIT 1",
            (identity,),
        ).fetchone()
        if latest:
            previous = json.loads(latest["body"])
            if (previous["payload"]["end_sample"] == end and previous["status"] == status
                    and (latest["alert_enabled"] or not alerts)):
                return False
        version = latest["version"] + 1 if latest else 1
        available = now()
        refs = tuple(refs)
        source_windows = tuple(dict.fromkeys([*(row["window_id"] for row in refs), window["window_id"]]))
        payload = {
            "event_id": identity, "event_version": version, "event_type": event_type, "status": status,
            "anchor_window_id": window["window_id"], "record_id": window["record_id"],
            "start_sample": start, "end_sample": end, **(details or {}),
        }
        episode = EventEpisode(
            event_id=identity, event_type=event_type, patient_id=scope[0], monitoring_context_id=scope[1],
            event_time_start=shift(origin, start / fs), event_time_end=shift(origin, end / fs) if end is not None else None,
            availability_time=available, time_domain_id=window["time_basis"], status=status, event_version=version,
            evidence_refs=tuple(row["id"] for row in refs), source_window_refs=source_windows,
            boundary_semantics="annotation_onset" if event_type.endswith("_onset") else "source_samples",
            confidence_assessment=None, detector_id=producer, detector_version="1",
            provenance={"source": "specialty", "source_kind": source_kind, "decision_watermark": window["end"]},
            payload=payload,
        )
        self.db.execute("INSERT INTO specialty_events VALUES (?,?,?,?,?,?,?,?)", (
            *scope, identity, version, window["end"], available, int(alerts), encode(asdict(episode)),
        ))
        return True

    def only_producer(self, scope, record, source_kind, until, available_by):
        rows = self.db.execute(
            """SELECT DISTINCT producer FROM specialty_observations
               WHERE patient=? AND stream=? AND record=? AND source_kind=?
                 AND decision_watermark<=? AND available_at<=? LIMIT 2""",
            (*scope, record, source_kind, until, available_by),
        ).fetchall()
        if len(rows) != 1:
            raise ValueError("select --producer explicitly when zero or multiple evidence producers are available")
        return rows[0]["producer"]

    def native_beat_refs(self, window, producer, start, end):
        rows = self.db.execute(
            """SELECT id,window_id FROM specialty_observations
               WHERE patient=? AND stream=? AND record=? AND producer=? AND source_kind='detector'
                 AND kind='beat' AND start_sample>=? AND start_sample<? ORDER BY start_sample""",
            (window["patient_id"], window["stream_id"], window["record_id"], producer, start, end),
        )
        return list(rows)

    def has_usable_coverage(self, scope, record, producer, since, until, available_by):
        row = self.db.execute(
            """SELECT 1 FROM specialty_observations
               WHERE patient=? AND stream=? AND record=? AND producer=? AND source_kind='detector'
                 AND kind='coverage' AND decision_watermark<=? AND available_at<=?
                 AND json_extract(body,'$.status')='usable' AND json_extract(body,'$.end_time')>?
               LIMIT 1""",
            (*scope, record, producer, until, available_by, since),
        ).fetchone()
        return row is not None

    def observations(self, scope, record, producer, source_kind, until, available_by, *,
                     since=None, kind=None, limit=None):
        if limit is not None and not 1 <= limit <= 1000:
            raise ValueError("specialty observation limit must be between 1 and 1000")
        rows = self.db.execute(
            """SELECT body,available_at FROM specialty_observations
               WHERE patient=? AND stream=? AND record=? AND producer=? AND source_kind=?
                 AND decision_watermark<=? AND available_at<=?
                 AND (? IS NULL OR event_time>=?) AND (? IS NULL OR kind=?)
               ORDER BY start_sample, id LIMIT ?""",
            (*scope, record, producer, source_kind, until, available_by, since, since, kind, kind,
             limit if limit is not None else -1),
        )
        return (json.loads(row["body"]) | {"available_at": row["available_at"]} for row in rows)


def specialty_episode(row):
    body = json.loads(row["body"])
    for field in ("evidence_refs", "source_window_refs"):
        body[field] = tuple(body[field])
    return EventEpisode(**body)
