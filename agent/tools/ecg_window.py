"""Read stored ECG window analysis at matching event and knowledge cutoffs."""

import json

from agent.core.contracts import ToolResult
from agent.repositories.af_repository import AFRepository
from agent.streaming.rr_screening import measurement_at


def window_analysis(store, task):
    row = store.window(task.window_id)
    if (row is None or (row["patient"], row["stream"]) != task.scope
            or row["end"] > task.until or row["processed"] > task.available_by):
        return None
    window = json.loads(row["body"])
    measurement, observation_id, available = measurement_at(store, task.scope, window, task.available_by, "effective")
    release = store.observation_horizon(task.scope, row["record"], task.available_by)
    watermark = min(task.until, max(row["end"], release["event_time"])) if release else row["end"]
    rhythm = AFRepository(store).rhythm_versions(task.window_id, watermark, task.available_by)
    labels = set()
    for item in rhythm:
        metadata = item.get("provenance") or {}
        if "measurement_observation_id" in metadata:
            item["uses_current_measurement"] = metadata["measurement_observation_id"] == observation_id
        reason = metadata.get("reason")
        if item["status"] != "success":
            item["screening_status"] = item["status"]
        elif item["label"] == "analysis_unavailable":
            item["screening_status"] = "rejected"
        else:
            item["screening_status"] = "available"
            labels.add(item["label"])
        item["reason"] = reason
    conflict = {"AF_suspected", "non_AF_or_other"} <= labels or any(
        bool((item.get("provenance") or {}).get("conflict")) for item in rhythm
    )
    peaks = measurement.get("rr_intervals_ms")
    diagnostics = measurement.get("measurement_quality")
    method = measurement.get("revision_provenance", {}).get("method", window["analyzer_version"])
    return {
        "window_id": task.window_id,
        "source": {key: window.get(key) for key in (
            "patient_id", "stream_id", "record_id", "source_ref", "start", "end", "time_basis", "lead",
            "sampling_rate_hz", "sample_start", "sample_end", "source_spans", "source_asset_ids",
        )},
        "raw_quality": measurement.get("raw_quality_status", measurement["quality"]),
        "raw_quality_assessment": measurement.get("raw_quality_assessment"),
        "measurement": {
            "observation_id": observation_id, "available_at": available, "version": window["analyzer_version"],
            "method": method, "quality": measurement["quality"], "reason": measurement.get("reason"),
            "heart_rate_bpm": measurement.get("heart_rate_bpm"), "median_rr_ms": measurement.get("median_rr_ms"),
            "rr_count": len(peaks) if peaks is not None else None, "diagnostics": diagnostics,
        },
        "rhythm": rhythm, "rhythm_status": "reported" if rhythm else "not_computed",
        "branch_disagreement": conflict, "source_watermark": watermark,
    }


def get_ecg_window_analysis(store, task):
    analysis = window_analysis(store, task)
    return ToolResult(analysis, (task.window_id,) if analysis is not None else ())
