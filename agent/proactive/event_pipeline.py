"""Orchestrate AF detection, aggregation and lifecycle within a replay transaction."""

from collections import deque
from contextlib import closing
import json

from agent.processing.observations import RhythmObservation
from agent.repositories.af_repository import AFRepository, import_observation
from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import now
from .event_aggregator import reconcile, scan_drafts
from .event_lifecycle import evaluate_drafts, guard_transition
from .event_detector import assess


def replay_af(store, scope, profile, *, until=None, complete=False, observations=()):
    with store.transaction(write=True):
        imported = sum(import_observation(store, scope, item) for item in observations)
        repository = AFRepository(store)
        final = store.latest(scope)
        if final is None:
            raise ValueError("AF replay requires committed ECG windows")
        state = repository.bind_profile(scope, profile)
        release = store.replay_release(scope, final["record"])
        ceiling = max(final["end"], release["event_time"]) if release else final["end"]
        watermark = until or ceiling
        if state["complete"] and until is None and final["end"] <= state["watermark"]:
            # A migrated completed replay retains its recorded endpoint.
            watermark = state["watermark"]
        if watermark > ceiling:
            raise ValueError("AF decision watermark exceeds released ECG evidence")
        if complete and not state["complete"] and watermark != ceiling:
            raise ValueError("the final ECG release watermark is required to end this replay")
        latest = store.latest(scope, watermark)
        if latest is None:
            raise ValueError("AF replay requires committed ECG windows at the requested watermark")
        if state["watermark"] and watermark < state["watermark"]:
            raise ValueError("AF replay watermark cannot move backwards")
        if state["complete"] and watermark != state["watermark"]:
            raise ValueError("a completed AF replay may be revised only at its final watermark")
        complete = complete or bool(state["complete"])
        checkpoint = repository.processing_checkpoint(scope, profile.key)
        cutoff = repository.rhythm_change_seq()
        dirty = []
        for row in repository.windows_needing_assessment(scope, watermark, cutoff, checkpoint):
            window = json.loads(row["body"])
            window_id = window["window_id"]
            current = [RhythmObservation(**item) for item in repository.effective_rhythm(window_id, watermark)]
            result = assess(window, current, profile)
            if repository.append_assessment(profile.key, result):
                dirty.append(window["end"])
        report = {"imported_observations": imported, "updated_assessments": len(dirty),
                  "episode_versions_written": 0, "decision_watermark": watermark, "aggregated_windows": 0}
        indexed = repository.boundary_before(scope, profile.key, "~") is not None
        if indexed and checkpoint and not dirty and watermark == checkpoint["event_watermark"] and complete == checkpoint["complete"]:
            count = checkpoint["episode_count"]
            repository.save_processing_checkpoint(scope, profile.key, latest["id"], cutoff, watermark, complete, count)
            return dict(report, episode_count=count)

        if not checkpoint or watermark != checkpoint["event_watermark"] or complete != checkpoint["complete"]:
            dirty.append(latest["end"])
        settings = store.monitoring_profile(scope)
        stride = settings.get("stride_seconds") or settings["window_seconds"]
        pending = []
        anchor = json.loads(latest["body"])
        for left, right, drafts, boundaries, visited in aggregate_ranges(
            repository, scope, profile.key, watermark, complete, sorted(set(dirty)), stride, indexed,
        ):
            episodes = evaluate_drafts(drafts, profile, watermark=watermark, complete=complete)
            heads = repository.episode_heads(scope, profile.key, left, right)
            pending.extend(write_episode_versions(repository, scope, profile, watermark, anchor, episodes, heads))
            repository.replace_boundaries(scope, profile.key, left, right, boundaries)
            report["aggregated_windows"] += visited
        if pending:
            ProjectionRepository(store).enqueue(scope, max(pending))
        repository.advance_profile(scope, profile, watermark, complete)
        count = repository.episode_count(scope, profile.key)
        repository.save_processing_checkpoint(scope, profile.key, latest["id"], cutoff, watermark, complete, count)
        return dict(report, episode_versions_written=len(pending), episode_count=count)


def aggregate_ranges(repository, scope, key, watermark, complete, dirty, stride, indexed):
    first = repository.first_window(scope)
    remaining = deque(dirty)
    if not indexed:
        remaining.appendleft(first["end"])
    elif complete:
        # The final draft alone may be censored. Include one preceding unaffected
        # episode so it can become final if the dirty evidence removes the tail.
        prior = repository.previous_effective_anchor(scope, key, remaining[0])
        if prior is not None:
            remaining.appendleft(prior)

    while remaining:
        impact = remaining.popleft()
        left = (repository.boundary_before(scope, key, impact) if indexed else None) or first["end"]
        right_candidates = repository.boundaries_after(scope, key, impact)
        old_boundary = next(right_candidates, None)

        def stopped_at(boundary):
            nonlocal old_boundary, impact
            while remaining and remaining[0] <= boundary:
                impact = remaining.popleft()
            while old_boundary is not None and old_boundary["window_end"] < boundary:
                old_boundary = next(right_candidates, None)
            return boundary > impact and old_boundary is not None and boundary == old_boundary["window_end"]

        with closing(right_candidates), closing(repository.assessment_heads(scope, key, watermark, since=left)) as rows:
            drafts, boundaries, right, visited = scan_drafts(
                ((json.loads(row["body"]), round(stride * row["fs"])) for row in rows),
                first_window_id=first["id"], watermark=watermark, complete=complete,
                stop_before=stopped_at if indexed and not complete else None,
            )
        yield left, right, drafts, boundaries, visited
        if right is None:
            break


def write_episode_versions(repository, scope, profile, watermark, anchor, episodes, heads):
    metadata = {"event_version", "available_at", "decision_watermark", "previous_status",
                "first_detection_available_at", "activated_available_at", "closed_available_at"}
    for change in reconcile(scope, profile, episodes, heads):
        old = heads.get(change["event_id"])
        change = guard_transition(old, change, profile)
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
        yield repository.append_episode(scope, profile.key, anchor, body)
