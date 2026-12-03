"""Verify scope, provenance, time and ECG measurements before using tool results."""

import json
from math import isclose

from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import now


def verify(store, task, name, result):
    issues = []
    evidence = []
    for window_id in dict.fromkeys(result.window_ids):
        row = store.window(window_id)
        if row is None or (row["patient"], row["stream"]) != task.scope:
            issues.append("window_source_mismatch")
            continue
        if row["end"] > task.until:
            issues.append("window_after_query_end")
            continue
        if task.available_by is not None and row["processed"] > task.available_by:
            issues.append("evidence_after_availability_cutoff")
            continue
        body = json.loads(row["body"])
        measurement = body["measurement"]
        hr, rr = measurement["heart_rate_bpm"], measurement["median_rr_ms"]
        if measurement["quality"] == "usable":
            if hr is None or rr is None or rr <= 0 or not isclose(hr * rr, 60000, abs_tol=1):
                issues.append("inconsistent_hr_rr")
        elif hr is not None or rr is not None:
            issues.append("measurement_on_unusable_signal")
        evidence.append({key: body[key] for key in (
            "window_id", "record_id", "source_ref", "start", "end", "time_basis", "processed_at",
            "analyzer_version",
        )} | {"quality": measurement["quality"]})
    if name == "get_pinned_episode" and result.data:
        if (result.data.get("event_id"), result.data.get("event_version")) != (task.event_id, task.event_version):
            issues.append("episode_version_mismatch")
        else:
            evidence.append({"event_id": task.event_id, "event_version": task.event_version,
                             "available_at": result.data["availability_time"]})
    if name in ("get_patient_state", "get_pinned_state") and result.data:
        if name == "get_pinned_state" and result.data.get("snapshot_id") != task.snapshot_id:
            issues.append("snapshot_reference_mismatch")
        physiology = result.data["current_physiological_state"]
        observation_id = physiology["source_observation_id"]
        if observation_id is not None:
            observation = ProjectionRepository(store).observation(
                task.scope, observation_id, physiology["source_window_id"], task.until,
                task.available_by or now(),
            )
            if observation is None:
                issues.append("physiology_observation_unavailable")
            else:
                fields = ("heart_rate_bpm", "median_rr_ms")
                if any(observation["payload"].get(key) != physiology[key] for key in fields):
                    issues.append("physiology_observation_mismatch")
                else:
                    evidence.append({
                        "observation_id": observation_id, "window_id": physiology["source_window_id"],
                        "available_at": observation["availability_time"],
                    })
    if result.data is None or result.data == []:
        issues.append("no_matching_data")
    elif not evidence:
        issues.append("no_source_evidence")
    if name == "get_hr_trend" and result.data["window_count"] == 0:
        issues.append("no_usable_measurements_in_range")
    if name == "get_latest_window" and evidence and evidence[0]["quality"] != "usable":
        issues.append("latest_signal_unusable")
    return list(dict.fromkeys(issues)), evidence


def verify_completion(plan, attempts):
    if len(plan.steps) != len(attempts):
        return ["plan_incomplete"]
    return list(dict.fromkeys(
        issue for step, attempt in zip(plan.steps, attempts)
        if step.role != "context_only"
        for issue in attempt["issues"]
    ))
