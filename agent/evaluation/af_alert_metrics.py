"""AF screening and alert metrics on the VitalAgent Table 8 scoring units."""

from bisect import bisect_right
from collections import Counter
from math import isclose

from agent.data.adapters.iridia_af import FS, WINDOW_SAMPLES
from .cohort_metrics import ratio
from .event_metrics import normalize


PROTOCOL = {
    "version": "af-alert-table8-1",
    "window_seconds": 10,
    "stride_seconds": 10,
    "confirmation_seconds": 30,
    "reference_labels": "iridia_audited_af_majority_full_observable_window_unknown_on_tie_or_uncertain_annotation",
    "alert_attribution": "replay_input_release_bucket_left_open_right_closed",
    "notification_source": "internal_alert_record_created",
    "entry_evidence": "eligible_positive_from_the_selected_frozen_producer",
}
_COUNT_FIELDS = (
    "known_gt_windows", "unknown_gt_windows", "gt_af_windows", "gt_non_af_windows",
    "correct_detection_windows", "unknown_prediction_known_gt_windows", "known_gt_monitoring_seconds",
    "af_notification_af_windows", "af_notification_non_af_windows", "af_notification_unknown_gt_windows",
    "af_episodes", "short_af_episodes", "condition_covered_af_episodes", "alerted_af_episodes",
    "confirmed_by_runtime_af_episodes",
)


def alert_rates(counts):
    """Pool counts and exposure, using the same denominator for each condition."""
    known = counts["known_gt_windows"]
    episodes = counts["af_episodes"]
    missed = episodes - counts["alerted_af_episodes"]
    unmatched = counts["af_notification_non_af_windows"]
    return {
        "counts": dict(counts) | {"missed_af_episodes": missed},
        "metrics": {
            "window_af_detection_accuracy": ratio(counts["correct_detection_windows"], known),
            "af_condition_coverage": ratio(counts["condition_covered_af_episodes"], episodes),
            "alert_false_positive_rate": ratio(unmatched, counts["gt_non_af_windows"]),
            "alert_false_negative_rate": ratio(missed, episodes),
            "unmatched_af_alerts_per_hour": ratio(unmatched, counts["known_gt_monitoring_seconds"] / 3600),
            "runtime_confirmation_coverage": ratio(counts["confirmed_by_runtime_af_episodes"], episodes),
        },
    }


def score_alert_windows(windows, *, episode_alerts=None):
    """Score one ordered record of nonoverlapping VitalAgent-style windows."""
    counts = Counter(dict.fromkeys(_COUNT_FIELDS, 0))
    episode_windows = entry_run = 0
    condition_covered = alerted = confirmed = False
    previous_end = None
    episode_start = first_alert_end = None

    def finish_episode():
        nonlocal episode_windows, entry_run, condition_covered, alerted, confirmed
        nonlocal episode_start, first_alert_end
        if episode_windows:
            counts["af_episodes"] += 1
            counts["short_af_episodes"] += episode_windows < 3
            counts["condition_covered_af_episodes"] += condition_covered
            counts["alerted_af_episodes"] += alerted
            counts["confirmed_by_runtime_af_episodes"] += confirmed
            if episode_alerts is not None:
                episode_alerts.append({"start_s": episode_start, "end_s": previous_end, "first_alert_s": first_alert_end})
        episode_windows = entry_run = 0
        condition_covered = alerted = confirmed = False
        episode_start = first_alert_end = None

    for row in windows:
        start, length = row["offset_s"], row["window_duration_s"]
        if length != PROTOCOL["window_seconds"] or (previous_end is not None and start < previous_end - 1e-6):
            raise ValueError("alert scoring requires ordered, nonoverlapping 10-second windows")
        truth = row["truth_label"]
        if truth not in ("AF", "N", "Other", "Unknown"):
            raise ValueError("invalid AF monitoring reference label")
        if (truth != "AF" or row.get("window_evidence", {}).get("continuity_interrupted")
                or previous_end is not None and not isclose(start, previous_end, abs_tol=1e-6, rel_tol=0)):
            finish_episode()
        previous_end = start + length
        layer = row["af_detection_layer"]
        raw, entry = layer["raw_positive"], layer["entry_positive"]
        if any(value is not None and type(value) is not bool for value in (raw, entry)) or (entry is True and raw is not True):
            raise ValueError("invalid raw or entry-positive evidence")
        notified = row["intervene"] and "af" in row["notified_event_types"]
        if truth == "Unknown":
            counts["unknown_gt_windows"] += 1
            counts["af_notification_unknown_gt_windows"] += notified
            continue
        counts["known_gt_windows"] += 1
        counts["known_gt_monitoring_seconds"] += length
        counts["correct_detection_windows"] += raw is (truth == "AF")
        counts["unknown_prediction_known_gt_windows"] += raw is None
        if truth != "AF":
            counts["gt_non_af_windows"] += 1
            counts["af_notification_non_af_windows"] += notified
            continue
        counts["gt_af_windows"] += 1
        counts["af_notification_af_windows"] += notified
        if episode_start is None:
            episode_start = start
        if notified and first_alert_end is None:
            first_alert_end = previous_end
        episode_windows += 1
        entry_run = entry_run + 1 if entry is True else 0
        condition_covered |= entry_run * length >= PROTOCOL["confirmation_seconds"]
        alerted |= notified
        confirmed |= row.get("runtime_confirmed", False)
    finish_episode()
    return alert_rates(counts)


