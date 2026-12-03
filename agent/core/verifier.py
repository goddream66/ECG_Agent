"""Verify scope, provenance, time and ECG measurements before using tool results."""

from dataclasses import asdict
import json
from math import isclose

from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.waveform_delivery_repository import WaveformDeliveryRepository
from agent.schema import now
from agent.tools.ecg_window import window_analysis
from agent.tools.state_tools import alert_detail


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
        )} | {"quality": measurement["quality"], "evidence_type": "signal_window"})
    if name == "get_ecg_window_analysis" and result.data:
        recorded = window_analysis(store, task)
        if recorded != result.data or result.window_ids != (task.window_id,):
            issues.append("ecg_window_evidence_mismatch")
        else:
            measurement = recorded["measurement"]
            if measurement["observation_id"] is not None:
                evidence.append({"evidence_type": "physiological_observation", "window_id": task.window_id,
                                 "observation_id": measurement["observation_id"],
                                 "available_at": measurement["available_at"]})
            evidence.extend({
                "evidence_type": "rhythm_observation", "window_id": task.window_id,
                "observation_id": item["observation_id"], "available_at": item["available_at"],
                "producer_version": item["producer_version"],
            } for item in recorded["rhythm"])
    if name == "get_pinned_episode" and result.data:
        if (result.data.get("event_id"), result.data.get("event_version")) != (task.event_id, task.event_version):
            issues.append("episode_version_mismatch")
        elif _scope_or_availability_mismatch(result.data, task, result.data["availability_time"]):
            issues.append("episode_scope_or_availability_mismatch")
        elif not result.window_ids or set(result.window_ids) != set(result.data["source_window_refs"]):
            issues.append("episode_source_references_mismatch")
        else:
            evidence.append({"event_id": task.event_id, "event_version": task.event_version,
                             "available_at": result.data["availability_time"], "evidence_type": "event_episode_version"})
    if name == "get_alert_detail" and result.data:
        if result != alert_detail(store, task):
            issues.append("alert_version_evidence_mismatch")
        else:
            alert = result.data["alert"]
            evidence.append({"alert_id": alert["alert_id"], "alert_version": alert["alert_version"],
                             "available_at": alert["available_at"], "evidence_type": "alert_record_version"})
            evidence.extend({"event_id": episode["event_id"], "event_version": episode["event_version"],
                             "available_at": episode["availability_time"], "evidence_type": "event_episode_version"}
                            for episode in result.data["episodes"])
            evidence.extend({"evaluation_id": evaluation["evaluation_id"], "trigger_id": evaluation["trigger_id"],
                             "trigger_revision": evaluation["trigger_revision"],
                             "available_at": evaluation["knowledge_cutoff"], "evidence_type": "rule_evaluation"}
                            for evaluation in result.data["rule_evaluations"])
    if name in ("get_patient_state", "get_pinned_state") and result.data:
        snapshot = result.data
        if _scope_or_availability_mismatch(snapshot, task, snapshot["as_of_availability_time"]):
            issues.append("snapshot_scope_or_availability_mismatch")
        if snapshot["as_of_event_time"] > task.until:
            issues.append("snapshot_after_query_end")
        if name == "get_pinned_state":
            if snapshot["snapshot_id"] != task.snapshot_id:
                issues.append("snapshot_reference_mismatch")
            elif not issues:
                evidence.append({"snapshot_id": task.snapshot_id, "as_of_event_time": snapshot["as_of_event_time"],
                                 "available_at": snapshot["as_of_availability_time"],
                                 "evidence_type": "patient_state_snapshot"})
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
                        "evidence_type": "physiological_observation",
                    })
    if name == "get_waveform_delivery_evidence" and result.data:
        recorded = WaveformDeliveryRepository(store, task.scope, task.delivery_record_id).interruption(
            task.delivery_interruption_id, task.available_by,
        )
        if recorded != result.data or result.window_ids:
            issues.append("delivery_interruption_evidence_mismatch")
        else:
            evidence.append({"evidence_type": "waveform_delivery_interruption",
                             "interruption_id": task.delivery_interruption_id, "record_id": task.delivery_record_id,
                             "available_at": recorded["detected_at"], "time_basis": recorded["time_basis"]})
    if result.data is None or result.data == []:
        issues.append("no_matching_data")
    elif not evidence:
        issues.append("no_source_evidence")
    if name == "get_hr_trend" and result.data["window_count"] == 0:
        issues.append("no_usable_measurements_in_range")
    if name == "get_latest_window" and evidence and result.data:
        window_id = evidence[0]["window_id"]
        observation = ProjectionRepository(store).effective_observation(task.scope, window_id, task.available_by or now())
        revised = observation is not None and "revision_id" in observation["payload"]
        observation_id = result.data.get("measurement_observation_id")
        if result.data["window_id"] != window_id or (revised and (
            observation_id != observation["object_id"] or result.data["measurement"] != observation["payload"]
        )) or (not revised and observation_id is not None):
            issues.append("latest_measurement_source_mismatch")
        elif revised:
            evidence.append({
                "observation_id": observation_id, "window_id": window_id,
                "available_at": observation["availability_time"], "evidence_type": "physiological_observation",
            })
        quality = observation["payload"]["quality"] if revised else evidence[0]["quality"]
        if quality != "usable":
            issues.append("latest_signal_unusable")
    return list(dict.fromkeys(issues)), evidence


def _scope_or_availability_mismatch(data, task, available_at):
    return (data.get("patient_id"), data.get("monitoring_context_id")) != task.scope or (
        task.available_by is not None and available_at > task.available_by
    )


def verify_completion(definition, plan, attempts):
    if len(plan.steps) != len(attempts):
        return ["plan_incomplete"], []
    issues = [
        issue for step, attempt in zip(plan.steps, attempts)
        if step.role != "context_only" for issue in attempt["issues"]
    ]
    if plan.steps[0].tool_name != definition.output_tool:
        issues.append("task_output_tool_mismatch")
    attempts_by_id = {attempt["step_id"]: attempt for attempt in attempts}
    required_step_ids = {step.step_id for step in plan.steps if step.role != "context_only"}
    checks = []
    for requirement in definition.required_evidence:
        attempt = attempts_by_id.get(requirement.step_id)
        correct_step = (
            attempt is not None and requirement.step_id in required_step_ids and attempt["tool"] == requirement.tool_name
        )
        present = correct_step and any(
            reference.get("evidence_type") == requirement.evidence_type for reference in attempt["evidence"]
        )
        verified = present and not attempt["issues"]
        if not verified and (not correct_step or not attempt["issues"]):
            issues.append("required_evidence_missing")
        verification = "verified" if verified else ("unverified" if present else "missing")
        checks.append(asdict(requirement) | {"status": verification})
    return list(dict.fromkeys(issues)), checks
