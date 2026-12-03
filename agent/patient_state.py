"""Monitoring-context state derived from committed windows at two time cutoffs."""

from datetime import datetime
import json
from statistics import median

from .projection_store import ProjectionRepository
from .af_store import latest_episodes
from .schema import now, shift, stable_id

TRACKER_VERSION = "1.0"


def seconds(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def interval_duration(intervals):
    end = None
    duration = 0.0
    for start, stop in intervals:
        left = max(start, end) if end is not None else start
        if left < stop:
            duration += seconds(left, stop)
            end = stop
    return round(duration, 6)


def measurements(db, scope, start, end, available_by, *, latest_usable=False):
    suffix = "WHERE quality='usable' ORDER BY end DESC LIMIT 1" if latest_usable else "ORDER BY end"
    return list(db.execute(
        """WITH scoped AS (
               SELECT w.id,w.record,w.start,w.end,e.object_id,
                      json_extract(w.body,'$.lead') AS lead,
                      json_extract(w.body,'$.time_basis') AS time_basis,
                      json_extract(w.body,'$.record_start') AS record_start,
                      json_extract(w.body,'$.sampling_rate_hz') AS fs,
                      json_extract(w.body,'$.measurement.quality') AS raw_quality,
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


def measurement_summary(rows, start, end):
    eligible = [row for row in rows if row["quality"] == "usable" and row["hr"] is not None]
    # Windows are committed in grid order. The earliest eligible window wins shared time.
    covered_until = start
    weighted = []
    for row in eligible:
        left = max(start, row["start"], covered_until)
        if left < row["end"]:
            weighted.append((row["id"], row["hr"], seconds(left, row["end"])))
            covered_until = row["end"]
    duration = sum(weight for _, _, weight in weighted)
    values = [hr for _, hr, _ in weighted]
    return {
        "since": start, "until": end, "window_count": len(weighted),
        "contributed_seconds": round(duration, 6),
        "mean_hr_bpm": round(sum(hr * weight for _, hr, weight in weighted) / duration, 3) if duration else None,
        "min_hr_bpm": min(values, default=None), "max_hr_bpm": max(values, default=None),
        "contribution_policy": "earliest_eligible_window_per_grid_interval",
        "source_window_ids": [window_id for window_id, _, _ in weighted],
    }


def rr_summary(rows, start, end):
    intervals = {}
    for row in rows:
        if row["end"] <= start or row["quality"] != "usable":
            continue
        measurement = json.loads(row["measurement"])
        peaks = measurement.get("stream_rpeak_sample_indices", ())
        for left, right in zip(peaks, peaks[1:]):
            if right <= left:
                continue
            interval_start = shift(row["record_start"], left / row["fs"])
            interval_end = shift(row["record_start"], right / row["fs"])
            if start <= interval_start and interval_end <= end:
                key = (row["time_basis"], row["record"], row["lead"], left, right)
                intervals.setdefault(key, 1000 * (right - left) / row["fs"])
    return {"valid_interval_count": len(intervals),
            "median_rr_ms": round(median(intervals.values()), 3) if intervals else None}


def baseline_state(db, scope, profile, first, end, available_by, previous):
    refresh = profile["medium_seconds"]
    if previous and seconds(previous["computed_through"], end) < refresh and previous["ready"]:
        return previous
    start = max(first, shift(end, -profile["baseline_seconds"]))
    lower, upper = profile["experimental_hr_min"], profile["experimental_hr_max"]
    rows = measurements(db, scope, start, end, available_by)
    eligible = [row for row in rows if row["hr"] is not None and
                (lower is None or row["hr"] >= lower) and (upper is None or row["hr"] <= upper)]
    result = measurement_summary(eligible, start, end)
    ready = result["window_count"] >= profile["baseline_min_windows"]
    status = "active" if ready else "provisional" if result["window_count"] else "initializing"
    return dict(result, ready=ready, status=status, computed_through=end,
                mean_hr_bpm=result["mean_hr_bpm"] if ready else None)


def closed_trend(db, scope, end, width, available_by):
    start = shift(end, -width)
    return dict(measurement_summary(measurements(db, scope, start, end, available_by), start, end),
                status="closed_provisional")


def monitoring_state(store, scope, until, available_by, *, previous_baseline=None):
    db = store.db
    latest = db.execute(
        """SELECT * FROM windows WHERE patient=? AND stream=? AND end<=? AND processed<=?
           ORDER BY end DESC LIMIT 1""", (*scope, until, available_by),
    ).fetchone()
    if latest is None:
        return None, ()
    window = json.loads(latest["body"])
    profile = json.loads(db.execute(
        "SELECT profile FROM streams WHERE patient=? AND stream=?", scope,
    ).fetchone()["profile"])
    first = db.execute(
        "SELECT start FROM windows WHERE patient=? AND stream=? ORDER BY start LIMIT 1", scope,
    ).fetchone()["start"]
    end = latest["end"]
    usable_rows = measurements(db, scope, first, end, available_by, latest_usable=True)
    usable = usable_rows[0] if usable_rows else None
    start = max(first, shift(end, -profile["medium_seconds"]))
    rows = measurements(db, scope, start, end, available_by)
    received = interval_duration((max(start, row["start"]), row["end"]) for row in rows)
    # Received signal quality is independent of a corrected measurement.
    valid = interval_duration(
        (max(start, row["start"]), row["end"]) for row in rows if row["raw_quality"] == "usable"
    )
    expected = seconds(start, end)
    unresolved = []
    baseline = baseline_state(db, scope, profile, first, end, available_by, previous_baseline)
    if not baseline["ready"]:
        unresolved.append("baseline_not_ready")
    if valid < expected:
        unresolved.append("insufficient_valid_coverage")
    if window["measurement"]["quality"] != "usable":
        unresolved.append("latest_signal_unusable")
    short_start = max(start, window["continuous_since"], shift(end, -profile["short_seconds"]))
    bucket_width = profile["medium_seconds"]
    bucket_end = shift(first, int(seconds(first, end) // bucket_width) * bucket_width)
    trend = None
    if bucket_end > first:
        trend = closed_trend(db, scope, bucket_end, bucket_width, available_by)
    events = store.events(scope, end, 20, available_by)
    af_episodes = latest_episodes(store, scope, end, available_by)
    evidence_watermark = db.execute(
        """SELECT max(available_at) AS watermark FROM evidence_objects WHERE patient=? AND stream=?
           AND event_end<=? AND available_at<=?""", (*scope, end, available_by),
    ).fetchone()["watermark"]
    knowledge = max(latest["processed"], evidence_watermark or latest["processed"])
    state = {
        "snapshot_id": stable_id("monitoring-context", scope, window["window_id"]),
        "schema_version": "1.0", "patient_id": scope[0], "monitoring_context_id": scope[1],
        "scope_type": "monitoring_context",
        "snapshot_status": "partial" if unresolved else "complete",
        "as_of_event_time": end, "as_of_availability_time": knowledge,
        "event_time_watermark": end, "availability_time_watermark": knowledge,
        "time_domain_id": window["time_basis"], "tracker_version": TRACKER_VERSION,
        "current_signal_state": {
            "window_id": window["window_id"], "end": end, "lead": window["lead"],
            "quality": window["measurement"]["quality"], "gap_since": window["gap_since"],
        },
        "current_physiological_state": {
            "heart_rate_bpm": usable["hr"] if usable else None,
            "median_rr_ms": json.loads(usable["measurement"])["median_rr_ms"] if usable else None,
            "source_window_id": usable["id"] if usable else None,
            "source_observation_id": usable["object_id"] if usable else None,
            "age_seconds": seconds(usable["end"], end) if usable else None,
            "freshness": ("stale" if seconds(usable["end"], end) > profile["short_seconds"] else "fresh")
            if usable else "unavailable",
        },
        "short_term_state": dict(measurement_summary(rows, short_start, end),
                                 rr_summary=rr_summary(rows, short_start, end)),
        "medium_term_state": measurement_summary(rows, start, end),
        "long_term_state": {"baseline": baseline, "af_burden": None},
        "trend": trend,
        "event_summary": {
            "recent_event_ids": [event["event_id"] for event in events],
            "active_recent_event_ids": [event["event_id"] for event in events if event["status"] == "active"],
            "af_episode_refs": [
                {"event_id": event["event_id"], "event_version": event["event_version"], "status": event["status"],
                 "profile_id": event["profile_id"], "profile_version": event["profile_version"]}
                for event in af_episodes
            ],
        },
        "alert_summary": {"recent_event_ids": [event["event_id"] for event in events if event["alert"] is not None]},
        "data_coverage": {
            "period_start_time": start, "period_end_time": end,
            "expected_duration_seconds": expected, "received_duration_seconds": received,
            "valid_duration_seconds": valid, "missing_duration_seconds": round(expected - received, 6),
            "unusable_duration_seconds": round(received - valid, 6),
            "coverage_ratio": received / expected, "valid_coverage_ratio": valid / expected,
            "total_window_count": len(rows), "valid_window_count": sum(row["raw_quality"] == "usable" for row in rows),
        },
        "unresolved_items": unresolved,
        "source_refs": {"through_window_id": latest["id"], "coverage_window_ids": [row["id"] for row in rows],
                        "event_window_ids": list(dict.fromkeys(
                            event[key] for event in events for key in ("first_window_id", "last_window_id")
                        ))},
    }
    return state, snapshot_anchor_ids(state)


def snapshot_anchor_ids(state):
    ids = (state["current_signal_state"]["window_id"], state["current_physiological_state"]["source_window_id"])
    return tuple(dict.fromkeys(value for value in ids if value))


def project_pending(store, scope):
    repo = ProjectionRepository(store)
    target = None
    try:
        with store.transaction(write=True):
            job = repo.pending(scope)
            if job is None:
                return None
            repo.ensure_indexed(scope)
            job = repo.pending(scope)
            target = job["target_change_seq"]
            anchor = store.window(job["anchor_window_id"])
            previous = repo.recorded(scope, anchor["end"], now())
            baseline = previous["long_term_state"]["baseline"] if previous else None
            checkpoint = store.db.execute(
                "SELECT through_change_seq FROM projection_checkpoints WHERE patient=? AND stream=?", scope,
            ).fetchone()
            after = checkpoint["through_change_seq"] if checkpoint else 0
            revisions = [
                row for row in repo.changes(scope, after, target)
                if row["object_type"] == "ecg_observation" and "revision_id" in json.loads(row["body"])["payload"]
            ]
            if revisions:
                baseline = None
            cutoff = now()
            state, anchor_ids = monitoring_state(store, scope, anchor["end"], cutoff, previous_baseline=baseline)
            if state is None or state["source_refs"]["through_window_id"] != anchor["id"]:
                raise ValueError("projection anchor unavailable")
            baseline = state["long_term_state"]["baseline"]
            components = {"baseline": baseline}
            if state["trend"] is not None:
                components["trend"] = state["trend"]
            if revisions and state["trend"] is not None:
                first = store.db.execute(
                    "SELECT start FROM windows WHERE patient=? AND stream=? ORDER BY start LIMIT 1", scope,
                ).fetchone()["start"]
                width = seconds(state["trend"]["since"], state["trend"]["until"])
                for revision in revisions:
                    source = store.window(revision["window_id"])
                    end = shift(first, (int(seconds(first, source["start"]) // width) + 1) * width)
                    while end <= anchor["end"] and shift(end, -width) < source["end"]:
                        if end != state["trend"]["until"]:
                            components[f"trend_revision:{end}"] = closed_trend(store.db, scope, end, width, cutoff)
                        end = shift(end, width)
            source_ids = list(anchor_ids) + state["source_refs"]["coverage_window_ids"] + state["source_refs"]["event_window_ids"]
            for component in components.values():
                source_ids.extend(component["source_window_ids"])
            evidence_ids = [
                row["object_id"] for window_id in dict.fromkeys(source_ids)
                for row in repo.evidence_for_window(scope, window_id)
            ]
            return repo.commit(scope, state, expected_version=repo.head_version(scope), through=target,
                               components=components, evidence_ids=evidence_ids)
    except (ValueError, RuntimeError) as exc:
        if target is not None:
            with store.transaction(write=True):
                store.db.execute(
                    """UPDATE state_update_jobs SET attempt_count=attempt_count+1, last_error=?,
                       status=CASE WHEN attempt_count>=2 THEN 'failed' ELSE status END
                       WHERE patient=? AND stream=? AND target_change_seq=? AND status='pending'""",
                    (str(exc), *scope, target),
                )
        raise
