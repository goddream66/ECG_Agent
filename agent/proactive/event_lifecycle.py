"""Lifecycle decisions over aggregated AF candidate support."""

from datetime import datetime

from agent.schema import shift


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
    minimum_duration = profile.minimum_episode_duration_seconds
    enough = (
        len(candidates) >= profile.activation_windows and duration >= max(profile.activation_seconds, minimum_duration)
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
        "activation_assessment": {
            "satisfied": enough, "unique_windows": len(candidates), "conflicting": conflict,
            **({"minimum_episode_duration_seconds": minimum_duration,
                "minimum_episode_duration_satisfied": duration >= minimum_duration} if minimum_duration else {}),
        },
        "termination_assessment": assessment,
        "termination_intervals": termination,
        "termination_boundary": [end, termination[0][0]] if termination_ok else None,
        "right_censored": status == "censored",
        "monitoring_end": watermark if status == "censored" else None,
    }


def evaluate_drafts(drafts, profile, *, watermark, complete=False):
    episodes = []
    for draft in drafts:
        candidates = draft["candidates"]
        conflicts = draft["conflicting_assessment_ids"]
        decision = lifecycle(candidates, draft["negatives"], interrupted=draft["interrupted"],
                             complete=draft["complete"], watermark=draft["cutoff"],
                             profile=profile, conflict=bool(conflicts))
        evidence = episode_evidence(draft, decision, profile)
        episode = decision | evidence | {
            "event_type": "atrial_fibrillation",
            "aggregation_status": "stable" if draft["cutoff"] >= shift(decision["end"], profile.stability_seconds)
            else "open",
            "interruption": draft["interruption"] if decision["status"] == "interrupted" else None,
            "left_censored": draft["left_censored"],
        }
        interruption = episode["interruption"]
        if interruption and interruption.get("kind") == "unobservable":
            episode["continuity_status"] = "interrupted_by_unobservable_gap"
            start, end = interruption["interval"]
            if max(start, episode["end"]) < end:
                episode["unobservable_intervals"] = [[max(start, episode["end"]), end]]
        episodes.append(episode)
    if complete and episodes and episodes[-1]["status"] == "interrupted" and drafts[-1].get("interrupted_at_tail"):
        episodes[-1].update(status="censored", reason="monitoring_ended_after_interruption",
                            right_censored=True, monitoring_end=watermark)
    return episodes


def episode_evidence(draft, decision, profile):
    candidates = draft["candidates"]
    conflicts = draft["conflicting_assessment_ids"]
    termination_ids = decision["termination_assessment"]["assessment_ids"]
    if profile.temporal_cells is None:
        return {
            "boundary_semantics": "window_support",
            "member_windows": [row["window_id"] for row in candidates],
            "candidate_ids": [row["candidate_id"] for row in candidates],
            "assessment_ids": [row["assessment_id"] for row in candidates] + termination_ids + conflicts,
            "conflicting_assessment_ids": conflicts,
        }
    termination = [row for row in draft["negatives"] if row["revision_id"] in termination_ids]
    bridged = draft["bridged"]
    uncertain = draft.get("bridged_indeterminate", ())
    cells = [*candidates, *bridged, *uncertain, *termination]
    members = list(dict.fromkeys(window for row in candidates for window in row["support_window_ids"]))
    decision["activation_assessment"].update(unique_windows=len(members), positive_cell_count=len(candidates))
    assessment_ids = list(dict.fromkeys(item for row in cells for item in row["source_assessment_ids"]))
    decision["termination_assessment"]["cell_revision_ids"] = termination_ids
    decision["termination_assessment"]["assessment_ids"] = list(dict.fromkeys(
        item for row in termination for item in row["source_assessment_ids"]
    ))
    return {
        "boundary_semantics": "temporal_cell_support",
        "member_windows": members,
        "member_cell_ids": [row["cell_id"] for row in candidates],
        "candidate_ids": list(dict.fromkeys(item for row in candidates for item in row["source_candidate_ids"])),
        "assessment_ids": assessment_ids, "conflicting_assessment_ids": [],
        "positive_cells": [
            {"cell_id": row["cell_id"], "cell_version": row["cell_version"], "revision_id": row["revision_id"],
             "source_window_id": row["support_window_ids"][0], "end": row["end"]} for row in candidates
        ],
        "bridged_known_negative_intervals": union((row["start"], row["end"]) for row in bridged),
        "bridged_cell_revision_ids": [row["revision_id"] for row in bridged],
        **({
            "continuity_status": "uncertain_gap",
            "bridged_indeterminate_intervals": union((row["start"], row["end"]) for row in uncertain),
            "bridged_indeterminate_cell_revision_ids": [row["revision_id"] for row in uncertain],
        } if uncertain else {}),
    }


def guard_transition(previous, proposed, profile):
    if not previous:
        return dict(proposed, event_status=proposed["status"])
    result = dict(proposed)
    if result["status"] == "candidate" and (
        previous["status"] in ("active", "closed", "censored") or previous["reason"] == "revised_activation_evidence"
    ):
        result.update(status="interrupted", reason="revised_activation_evidence")
    if result["status"] == "active" and (
        previous["status"] == "closed" or previous["reason"] in
        ("reopen_requires_review", "reopen_after_late_evidence")
    ):
        if profile.allow_reopen:
            result.update(reason="reopen_after_late_evidence")
        else:
            result.update(status="interrupted", reason="reopen_requires_review")
    result["event_status"] = (
        previous.get("event_status", previous["status"]) if result["status"] == "superseded" else result["status"]
    )
    return result
