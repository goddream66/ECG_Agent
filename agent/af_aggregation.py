"""AF support union, conservative continuity checks, and episode reconciliation."""

from .af_lifecycle import lifecycle
from .schema import stable_id


def aggregate(assessments, profile, *, step_by_window, watermark, complete=False):
    episodes = []
    candidates, negatives = [], []
    previous = None
    conflict_ids = []

    def flush(*, interrupted=False, complete=False, cutoff=watermark, interruption=None):
        if candidates:
            decision = lifecycle(candidates, negatives, interrupted=interrupted, complete=complete,
                                 watermark=cutoff, profile=profile, conflict=bool(conflict_ids))
            episodes.append(decision | {
                "event_type": "atrial_fibrillation", "boundary_semantics": "window_support",
                "member_windows": [row["window_id"] for row in candidates],
                "candidate_ids": [row["candidate_id"] for row in candidates],
                "assessment_ids": [row["assessment_id"] for row in candidates]
                + decision["termination_assessment"]["assessment_ids"] + conflict_ids,
                "conflicting_assessment_ids": conflict_ids.copy(),
                "interruption": interruption if decision["status"] == "interrupted" else None,
                "left_censored": bool(assessments and candidates[0] is assessments[0]),
            })
        candidates.clear()
        negatives.clear()
        conflict_ids.clear()

    for row in assessments:
        discontinuous = previous is not None and (
            row["gap"] or row["stream_key"] != previous["stream_key"]
            or row["sample_start"] != previous["sample_start"] + step_by_window[previous["window_id"]]
            or row["start"] > previous["end"]
        )
        if discontinuous or row["status"] not in ("candidate", "not_candidate"):
            flush(interrupted=True, cutoff=min(watermark, row["start"]), interruption={
                "assessment_id": row["assessment_id"],
                "reason": "stream_discontinuity" if discontinuous else row["reason"],
            })
        if row["status"] == "candidate":
            if candidates and row["start"] > candidates[-1]["end"]:
                # A later positive window cannot supply the stability watermark for
                # a negative interval that overlaps its own support.
                negatives[:] = [item for item in negatives if item["end"] <= row["start"]]
                flush(interrupted=True, cutoff=min(watermark, row["start"]))
            elif negatives:
                conflict_ids.extend(item["assessment_id"] for item in negatives)
                negatives.clear()
            candidates.append(row)
        elif row["status"] == "not_candidate" and candidates:
            negatives.append(row)
        previous = row
    flush(complete=complete)
    if complete and episodes and episodes[-1]["status"] == "interrupted":
        episodes[-1].update(status="censored", reason="monitoring_ended_after_interruption",
                            right_censored=True, monitoring_end=watermark)
    return episodes


def reconcile(scope, profile, drafts, heads):
    """Retain anchor identities through splits and pick a stable merge survivor."""
    assigned = set()
    changes = []
    for draft in drafts:
        members = set(draft["member_windows"])
        compatible = sorted(event_id for event_id, old in heads.items()
                            if old["status"] not in ("superseded",)
                            and old["anchor_window_id"] in members and event_id not in assigned)
        related = sorted(event_id for event_id, old in heads.items()
                         if old["status"] not in ("superseded", "retracted")
                         and members.intersection(old["member_windows"]))
        survivor = compatible[0] if compatible else None
        anchor = heads[survivor]["anchor_window_id"] if survivor else draft["member_windows"][0]
        event_id = survivor or stable_id("af-episode-v1", scope, profile.key, anchor)
        previous = heads.get(event_id)
        body = draft | {"event_id": event_id, "anchor_window_id": anchor,
                        "merged_from_event_ids": sorted(set(compatible[1:]) | set(
                            previous.get("merged_from_event_ids", ()) if previous else ()
                        )),
                        "split_from_event_ids": sorted(set(related) - set(compatible) - {event_id})
                        if not survivor else previous.get("split_from_event_ids", [])}
        if previous and previous["status"] in ("active", "closed", "censored") and body["status"] == "candidate":
            body.update(status="interrupted", reason="revised_activation_evidence")
        if previous and body["status"] == "active" and (
            previous["status"] == "closed" or previous["reason"] in
            ("reopen_requires_review", "reopen_after_late_evidence")
        ):
            if profile.allow_reopen:
                body.update(reason="reopen_after_late_evidence")
            else:
                body.update(status="interrupted", reason="reopen_requires_review")
        changes.append(body)
        assigned.add(event_id)
        for merged in compatible[1:]:
            changes.append(heads[merged] | {
                "status": "superseded", "reason": "merged_into_episode", "merged_into_event_id": event_id,
            })
            assigned.add(merged)
    for event_id, old in heads.items():
        if event_id not in assigned and old["status"] not in ("retracted", "superseded"):
            changes.append(old | {"status": "retracted", "reason": "anchor_no_longer_effective"})
    return changes