def detection_confusion(windows):
    """Count positive, negative and unavailable predictions on the primary scoring grid."""
    prediction_names = {True: "positive", False: "negative", None: "unknown"}
    counts = {truth: dict.fromkeys(prediction_names.values(), 0) for truth in ("af", "non_af")}
    for row in windows:
        truth = row["truth_label"]
        if truth == "Unknown":
            continue
        label = row["af_detection_layer"]["raw_positive"]
        counts["af" if truth == "AF" else "non_af"][prediction_names[label]] += 1
    total = sum(value for group in counts.values() for value in group.values())
    unknown = sum(group["unknown"] for group in counts.values())
    return counts | {"prediction_coverage": ratio(total - unknown, total)}


class _Spans:
    def __init__(self, spans):
        self.rows = normalize(spans)
        self.ends = [end for _, end in self.rows]

    def overlap(self, start, end):
        index = bisect_right(self.ends, start)
        overlap = 0.0
        while index < len(self.rows):
            left, right = self.rows[index]
            if left >= end:
                break
            overlap += min(right, end) - max(left, start)
            index += 1
        return overlap


def iridia_alert_windows(screening_rows, actions, references, mask, *, since, until, scope, mode):
    """Project causal replay actions onto a record-aligned scoring grid."""
    observed = _Spans(mask)
    af = _Spans(span for ref in references if ref["duration_audit_status"] == "within_tolerance"
                for span in ref["intervals"])
    uncertain = _Spans(span for ref in references if ref["duration_audit_status"] != "within_tolerance"
                       for span in ref["intervals"])
    first = ((since + WINDOW_SAMPLES - 1) // WINDOW_SAMPLES) * WINDOW_SAMPLES
    evidence = {row["sample_start"]: row["monitoring_positive"] for row in screening_rows}
    buckets = {"alert": set(), "confirmation": set()}
    outside = Counter()
    for action in actions:
        stage = action["stage"]
        if stage not in buckets:
            continue
        # A release at the exact right edge belongs to that producing window.
        edge = ((action["released_until_sample"] + WINDOW_SAMPLES - 1) // WINDOW_SAMPLES) * WINDOW_SAMPLES
        if first < edge <= until:
            buckets[stage].add(edge)
        else:
            outside[stage] += 1
    windows = []
    for index, start in enumerate(range(first, until - WINDOW_SAMPLES + 1, WINDOW_SAMPLES)):
        stop = start + WINDOW_SAMPLES
        left, right = start / FS, stop / FS
        overlap = af.overlap(left, right)
        truth = "Unknown"
        if isclose(observed.overlap(left, right), right - left, abs_tol=1e-6, rel_tol=0) and not uncertain.overlap(left, right):
            half = (right - left) / 2
            if not isclose(overlap, half, abs_tol=1e-6, rel_tol=0):
                truth = "AF" if overlap > half else "N"
        positive = evidence.get(start)
        notified = stop in buckets["alert"]
        windows.append({
            "record_type": "window", "patient_id": scope[0], "segment_id": scope[1], "window_index": index,
            "offset_s": left, "window_duration_s": PROTOCOL["window_seconds"], "truth_label": truth,
            "af_detection_layer": {"mode": mode, "raw_positive": positive, "entry_positive": positive},
            "intervene": notified, "notified_event_types": ["af"] if notified else [],
            "runtime_confirmed": stop in buckets["confirmation"],
        })
    return windows, {stage: outside[stage] for stage in buckets}
