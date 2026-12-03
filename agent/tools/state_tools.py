"""Read and reconstruct scoped state from the runtime repository."""

from datetime import datetime
import json

from agent.core.contracts import ToolResult
from agent.repositories.af_repository import latest_episodes
from agent.repositories.alert_repository import AlertRepository
from agent.repositories.event_repository import EventRepository
from agent.repositories.projection_repository import ProjectionRepository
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
    state, _ = monitoring_state(store, task.scope, row["end"], cutoff)
    body["snapshot"] = {
        "short": state["short_term_state"], "medium": state["medium_term_state"],
        "baseline": state["long_term_state"]["baseline"],
    }
    return ToolResult(body | {"seconds_before_query_end": elapsed.total_seconds()}, (row["id"],))


def trend(store, task):
    rows = store.measurements(task.scope, task.since, task.until, task.available_by or now())
    result = summarize_measurements(rows, task.since, task.until)
    ids = result["source_window_ids"]
    anchor = ids[-1] if ids else None
    result["through_window_id"] = anchor
    return ToolResult(result, (anchor,) if anchor else ())


def recent_events(store, task):
    events = store.events(task.scope, task.until, 20, task.available_by or now())
    return ToolResult(events, tuple(event["last_window_id"] for event in events))


def af_events(store, task):
    episodes = latest_episodes(store, task.scope, task.until, task.available_by or now(), include_inactive=True)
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
    windows = tuple(dict.fromkeys(alert.source_window_id for alert in alerts))
    return ToolResult([alert.to_dict() for alert in alerts], windows)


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
    if result is not None:
        result = repository.save_reconstruction(result, task.until, cutoff)
    return ToolResult(result, windows)
