"""Evaluate long-record AF window scores with independent reference labels."""

from bisect import bisect_right

from agent.data.adapters.iridia_af import FS, WINDOW_SAMPLES
from .cohort_metrics import ratio
from .event_metrics import normalize


COUNT_FIELDS = (
    "tp", "fp", "fn", "tn", "af_abstained", "non_af_abstained",
    "excluded_outside_mask", "excluded_reference_boundary_or_censoring",
)


def contains(start, end, intervals, starts):
    at = bisect_right(starts, start) - 1
    return at >= 0 and end <= intervals[at][1]


def count_windows(record, threshold, *, label_mode=False):
    mask = normalize(record["benchmark_mask"])
    mask_starts = [left for left, _ in mask]
    known_af = normalize(part for reference in record["references"] if not reference.get("censored")
                         for part in reference["intervals"])
    known_starts = [left for left, _ in known_af]
    all_af = normalize(part for reference in record["references"] for part in reference["intervals"])
    reference_ends = [right for _, right in all_af]
    counts = dict.fromkeys(COUNT_FIELDS, 0)
    for window in record["windows"]:
        start = window["sample_start"] / FS
        end = (window["sample_start"] + WINDOW_SAMPLES) / FS
        if not contains(start, end, mask, mask_starts):
            counts["excluded_outside_mask"] += 1
            continue
        positive = contains(start, end, known_af, known_starts)
        first_overlapping = bisect_right(reference_ends, start)
        if not positive and first_overlapping < len(all_af) and all_af[first_overlapping][0] < end:
            counts["excluded_reference_boundary_or_censoring"] += 1
            continue
        if label_mode:
            label = window.get("label")
            predicted = label == "AF_suspected" if label in ("AF_suspected", "non_AF_or_other") else None
        else:
            score = window.get("score")
            predicted = score >= threshold if score is not None else None
        if predicted is None or window["raw_quality"] != "usable":
            category = "af_abstained" if positive else "non_af_abstained"
        elif predicted:
            category = "tp" if positive else "fp"
        else:
            category = "fn" if positive else "tn"
        counts[category] += 1
    return counts


def summarize_windows(counts):
    tp, fp, fn, tn = (counts[key] for key in ("tp", "fp", "fn", "tn"))
    scored = tp + fp + fn + tn
    af_windows = tp + fn + counts["af_abstained"]
    non_af_windows = fp + tn + counts["non_af_abstained"]
    return counts | {
        "input_window_count": sum(counts.values()), "scored_window_count": scored,
        "independently_labeled_af_windows": af_windows, "independently_labeled_non_af_windows": non_af_windows,
        "coverage": ratio(scored, af_windows + non_af_windows),
        "sensitivity_on_scored_windows": ratio(tp, tp + fn),
        "sensitivity_including_af_abstention": ratio(tp, af_windows),
        "ppv_on_scored_windows": ratio(tp, tp + fp),
        "f1_on_scored_windows": ratio(2 * tp, 2 * tp + fp + fn),
    }
