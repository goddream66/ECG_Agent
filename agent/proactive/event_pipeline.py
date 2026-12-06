"""Orchestrate AF detection, aggregation and lifecycle within a replay transaction."""

from bisect import bisect_right
from collections import deque
from contextlib import closing
from dataclasses import asdict
import json

from agent.processing.observations import RhythmObservation
from agent.repositories.af_repository import AFRepository, import_observation
from agent.repositories.monitoring_end_repository import MonitoringEndRepository
from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import now, shift
from .event_aggregator import reconcile, scan_drafts
from .event_lifecycle import evaluate_drafts, guard_transition
from .event_detector import assess
from .temporal_cells import CELL_SECONDS, aggregation_row, rebuild_cells


def replay_af(store, scope, profile, *, until=None, complete=False, observations=()):
    with store.transaction(write=True):
        return apply_af_replay(store, scope, profile, until=until, complete=complete, observations=observations)


def apply_af_replay(store, scope, profile, *, until=None, complete=False, observations=()):
    if not store.db.in_transaction:
        raise RuntimeError("AF replay requires a write transaction")
    imported = sum(import_observation(store, scope, item) for item in observations)
    repository = AFRepository(store)
    final = store.latest(scope)
    if final is None:
        raise ValueError("AF replay requires committed ECG windows")
    state = repository.bind_profile(scope, profile)
    release = store.observation_horizon(scope, final["record"])
    ceiling = max(final["end"], release["event_time"]) if release else final["end"]
    watermark = until or ceiling
    if state["complete"] and until is None and final["end"] <= state["watermark"]:
        # A migrated completed replay retains its recorded endpoint.
        watermark = state["watermark"]
    if watermark > ceiling:
        raise ValueError("AF decision watermark exceeds released ECG evidence")
    if complete and not state["complete"]:
        if watermark != ceiling:
            raise ValueError("the final ECG release watermark is required to end this replay")
        endings = MonitoringEndRepository(store, scope)
        end = endings.get()
        waveform = (json.loads(final["body"]).get("window_identity") or {}).get("source_kind") == "waveform_journal"
        if end or waveform:
            if not endings.ready_for_af(end, profile):
                raise ValueError("waveform monitoring end and required rhythm receipts must be ready")
    latest = store.latest(scope, watermark)
    if latest is None:
        raise ValueError("AF replay requires committed ECG windows at the requested watermark")
    if state["watermark"] and watermark < state["watermark"]:
        raise ValueError("AF replay watermark cannot move backwards")
    if state["complete"] and watermark != state["watermark"]:
        raise ValueError("a completed AF replay may be revised only at its final watermark")
    complete = complete or bool(state["complete"])
    settings = store.monitoring_profile(scope)
    stride = settings.get("stride_seconds") or settings["window_seconds"]
    if profile.temporal_cells and (stride != CELL_SECONDS or settings["window_seconds"] != 2 * CELL_SECONDS):
        raise ValueError("AF temporal cells require 10-second windows and a five-second stride")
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
    aggregation_dirty = dirty
    if profile.temporal_cells:
        aggregation_dirty = rebuild_cells(repository, scope, profile, watermark, dirty)
        report["updated_temporal_cells"] = len(aggregation_dirty)
        report["aggregated_cells"] = 0
    indexed = repository.boundary_before(scope, profile.key, "~") is not None
    if indexed and checkpoint and not aggregation_dirty and watermark == checkpoint["event_watermark"] and complete == checkpoint["complete"]:
        count = checkpoint["episode_count"]
        repository.save_processing_checkpoint(scope, profile.key, latest["id"], cutoff, watermark, complete, count)
        return dict(report, episode_count=count)

    if not checkpoint or watermark != checkpoint["event_watermark"] or complete != checkpoint["complete"]:
        aggregation_dirty.append(latest["end"])
    pending = []
    changed_episodes = set()
    changed_cells = set(aggregation_dirty) if profile.temporal_cells else set()
    anchor = json.loads(latest["body"])
    for left, right, drafts, boundaries, visited in aggregate_ranges(
        repository, scope, profile.key, watermark, complete, sorted(set(aggregation_dirty)), stride, indexed,
        **({"cells": profile.temporal_cells} if profile.temporal_cells else {}),
    ):
        episodes = evaluate_drafts(drafts, profile, watermark=watermark, complete=complete)
        heads = repository.episode_heads(scope, profile.key, left, right)
        for sequence, episode in write_episode_versions(repository, scope, profile, watermark, anchor, episodes, heads):
            pending.append(sequence)
            if profile.temporal_cells:
                changed_episodes.add(episode["anchor_cell_end"])
        repository.replace_boundaries(scope, profile.key, left, right, boundaries)
        if profile.temporal_cells:
            report["aggregated_cells"] += visited
        else:
            report["aggregated_windows"] += visited
    if changed_cells or changed_episodes:
        pending.extend(reconcile_continuations(repository, scope, profile, watermark, anchor,
                                               changed_cells, changed_episodes))
    projection = ProjectionRepository(store)
    target = max(pending, default=0)
    if profile.af_burden is not None:
        payload = {
            "profile_key": profile.key, "profile_id": profile.profile_id, "profile_version": profile.version,
            "policy": asdict(profile.af_burden), "decision_watermark": watermark,
            "rhythm_change_seq": cutoff, "complete": complete,
        }
        seq, _ = projection.append(
            dict(anchor, processed_at=now()), "af_coverage_update", payload,
            identity=[profile.key, watermark, cutoff, complete],
        )
        target = max(target, seq)
    if target:
        projection.enqueue(scope, target)
    repository.advance_profile(scope, profile, watermark, complete)
    count = repository.episode_count(scope, profile.key)
    repository.save_processing_checkpoint(scope, profile.key, latest["id"], cutoff, watermark, complete, count)
    return dict(report, episode_versions_written=len(pending), episode_count=count)


