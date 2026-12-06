"""Read and reconstruct scoped state from the runtime repository."""

from datetime import datetime
import json

from agent.core.contracts import ToolResult
from agent.repositories.af_repository import latest_episodes
from agent.repositories.alert_repository import AlertRepository
from agent.repositories.event_repository import EventRepository
from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.rule_repository import RuleRepository
from agent.repositories.waveform_delivery_repository import WaveformDeliveryRepository
from agent.schema import now
from agent.state.state_builder import monitoring_state, snapshot_anchor_ids
from agent.state.temporal_aggregation import summarize_measurements


def latest_window(store, task):
    cutoff = task.available_by or now()
    row = store.latest(task.scope, task.until, available_by=cutoff)
    if row is None:
        return ToolResult(None, ())
    elapsed = datetime.fromisoformat(task.until) - datetime.fromisoformat(row["end"])
    body = json.loads(row["body"])
    observation = ProjectionRepository(store).effective_observation(task.scope, row["id"], cutoff)
    if observation and "revision_id" in observation["payload"]:
        body["source_measurement"] = body["measurement"]
        body["measurement"] = observation["payload"]
        body["measurement_observation_id"] = observation["object_id"]
    state, _ = monitoring_state(store, task.scope, row["end"], cutoff)
    body["snapshot"] = {
        "short": state["short_term_state"], "medium": state["medium_term_state"],
        "baseline": state["long_term_state"]["baseline"],
    }
    return ToolResult(body | {"seconds_before_query_end": elapsed.total_seconds()}, (row["id"],))


def trend(store, task):
    rows = store.measurements(task.scope, task.since, task.until, task.available_by or now())
    profile = store.monitoring_profile(task.scope) or {}
    result = summarize_measurements(rows, task.since, task.until, include_hrv=profile.get("memory_model") == "vitalagent")
    ids = result["source_window_ids"]
    anchor = ids[-1] if ids else None
    result["through_window_id"] = anchor
    return ToolResult(result, (anchor,) if anchor else ())


def recent_events(store, task):
    events = store.events(task.scope, task.until, 20, task.available_by or now())
    return ToolResult(events, tuple(event["last_window_id"] for event in events))


def af_events(store, task):
    episodes = latest_episodes(store, task.scope, task.until, task.available_by or now(), include_inactive=True)
    if task.since is not None:
        episodes = [event for event in episodes if event["start"] < task.until and (
            event["end"] > task.since or event["status"] == "active"
        )]
    return ToolResult(episodes, tuple(event["anchor_window_id"] for event in episodes))


def event_detail(store, task):
    event = store.event(task.scope, task.event_id, task.until, task.available_by or now())
    if event is None:
        return ToolResult(None, ())
    return ToolResult(event, (event["first_window_id"], event["last_window_id"]))


def event_episodes(store, task):
    episodes = EventRepository(store).recent(task.scope, task.until, task.available_by or now(), include_inactive=True)
    windows = tuple(dict.fromkeys(window for episode in episodes for window in episode.source_window_refs))
    return ToolResult([episode.to_dict() for episode in episodes], windows)


def alert_records(store, task):
    alerts = AlertRepository(store).recent(task.scope, task.until, task.available_by or now())
    windows = tuple(dict.fromkeys(
        window_id for alert in alerts
        for window_id in (alert.source_window_id, *(ref.get("source_window_id") for ref in alert.evidence_refs))
        if window_id
    ))
    return ToolResult([alert.to_dict() for alert in alerts], windows)


def alert_detail(store, task):
    alert = AlertRepository(store).as_of(
        task.scope, task.alert_id, task.until, task.available_by, version=task.alert_version,
    )
    if alert is None:
        return ToolResult(None, ())
    repository = EventRepository(store)
    episodes, missing = [], []
    windows = [alert.source_window_id]
    for ref in alert.evidence_refs:
        if type(ref.get("event_version")) is int and ref.get("event_id"):
            episode = repository.get(
                task.scope, ref["event_id"], task.until, task.available_by, version=ref["event_version"],
            )
            if episode is None:
                missing.append(ref)
            else:
                episodes.append(episode.to_dict())
                windows.extend(episode.source_window_refs)
        if ref.get("source_window_id"):
            windows.append(ref["source_window_id"])
    rules = RuleRepository(store)
    evaluations = []
    references = {(item.get("event_id"), item.get("event_version")) for item in alert.evidence_refs}
    for trigger_id in alert.trigger_refs:
        for trigger in rules.alert_triggers(task.scope, trigger_id, alert.available_at):
            if (trigger["subject_id"], trigger["evidence_event_version"]) not in references:
                continue
            evaluation = rules.evaluation(task.scope, trigger["evaluation_id"])
            if (evaluation and evaluation["status"] == "matched" and evaluation["knowledge_cutoff"] <= alert.available_at
                    and evaluation["event_time_cutoff"] <= task.until):
                evaluations.append({**evaluation, "trigger_id": trigger_id, "trigger_revision": trigger["revision"]})
                break
    return ToolResult({"alert": alert.to_dict(), "episodes": episodes, "unavailable_event_refs": missing,
                       "rule_evaluations": evaluations},
                      tuple(dict.fromkeys(windows)))


def pinned_episode(store, task):
    episode = EventRepository(store).get(
        task.scope, task.event_id, task.until, task.available_by, version=task.event_version,
    )
    return ToolResult(episode.to_dict(), episode.source_window_refs) if episode else ToolResult(None, ())


def pinned_state(store, task):
    snapshot = ProjectionRepository(store).recorded(
        task.scope, task.until, task.available_by, snapshot_id=task.snapshot_id,
    )
    return ToolResult(snapshot, snapshot_anchor_ids(snapshot) if snapshot else ())


def patient_state(store, task):
    cutoff = task.available_by or now()
    repository = ProjectionRepository(store)
    if task.state_mode == "recorded":
        result = repository.recorded(task.scope, task.until, cutoff)
        return ToolResult(result, snapshot_anchor_ids(result) if result else ())
    result, windows = monitoring_state(store, task.scope, task.until, cutoff)
    return ToolResult(result, windows)


def waveform_delivery_evidence(store, task):
    repository = WaveformDeliveryRepository(store, task.scope, task.delivery_record_id)
    return ToolResult(repository.interruption(task.delivery_interruption_id, task.available_by), ())
