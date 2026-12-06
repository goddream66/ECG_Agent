"""AF support union, conservative continuity checks, and episode reconciliation."""

from agent.schema import stable_id
from agent.state.temporal_aggregation import seconds

QUIET_BOUNDARY_INTERVAL = 16


def build_drafts(assessments, *, step_by_window, watermark, complete=False):
    if not assessments:
        return []
    drafts, _, _, _ = scan_drafts(
        ((row, step_by_window[row["window_id"]]) for row in assessments),
        first_window_id=assessments[0]["window_id"], watermark=watermark, complete=complete,
    )
    return drafts


def scan_drafts(rows, *, first_window_id, watermark, complete=False, stop_before=None,
                known_negative_bridge=0, indeterminate_bridge=0):
    """Scan through a proven reset window, or finish the trailing draft at the watermark."""
    episodes = []
    boundaries = []
    candidates, negatives, bridged = [], [], []
    pending_indeterminate, bridged_indeterminate = [], []
    previous = None
    previous_step = None
    conflict_ids = []
    latest_boundary = None
    visited = 0
    last_observable_position = 0
    right = None

    def flush(*, interrupted=False, complete=False, cutoff=watermark, interruption=None):
        if candidates:
            episodes.append({
                "candidates": candidates.copy(), "negatives": negatives.copy(), "bridged": bridged.copy(),
                "bridged_indeterminate": bridged_indeterminate.copy(),
                "interrupted": interrupted, "complete": complete, "cutoff": cutoff,
                "conflicting_assessment_ids": conflict_ids.copy(),
                "interruption": interruption, "flush_position": visited,
                "left_censored": candidates[0]["window_id"] == first_window_id,
            })
        candidates.clear()
        negatives.clear()
        bridged.clear()
        bridged_indeterminate.clear()
        pending_indeterminate.clear()
        conflict_ids.clear()

    def interrupt(row, *, discontinuous=False):
        reason = "stream_discontinuity" if discontinuous else row["reason"]
        evidence = {"assessment_id": row["assessment_id"], "reason": reason}
        if "cell_id" in row:
            evidence.update(cell_id=row["cell_id"], cell_version=row["cell_version"], cell_state=row["state"])
            if discontinuous and previous["end"] < row["start"]:
                evidence.update(kind="unobservable", interval=[previous["end"], row["start"]])
            elif row["state"] in ("unobservable", "indeterminate"):
                evidence.update(kind=row["state"], interval=[row["start"], row["end"]])
        flush(interrupted=True, cutoff=min(watermark, row["start"]), interruption=evidence)

    for row, step in rows:
        visited += 1
        if row["status"] in ("candidate", "not_candidate"):
            last_observable_position = visited
        had_candidates = bool(candidates)
        discontinuous = previous is not None and (
            row["gap"] or row["stream_key"] != previous["stream_key"]
            or row["sample_start"] != previous["sample_start"] + previous_step
            or row["start"] > previous["end"]
        )
        if (indeterminate_bridge and candidates and not negatives and not discontinuous
                and row.get("state") == "indeterminate"
                and seconds(candidates[-1]["end"], row["end"]) <= indeterminate_bridge):
            pending_indeterminate.append(row)
            previous, previous_step = row, step
            continue
        joins_indeterminate = bool(pending_indeterminate and row["status"] == "candidate" and not discontinuous)
        if pending_indeterminate:
            if joins_indeterminate:
                bridged_indeterminate.extend(pending_indeterminate)
                pending_indeterminate.clear()
            else:
                interrupt(pending_indeterminate[0])
        if discontinuous or row["status"] not in ("candidate", "not_candidate"):
            interrupt(row, discontinuous=discontinuous)
        if row["status"] == "candidate" and candidates and row["start"] > candidates[-1]["end"] and not joins_indeterminate:
            gap_start = candidates[-1]["end"]
            if negatives and seconds(gap_start, row["start"]) <= known_negative_bridge:
                bridged.extend(negatives)
                negatives.clear()
            else:
                # A later positive cannot stabilize negative evidence overlapping its support.
                negatives[:] = [item for item in negatives if item["end"] <= row["start"]]
                flush(interrupted=True, cutoff=min(watermark, row["start"]))
        if not candidates:
            latest_boundary = row["end"]
            if not boundaries or had_candidates or row["status"] == "candidate" or visited % QUIET_BOUNDARY_INTERVAL == 0:
                boundaries.append(latest_boundary)
            if stop_before is not None and stop_before(latest_boundary):
                right = latest_boundary
                break
        if row["status"] == "candidate":
            if negatives:
                conflict_ids.extend(item["assessment_id"] for item in negatives)
                negatives.clear()
            candidates.append(row)
        elif row["status"] == "not_candidate" and candidates:
            negatives.append(row)
        previous, previous_step = row, step
    if right is None:
        if pending_indeterminate:
            interrupt(pending_indeterminate[0])
        else:
            flush(complete=complete)
        if complete and episodes and episodes[-1]["interrupted"]:
            episodes[-1]["interrupted_at_tail"] = last_observable_position < episodes[-1]["flush_position"]
    if latest_boundary is not None and latest_boundary != boundaries[-1]:
        boundaries.append(latest_boundary)
    return episodes, boundaries, right, visited


def reconcile(scope, profile, drafts, heads):
    """Retain anchor identities through splits and pick a stable merge survivor."""
    assigned = set()
    changes = []
    for draft in drafts:
        cell_mode = "member_cell_ids" in draft
        membership = "member_cell_ids" if cell_mode else "member_windows"
        anchor_key = "anchor_cell_id" if cell_mode else "anchor_window_id"
        members = set(draft[membership])
        compatible = sorted(event_id for event_id, old in heads.items()
                            if old["status"] != "superseded" and old[anchor_key] in members and event_id not in assigned)
        related = sorted(event_id for event_id, old in heads.items()
                         if old["status"] not in ("superseded", "retracted") and members.intersection(old[membership]))
        survivor = compatible[0] if compatible else None
        anchor = heads[survivor][anchor_key] if survivor else draft[membership][0]
        event_id = survivor or stable_id("af-episode-v1", scope, profile.key, anchor)
        previous = heads.get(event_id)
        cell_anchor = {}
        source_window = anchor
        if cell_mode:
            cell = next(cell for cell in draft["positive_cells"] if cell["cell_id"] == anchor)
            source_window = cell["source_window_id"]
            cell_anchor = {"anchor_cell_id": anchor, "anchor_cell_end": cell["end"]}
        body = draft | cell_anchor | {"event_id": event_id, "anchor_window_id": source_window,
                        "merged_from_event_ids": sorted(set(compatible[1:]) | set(
                            previous.get("merged_from_event_ids", ()) if previous else ()
                        )),
                        "split_from_event_ids": sorted(set(related) - set(compatible) - {event_id})
                        if not survivor else previous.get("split_from_event_ids", [])}
        changes.append(body)
        assigned.add(event_id)
        for merged in compatible[1:]:
            changes.append(heads[merged] | {
                "status": "superseded", "aggregation_status": "superseded", "reason": "merged_into_episode", "merged_into_event_id": event_id,
            })
            assigned.add(merged)
    for event_id, old in heads.items():
        if event_id not in assigned and old["status"] not in ("retracted", "superseded"):
            changes.append(old | {"status": "retracted", "reason": "anchor_no_longer_effective"})
    return changes
