"""Project new repository evidence into an atomic patient state version."""

import json

from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import now, shift
from agent.state.state_builder import closed_trend, monitoring_state, seconds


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
            release = store.observation_horizon(scope, anchor["record"])
            event_end = max(anchor["end"], release["event_time"]) if release else anchor["end"]
            previous = repo.recorded(scope, event_end, now())
            baseline = previous["long_term_state"]["baseline"] if previous else None
            after = repo.projection_cursor(scope)
            revisions = [
                row for row in repo.changes(scope, after, target)
                if row["object_type"] == "ecg_observation" and "revision_id" in json.loads(row["body"])["payload"]
            ]
            if revisions:
                baseline = None
            cutoff = now()
            state, anchor_ids = monitoring_state(store, scope, event_end, cutoff, previous_baseline=baseline)
            if state is None or state["source_refs"]["through_window_id"] != anchor["id"]:
                raise ValueError("projection anchor unavailable")
            baseline = state["long_term_state"]["baseline"]
            components = {"baseline": baseline}
            if state["trend"] is not None:
                components["trend"] = state["trend"]
            if revisions and state["trend"] is not None:
                first = store.first_window_start(scope)
                width = seconds(state["trend"]["since"], state["trend"]["until"])
                for revision in revisions:
                    source = store.window(revision["window_id"])
                    end = shift(first, (int(seconds(first, source["start"]) // width) + 1) * width)
                    while end <= anchor["end"] and shift(end, -width) < source["end"]:
                        if end != state["trend"]["until"]:
                            components[f"trend_revision:{end}"] = closed_trend(store, scope, end, width, cutoff)
                        end = shift(end, width)
            full_evidence = store.snapshot_evidence == "full"
            source_ids = list(anchor_ids)
            if full_evidence:
                refs = state["source_refs"]
                source_ids.extend(refs["coverage_window_ids"])
                source_ids.extend(refs["event_window_ids"])
                source_ids.extend(refs["alert_window_ids"])
                for component in components.values():
                    source_ids.extend(component["source_window_ids"])
            evidence_ids = [
                row["object_id"] for row in repo.evidence_for_windows(
                    scope, source_ids, through=target, until=state["as_of_event_time"],
                    available_by=state["as_of_availability_time"],
                )
            ]
            if full_evidence:
                evidence_ids.extend(refs["af_burden_evidence_ids"])
                evidence_ids.extend(refs["af_episode_evidence_ids"])
            return repo.commit(scope, state, expected_version=repo.head_version(scope), through=target,
                               components=components, evidence_ids=evidence_ids)
    except (ValueError, RuntimeError) as exc:
        if target is not None:
            with store.transaction(write=True):
                repo.record_projection_failure(scope, target, exc)
        raise
