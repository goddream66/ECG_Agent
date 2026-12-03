"""Lifecycle decisions over aggregated AF candidate support."""

from datetime import datetime

from .schema import shift


def seconds(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def union(intervals):
    result = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return result


def termination_assessment(negative, end, watermark, profile):
    intervals, ids = [], []
    duration = 0.0
    ready_at = None
    for item in negative:
        start, stop = item["start"], item["end"]
        if start < end or stop > watermark:
            continue
        ids.append(item["assessment_id"])
        if intervals and start <= intervals[-1][1]:
            if stop > intervals[-1][1]:
                duration += seconds(intervals[-1][1], stop)
                intervals[-1][1] = stop
        else:
            intervals.append([start, stop])
            duration += seconds(start, stop)
        if (len(ids) >= profile.termination_windows and duration >= profile.termination_seconds
                and duration / seconds(end, stop) >= profile.termination_coverage):
            ready_at = shift(stop, profile.allowed_lateness_seconds + profile.stability_seconds)
            # Freeze the first qualifying prefix. Later negatives do not move its deadline.
            break
    return {
        "status": ("satisfied" if watermark >= ready_at else "waiting_for_watermark") if ready_at
        else ("insufficient_negative_coverage" if ids else "no_eligible_negative_evidence"),
        "assessment_ids": ids, "intervals": intervals, "supported_seconds": duration,
        "ready_at_event_time": ready_at,
    }


def lifecycle(candidates, negative, *, interrupted, complete, watermark, profile, conflict):
    support = union((item["start"], item["end"]) for item in candidates)
    start, end = support[0][0], support[-1][1]
    duration = sum(seconds(left, right) for left, right in support)
    enough = (
        len(candidates) >= profile.activation_windows and duration >= profile.activation_seconds
        and duration / seconds(start, end) >= profile.activation_coverage and not conflict
    )
    assessment = termination_assessment(negative, end, watermark, profile)
    termination = assessment["intervals"]
    termination_ok = enough and assessment["status"] == "satisfied"
    status = "active" if enough else "candidate"
    reason = "support_satisfied" if enough else "insufficient_activation_evidence"
    if termination_ok:
        status, reason = "closed", "eligible_negative_coverage"
    elif complete:
        status, reason = "censored", "monitoring_ended_without_termination"
    elif interrupted:
        status, reason = "interrupted", "unknown_or_discontinuous_evidence"
    return {
        "status": status, "reason": reason, "support_intervals": support,
        "supported_duration_seconds": duration, "start": start, "end": end,
        "pending_end": bool(enough and termination and status == "active"),
        "activation_assessment": {"satisfied": enough, "unique_windows": len(candidates),
                                  "conflicting": conflict},
        "termination_assessment": assessment,
        "termination_intervals": termination,
        "termination_boundary": [end, termination[0][0]] if termination_ok else None,
        "right_censored": status == "censored",
        "monitoring_end": watermark if status == "censored" else None,
    }
