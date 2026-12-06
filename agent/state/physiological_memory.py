"""Time-bounded physiological summaries for the VitalAgent memory profile."""

from collections import deque
from datetime import datetime
import json

from agent.repositories.af_repository import AFRepository
from agent.repositories.alert_repository import AlertRepository
from agent.repositories.tool_access import check_tool_deadline
from agent.schema import shift

from .temporal_aggregation import measurement_summary


BASELINE_ALPHA = 0.05
BASELINE_MAX_DEVIATION = 0.20


def adaptive_baseline(store, scope, profile, first, end, cutoff, previous):
    """Update a persisted baseline once per new usable measurement window."""
    if previous is not None and previous.get("policy") != "vitalagent_ema":
        previous = None
    through = previous["computed_through"] if previous else first
    mean = previous["mean_hr_bpm"] if previous else None
    width = profile["medium_seconds"]
    # Include windows straddling the rolling boundary when resuming from a checkpoint.
    seed = max(first, shift(through, -width - profile["window_seconds"]))
    rows = store.measurements(scope, seed, end, cutoff)
    lower, upper = profile["experimental_hr_min"], profile["experimental_hr_max"]
    eligible = [row for row in rows if row["quality"] == "usable" and row["hr"] is not None
                and (lower is None or row["hr"] >= lower) and (upper is None or row["hr"] <= upper)]
    buffer = deque()
    weight = weighted_hr = 0.0
    covered_until = float("-inf")
    through_seconds = datetime.fromisoformat(through).timestamp()
    required = profile["baseline_min_windows"]
    for index, row in enumerate(eligible):
        if index % 128 == 0:
            check_tool_deadline()
        stop = datetime.fromisoformat(row["end"]).timestamp()
        start = max(datetime.fromisoformat(row["start"]).timestamp(), covered_until)
        if start >= stop:
            continue
        covered_until = stop
        hr = row["hr"]
        buffer.append((start, stop, hr))
        weight += stop - start
        weighted_hr += hr * (stop - start)
        boundary = stop - width
        while buffer[0][1] <= boundary:
            left, right, prior_hr = buffer.popleft()
            weight -= right - left
            weighted_hr -= prior_hr * (right - left)
        left, _, prior_hr = buffer[0]
        outside = max(boundary - left, 0)
        if stop <= through_seconds or len(buffer) < required:
            continue
        current = round((weighted_hr - prior_hr * outside) / (weight - outside), 1)
        if mean is None:
            mean = current
        elif mean > 0 and abs(current - mean) / mean < BASELINE_MAX_DEVIATION:
            mean = round((1 - BASELINE_ALPHA) * mean + BASELINE_ALPHA * current, 1)
    recent = measurement_summary(eligible, max(first, shift(end, -width)), end)
    return recent | {
        "mean_hr_bpm": mean, "ready": mean is not None,
        "status": "active" if mean is not None else "provisional" if recent["window_count"] else "initializing",
        "computed_through": end, "policy": "vitalagent_ema",
    }


def short_tachycardia_summary(rows, contributing_ids):
    """Count available short-window heart rates using the VitalAgent threshold."""
    selected = set(contributing_ids)
    readings = [row["hr"] for row in rows if row["id"] in selected]
    return {
        "tachycardia_sample_count": len(readings),
        "tachycardia_ratio": sum(hr > 100 for hr in readings) / len(readings) if readings else None,
    }


def memory_view(store, snapshot):
    """Return signal, rolling state and recent alerts from a verified snapshot."""
    if snapshot is None:
        return None
    signal = snapshot["current_signal_state"]
    row = store.window(signal["window_id"])
    window = json.loads(row["body"])
    scope = snapshot["patient_id"], snapshot["monitoring_context_id"]
    alerts = AlertRepository(store).recent(
        scope, snapshot["as_of_event_time"], snapshot["as_of_availability_time"],
    )
    rhythm = AFRepository(store).rhythm_versions(
        signal["window_id"], snapshot["as_of_event_time"], snapshot["as_of_availability_time"],
    )
    baseline = snapshot["long_term_state"]["baseline"]

    def summary(row):
        return {key: value for key, value in row.items() if key != "source_window_ids"}

    return {
        "snapshot_id": snapshot["snapshot_id"],
        "as_of_event_time": snapshot["as_of_event_time"],
        "as_of_availability_time": snapshot["as_of_availability_time"],
        "memory_model": "vitalagent" if baseline.get("policy") == "vitalagent_ema" else "legacy",
        "signal": {**signal, **{key: window[key] for key in (
            "record_id", "start", "time_basis", "sample_start", "sample_end", "source_asset_ids",
        ) if key in window}},
        "state": {
            "current": snapshot["current_physiological_state"],
            "short": summary(snapshot["short_term_state"]) | {"rhythm": [
                {key: entry.get(key) for key in (
                    "observation_id", "producer", "label", "status", "score", "score_semantics", "quality",
                )} for entry in rhythm
            ]},
            "medium": summary(snapshot["medium_term_state"]),
            "long": {"baseline": summary(baseline), "af_burden": snapshot["long_term_state"]["af_burden"],
                     "last_closed_trend": summary(snapshot["trend"]) if snapshot["trend"] else None},
            "coverage": snapshot["data_coverage"],
            "unresolved_items": snapshot["unresolved_items"],
        },
        "alerts": [{key: getattr(alert, key) for key in (
            "alert_id", "alert_version", "alert_type", "event_time", "priority", "status", "source_window_id",
        )} for alert in alerts[:5]],
    }
