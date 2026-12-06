"""Monitoring-context state derived from committed windows at two time cutoffs."""

import json

from agent.repositories.alert_repository import AlertRepository
from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.event_repository import EventRepository
from agent.repositories.waveform_delivery_repository import WaveformDeliveryRepository
from agent.schema import shift, stable_id
from .af_burden import project_burdens
from .physiological_memory import adaptive_baseline, short_tachycardia_summary
from .schema import PatientStateSnapshot, UnresolvedItem
from .state_projector import alert_summary, coverage_summary, current_physiology
from .temporal_aggregation import measurement_summary, seconds, summarize_measurements

TRACKER_VERSION = "1.0"


def baseline_state(store, scope, profile, first, end, available_by, previous):
    refresh = profile["medium_seconds"]
    if previous and seconds(previous["computed_through"], end) < refresh and previous["ready"]:
        return previous
    start = max(first, shift(end, -profile["baseline_seconds"]))
    lower, upper = profile["experimental_hr_min"], profile["experimental_hr_max"]
    rows = store.measurements(scope, start, end, available_by)
    eligible = [row for row in rows if row["hr"] is not None and
                (lower is None or row["hr"] >= lower) and (upper is None or row["hr"] <= upper)]
    result = measurement_summary(eligible, start, end)
    ready = result["window_count"] >= profile["baseline_min_windows"]
    status = "active" if ready else "provisional" if result["window_count"] else "initializing"
    return dict(result, ready=ready, status=status, computed_through=end,
                mean_hr_bpm=result["mean_hr_bpm"] if ready else None)


def closed_trend(store, scope, end, width, available_by):
    start = shift(end, -width)
    rows = store.measurements(scope, start, end, available_by)
    if store.monitoring_profile(scope).get("memory_model") == "vitalagent":
        return dict(summarize_measurements(rows, start, end, include_hrv=True), status="closed_provisional")
    return dict(measurement_summary(rows, start, end), status="closed_provisional")


