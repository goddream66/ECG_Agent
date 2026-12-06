"""Calculate a traceable exercise-session measurement from committed ECG."""

from math import isfinite

from agent.repositories.rehab_context_repository import RehabContextRepository
from agent.schema import shift
from agent.state.temporal_aggregation import measurement_summary, seconds

from .rehab import _validate_context


def heart_rate_recovery(store, scope, session_id, until, available_by, *, recovery_seconds=60,
                        window_seconds=10, minimum_coverage=0.8, exercise_end=None):
    if not all(type(value) in (int, float) and isfinite(value)
               for value in (recovery_seconds, window_seconds, minimum_coverage)):
        raise ValueError("heart rate recovery requires finite protocol parameters")
    if not 1 <= window_seconds <= recovery_seconds or not 0 < minimum_coverage <= 1:
        raise ValueError("invalid heart rate recovery measurement protocol")
    result = {
        "method": "ecg-window-peak-minus-recovery-mean-v1", "session_id": session_id,
        "until": until, "available_by": available_by, "recovery_seconds": recovery_seconds,
        "window_seconds": window_seconds, "minimum_coverage": minimum_coverage, "hrr_bpm": None,
    }
    with store.transaction():
        document = RehabContextRepository(store).as_of(scope, session_id, available_by)
        if document is None:
            return result | {"status": "session_unavailable"}
        context = _validate_context(document, scope)
        result.update(session_version=context["session_version"], time_domain_id=context["time_domain_id"])
        phases = [phase for phase in context["phases"] if phase["available_at"] <= available_by]
        exercise = [phase for phase in phases if phase["phase"] == "exercise" and phase["end"] <= until
                    and (exercise_end is None or exercise_end == phase["end"])]
        if len(exercise) != 1 or exercise[0].get("end_status") not in ("observed", "derived"):
            return result | {"status": "exercise_endpoint_unavailable_or_ambiguous"}
        exercise = exercise[0]
        result["exercise_phase"] = exercise
        recovery = [phase for phase in phases if phase["phase"] == "recovery" and phase["start"] == exercise["end"]]
        if len(recovery) != 1 or recovery[0].get("recovery_mode") not in ("active", "passive"):
            return result | {"status": "recovery_protocol_unavailable_or_ambiguous"}
        recovery = recovery[0]
        result["recovery_phase"] = recovery
        if recovery_seconds > seconds(recovery["start"], recovery["end"]):
            return result | {"status": "recovery_window_outside_phase"}
        target = shift(exercise["end"], recovery_seconds)
        start = shift(target, -window_seconds)
        result.update(measurement_start=start, recovery_target=target)
        if target > until:
            return result | {"status": "awaiting_recovery_window"}

        def summarize(left, right):
            rows = [row for row in store.measurements(scope, left, right, available_by)
                    if row["start"] >= left and row["time_basis"] == context["time_domain_id"]
                    and row["raw_quality"] == "usable"]
            summary = measurement_summary(rows, left, right)
            summary["coverage_fraction"] = min(1.0, summary["contributed_seconds"] / seconds(left, right))
            window_ids = set(summary["source_window_ids"])
            summary["measurement_object_ids"] = [row["object_id"] for row in rows if row["object_id"] is not None
                                                  and row["id"] in window_ids]
            return summary

        peak = summarize(exercise["start"], exercise["end"])
        post = summarize(start, target)
    result.update(exercise_measurement=peak, recovery_measurement=post)
    if min(peak["coverage_fraction"], post["coverage_fraction"]) < minimum_coverage:
        return result | {"status": "insufficient_ecg_coverage"}
    return result | {
        "status": "available", "hrr_bpm": round(peak["max_hr_bpm"] - post["mean_hr_bpm"], 3),
    }