def aggregate_ranges(repository, scope, key, watermark, complete, dirty, stride, indexed, *, cells=None):
    first = repository.first_cell(scope, key) if cells else repository.first_window(scope)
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

        query = repository.cell_heads if cells else repository.assessment_heads
        with closing(right_candidates), closing(query(scope, key, watermark, since=left)) as rows:
            evidence = (json.loads(row["body"]) for row in rows) if cells else None
            scan_rows = ((aggregation_row(row), row["stride_samples"]) for row in evidence) if cells else (
                (json.loads(row["body"]), round(stride * row["fs"])) for row in rows
            )
            drafts, boundaries, right, visited = scan_drafts(
                scan_rows, first_window_id=first["id"], watermark=watermark, complete=complete,
                stop_before=stopped_at if indexed and not complete else None,
                known_negative_bridge=cells.max_bridge_known_negative_seconds if cells else 0,
                indeterminate_bridge=cells.max_bridge_indeterminate_seconds if cells else 0,
            )
        yield left, right, drafts, boundaries, visited
        if right is None:
            break


VERSION_FIELDS = {"event_version", "available_at", "decision_watermark", "previous_status",
                  "first_detection_available_at", "activated_available_at", "closed_available_at"}
CONTINUATION_FIELDS = {"possible_continuation_of", "preceding_unobservable_interval"}


def write_episode_versions(repository, scope, profile, watermark, anchor, episodes, heads):
    for change in reconcile(scope, profile, episodes, heads):
        old = heads.get(change["event_id"])
        change = guard_transition(old, change, profile)
        change.update(profile_id=profile.profile_id, profile_version=profile.version)
        if old:
            change.update({name: old[name] for name in CONTINUATION_FIELDS if name in old})
        persisted = save_episode_revision(repository, scope, profile.key, watermark, anchor, change, old)
        if persisted is not None:
            yield persisted


def save_episode_revision(repository, scope, key, watermark, anchor, change, old, *, continuation_only=False):
    change = {k: v for k, v in change.items() if k not in VERSION_FIELDS}
    if old and change == {k: v for k, v in old.items() if k not in VERSION_FIELDS}:
        return None
    version = (old["event_version"] if old else 0) + 1
    written = now()
    prior_status = old["status"] if old else None
    status = change["status"]
    body = change | {
        "event_version": version, "available_at": written, "decision_watermark": watermark,
        "previous_status": old["previous_status"] if continuation_only else prior_status,
        "first_detection_available_at": old["first_detection_available_at"] if old else written,
        "activated_available_at": written if status == "active" and prior_status != "active"
        else old.get("activated_available_at") if old else None,
        "closed_available_at": written if status == "closed" and prior_status != "closed"
        else old.get("closed_available_at") if old else None,
    }
    return repository.append_episode(scope, key, anchor, body, transition=not continuation_only), body


def reconcile_continuations(repository, scope, profile, watermark, anchor, changed_cells, changed_episodes):
    # Changes around one fragment can also affect the link on its successor.
    coordinates = sorted(changed_cells | changed_episodes | {shift(end, 0.000001) for end in changed_episodes})
    key = profile.key
    index = 0
    while index < len(coordinates):
        end, fragment = repository.effective_episode_neighbor(scope, key, coordinates[index])
        if fragment is None:
            break
        _, predecessor = repository.effective_episode_neighbor(scope, key, end, before=True)
        updated = {name: value for name, value in fragment.items() if name not in CONTINUATION_FIELDS}
        if is_possible_continuation(repository, scope, key, predecessor, fragment):
            updated.update(possible_continuation_of=[predecessor["event_id"]],
                           preceding_unobservable_interval=[predecessor["end"], fragment["start"]])
        persisted = save_episode_revision(repository, scope, key, watermark, anchor, updated, fragment,
                                          continuation_only=True)
        if persisted is not None:
            yield persisted[0]
        index = bisect_right(coordinates, end, lo=index)


def is_possible_continuation(repository, scope, key, prior, fragment):
    if (prior is None or prior.get("continuity_status") != "interrupted_by_unobservable_gap"
            or prior["status"] != "interrupted" or prior["end"] >= fragment["start"]):
        return False
    left = repository.store.window(prior["anchor_window_id"])
    right = repository.store.window(fragment["anchor_window_id"])
    return (left is not None and right is not None and left["record"] == right["record"]
            and not repository.gap_has_observed_cells(scope, key, prior["end"], fragment["start"]))