def monitoring_state(store, scope, until, available_by, *, previous_baseline=None):
    latest = store.latest(scope, until, available_by=available_by)
    if latest is None:
        return None, ()
    window = json.loads(latest["body"])
    profile = store.monitoring_profile(scope)
    vitalagent_memory = profile.get("memory_model") == "vitalagent"
    projection = ProjectionRepository(store)
    first = store.first_window_start(scope)
    end = latest["end"]
    usable_rows = store.measurements(scope, first, end, available_by, latest_usable=True)
    usable = usable_rows[0] if usable_rows else None
    start = max(first, shift(end, -profile["medium_seconds"]))
    rows = store.measurements(scope, start, end, available_by)
    coverage = coverage_summary(rows, start, end)
    unresolved: list[UnresolvedItem] = []
    if vitalagent_memory and previous_baseline is None:
        previous = projection.recorded(scope, end, available_by)
        if previous is not None and "evidence_through_change_seq" in previous:
            candidate = previous["long_term_state"]["baseline"]
            if not projection.has_later_measurement_revision(
                scope, candidate["computed_through"], previous["evidence_through_change_seq"], available_by,
            ):
                previous_baseline = candidate
    build_baseline = adaptive_baseline if vitalagent_memory else baseline_state
    baseline = build_baseline(store, scope, profile, first, end, available_by, previous_baseline)
    if not baseline["ready"]:
        unresolved.append("baseline_not_ready")
    if coverage["valid_duration_seconds"] < coverage["expected_duration_seconds"]:
        unresolved.append("insufficient_valid_coverage")
    signal_quality = window["measurement"].get("raw_quality_status", window["measurement"]["quality"])
    if signal_quality != "usable":
        unresolved.append("latest_signal_unusable")
    delivery = WaveformDeliveryRepository(store, scope, window["record_id"]).view(available_by)
    if delivery and delivery["status"] == "interrupted":
        unresolved.append("waveform_delivery_interrupted")
    short_start = max(start, window["continuous_since"], shift(end, -profile["short_seconds"]))
    bucket_width = profile["medium_seconds"]
    bucket_end = shift(first, int(seconds(first, end) // bucket_width) * bucket_width)
    trend = None
    if bucket_end > first:
        trend = closed_trend(store, scope, bucket_end, bucket_width, available_by)
    release = store.observation_horizon(scope, latest["record"], available_by)
    snapshot_end = max(end, min(until, release["event_time"])) if release else end
    episodes = EventRepository(store).recent(scope, snapshot_end, available_by)
    events = sorted((episode.payload for episode in episodes if episode.provenance["source"] == "operational"),
                    key=lambda event: event["start"], reverse=True)
    af_episodes = [episode.payload for episode in episodes if episode.provenance["source"] == "af"]
    alerts = AlertRepository(store).recent(scope, snapshot_end, available_by, for_state=True)
    updates = projection.af_coverage_updates(scope, snapshot_end, available_by)
    burdens = project_burdens(store, scope, first, snapshot_end, available_by, updates)
    if any(item["value"] is None for item in burdens):
        unresolved.append("af_burden_not_estimable")
    if any(item["quality_status"] == "partial" for item in burdens):
        unresolved.append("partial_af_burden_coverage")
    evidence_watermark = projection.evidence_watermark(scope, snapshot_end, available_by)
    release_time = release["available_at"] if snapshot_end > end else latest["processed"]
    knowledge = max(latest["processed"], release_time, evidence_watermark or latest["processed"],
                    delivery["available_at"] if delivery else latest["processed"],
                    max((episode.availability_time for episode in episodes), default=latest["processed"]),
                    max((alert.available_at for alert in alerts), default=latest["processed"]))
    short = summarize_measurements(rows, short_start, end)
    medium = summarize_measurements(rows, start, end, include_hrv=vitalagent_memory)
    if vitalagent_memory:
        short.update(short_tachycardia_summary(rows, short["source_window_ids"]))
    state = PatientStateSnapshot(
        snapshot_id=stable_id("monitoring-context", scope, window["window_id"]),
        patient_id=scope[0], monitoring_context_id=scope[1],
        snapshot_status="partial" if unresolved else "complete",
        as_of_event_time=snapshot_end, as_of_availability_time=knowledge,
        event_time_watermark=snapshot_end, availability_time_watermark=knowledge,
        time_domain_id=window["time_basis"], tracker_version="2.0" if vitalagent_memory else TRACKER_VERSION,
        current_signal_state={
            "window_id": window["window_id"], "end": end, "lead": window["lead"],
            "quality": signal_quality, "gap_since": window["gap_since"],
            **({"waveform_delivery": delivery} if delivery else {}),
        },
        current_physiological_state=current_physiology(usable, snapshot_end, profile["short_seconds"]),
        short_term_state=short,
        medium_term_state=medium,
        long_term_state={"baseline": baseline, "af_burden": burdens[0]["value"] if len(burdens) == 1 else None,
                         "af_burden_metrics": burdens},
        trend=trend,
        event_summary={
            "episode_refs": [episode.reference() for episode in episodes],
            "recent_event_ids": [event["event_id"] for event in events],
            "active_recent_event_ids": [event["event_id"] for event in events if event["status"] == "active"],
            "af_episode_refs": [
                {"event_id": event["event_id"], "event_version": event["event_version"], "status": event["status"],
                 "profile_id": event["profile_id"], "profile_version": event["profile_version"]}
                for event in af_episodes
            ],
        },
        alert_summary=alert_summary(alerts, events, knowledge),
        data_coverage=coverage,
        unresolved_items=unresolved,
        source_refs={
            "through_window_id": latest["id"], "coverage_window_ids": [row["id"] for row in rows],
            "event_window_ids": list(dict.fromkeys(
                window_id for episode in episodes for window_id in episode.source_window_refs
            )),
            "alert_window_ids": list(dict.fromkeys(alert.source_window_id for alert in alerts)),
            "af_burden_evidence_ids": [burden["evidence_object_id"] for burden in burdens],
            "af_episode_evidence_ids": projection.af_episode_evidence_ids(
                scope, [{"event_id": event["event_id"], "event_version": event["event_version"]} for event in af_episodes],
                until=snapshot_end, available_by=knowledge,
            ) if af_episodes else [],
        },
    ).to_dict()
    return state, snapshot_anchor_ids(state)


def snapshot_anchor_ids(state):
    ids = (state["current_signal_state"]["window_id"], state["current_physiological_state"]["source_window_id"])
    return tuple(dict.fromkeys(value for value in ids if value))
