"""Project AF support burden from persisted temporal cells and episode versions."""

from agent.repositories.af_repository import AFRepository, latest_episodes
from agent.schema import shift
from .schema import AFBurdenProfile
from .temporal_aggregation import seconds


def interval_union(intervals, start, end):
    result = []
    for left, right in sorted((max(start, left), min(end, right)) for left, right in intervals):
        if left >= right:
            continue
        if result and left <= result[-1][1]:
            result[-1][1] = max(right, result[-1][1])
        else:
            result.append([left, right])
    return result


def intersect(first, second):
    i = j = 0
    while i < len(first) and j < len(second):
        left = max(first[i][0], second[j][0])
        right = min(first[i][1], second[j][1])
        if left < right:
            yield [left, right]
        if first[i][1] <= second[j][1]:
            i += 1
        else:
            j += 1


def duration(intervals):
    return round(sum(seconds(start, end) for start, end in intervals), 6)


def exclusions(eligible, start, end):
    intervals = []
    for left, right in eligible:
        if start < left:
            intervals.append({"start": start, "end": left, "reason": "no_determinate_af_cell"})
        start = right
    if start < end:
        intervals.append({"start": start, "end": end, "reason": "no_determinate_af_cell"})
    return intervals


def calculate_burden(cells, episodes, valid, start, end, policy):
    expected = seconds(start, end)
    eligible = interval_union(((cell["start"], cell["end"]) for cell in cells
                               if cell["state"] in ("positive", "negative")), start, end)
    positive = interval_union(((cell["start"], cell["end"]) for cell in cells if cell["state"] == "positive"),
                              start, end)
    coverage_seconds = duration(eligible)
    definition = policy.denominator_definition
    denominator_mask = eligible
    if definition == "elapsed_monitoring_duration":
        denominator = expected
    elif definition == "valid_monitoring_duration":
        denominator_mask = interval_union(valid, start, end)
        denominator = duration(denominator_mask)
    else:
        denominator = coverage_seconds
    references, contributed = [], []
    for episode in episodes:
        if (episode["status"] not in policy.included_statuses
            or not episode.get("activation_assessment", {}).get("satisfied")):
            continue
        support = interval_union(episode["support_intervals"], start, end)
        support = list(intersect(list(intersect(support, positive)), denominator_mask))
        if support:
            contributed.extend(support)
            references.append({"event_id": episode["event_id"], "event_version": episode["event_version"]})

    support = list(intersect(interval_union(contributed, start, end), denominator_mask))
    numerator = duration(support)
    uncovered = round(denominator - duration(intersect(denominator_mask, eligible)), 6)
    unattributed = round(duration(intersect(denominator_mask, positive)) - numerator, 6)
    coverage_ratio = coverage_seconds / expected
    value = None
    reason = None
    if not denominator or not coverage_seconds:
        reason = "no_determinate_af_cells"
    elif coverage_ratio < policy.minimum_coverage_ratio:
        reason = "below_profile_coverage"
    elif definition == "valid_monitoring_duration" and uncovered > 0:
        reason = "valid_signal_contains_unclassified_rhythm"
    else:
        value = numerator / denominator
    partial = coverage_seconds < expected or unattributed > 0
    return {
        "metric_code": "af_episode_support_burden", "value": value, "unit": "fraction",
        "numerator_seconds": numerator, "denominator_seconds": denominator or None,
        "denominator_definition": definition, "period_start_time": start, "period_end_time": end,
        "included_event_ids": [item["event_id"] for item in references], "included_event_versions": references,
        "excluded_intervals": exclusions(eligible, start, end), "coverage_ratio": coverage_ratio,
        "determinate_rhythm_seconds": coverage_seconds, "quality_status": (
            "not_estimable" if value is None else "partial" if partial else "complete"
        ),
        "calculation_method": "confirmed_episode_support_intersected_with_positive_cell_union",
        "calculation_version": "1.0",
        "uncertainty": {"reason": reason, "unclassified_denominator_seconds": uncovered,
                        "unattributed_positive_seconds": unattributed,
                        "lower_bound": value is not None and (uncovered > 0 or unattributed > 0)},
    }


def project_burdens(store, scope, first, end, cutoff, updates):
    repo = AFRepository(store)
    results = []
    for update in updates:
        body = update["payload"]
        policy = AFBurdenProfile(**body["policy"])
        start = max(first, shift(end, -policy.period_seconds))
        if end <= start:
            continue
        cells = repo.cell_versions_as_of(scope, body["profile_key"], start, end, cutoff)
        episodes = latest_episodes(store, scope, end, cutoff, profile_key=body["profile_key"])
        valid = ()
        if policy.denominator_definition == "valid_monitoring_duration":
            valid = ((row["start"], row["end"]) for row in store.measurements(scope, start, end, cutoff)
                     if row["raw_quality"] == "usable")
        burden = calculate_burden(cells, episodes, valid, start, end, policy)
        results.append(burden | {
            "af_profile_id": body["profile_id"], "af_profile_version": body["profile_version"],
            "evidence_object_id": update["object_id"], "coverage_decision_watermark": body["decision_watermark"],
        })
    return results
