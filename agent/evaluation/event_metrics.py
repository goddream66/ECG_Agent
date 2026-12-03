"""Offline, one-to-one AF episode comparison on an independent benchmark mask."""

import argparse
import json
from math import isfinite
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment


UNMATCHED_PREDICTION_REASONS = (
    "competing_eligible_match", "overlap_below_match_iou", "only_censored_reference_overlap", "no_reference_overlap",
)


def normalize(intervals):
    result = []
    for start, end in sorted(intervals):
        if not all(type(value) in (int, float) and isfinite(value) for value in (start, end)) or end <= start:
            raise ValueError("evaluation intervals must be finite, nonempty and in seconds")
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return result


def intersection(left, right):
    i, j = 0, 0
    while i < len(left) and j < len(right):
        start, end = max(left[i][0], right[j][0]), min(left[i][1], right[j][1])
        if start < end:
            yield [start, end]
        if left[i][1] <= right[j][1]:
            i += 1
        else:
            j += 1


def duration(intervals):
    return sum(end - start for start, end in intervals)


def scoped_episodes(episodes, mask):
    groups = {}
    excluded = []
    for episode in episodes:
        identity = episode["id"]
        if not isinstance(identity, str) or not identity or identity in groups or identity in excluded:
            raise ValueError("require a unique episode ID in each group")
        if episode.get("censored", False):
            excluded.append(identity)
            continue
        support = list(intersection(normalize(episode["intervals"]), mask))
        if support:
            groups[identity] = support
        else:
            excluded.append(identity)
    return groups, excluded


def score_episodes(predictions, references, benchmark_mask, iou_threshold, *, system_eligible=None):
    """Score one patient/monitoring context, maximizing match count before IoU."""
    if type(iou_threshold) not in (int, float) or not 0 < iou_threshold <= 1:
        raise ValueError("IoU threshold must be in (0, 1]")
    mask = normalize(benchmark_mask)
    scored_seconds = duration(mask)
    if not scored_seconds:
        raise ValueError("benchmark mask must contain an independently defined observable interval")
    pred, excluded_pred = scoped_episodes(predictions, mask)
    ref, excluded_ref = scoped_episodes(references, mask)
    pids, rids = sorted(pred), sorted(ref)
    n, m = len(pids), len(rids)
    scores = np.zeros((n, m))
    cardinality_weight = min(n, m) + 1
    pred_duration = {pid: duration(support) for pid, support in pred.items()}
    ref_duration = {rid: duration(support) for rid, support in ref.items()}
    predicted_overlap = dict.fromkeys(pids, 0)
    reference_overlap = dict.fromkeys(rids, 0)
    for i, pid in enumerate(pids):
        for j, rid in enumerate(rids):
            shared = duration(intersection(pred[pid], ref[rid]))
            if shared:
                predicted_overlap[pid] += 1
                reference_overlap[rid] += 1
            iou = shared / (pred_duration[pid] + ref_duration[rid] - shared)
            if iou >= iou_threshold:
                scores[i, j] = cardinality_weight + iou
    matches = [
        {"prediction_id": pids[i], "reference_id": rids[j], "iou": float(scores[i, j] - cardinality_weight)}
        for i, j in zip(*linear_sum_assignment(scores, maximize=True)) if scores[i, j] > 0
    ] if n and m else []
    matched = len(matches)
    matched_ids = {match["prediction_id"] for match in matches}
    censored_support = normalize(part for item in references if item.get("censored") for part in item["intervals"])
    reasons = dict.fromkeys(UNMATCHED_PREDICTION_REASONS, 0)
    for index, pid in enumerate(pids):
        if pid in matched_ids:
            continue
        if scores[index].any():
            reason = "competing_eligible_match"
        elif predicted_overlap[pid]:
            reason = "overlap_below_match_iou"
        elif next(intersection(pred[pid], censored_support), None) is not None:
            reason = "only_censored_reference_overlap"
        else:
            reason = "no_reference_overlap"
        reasons[reason] += 1
    pred_objects = {item["id"]: item for item in predictions}
    ref_objects = {item["id"]: item for item in references}
    errors = {"onset": [], "termination": []}
    for match in matches:
        prediction, reference = (pred_objects[match["prediction_id"]], ref_objects[match["reference_id"]])
        for boundary in errors:
            predicted = observable_boundary(prediction, boundary, mask)
            observed = observable_boundary(reference, boundary, mask)
            if predicted is not None and observed is not None:
                error = predicted - observed
                match[f"{boundary}_support_error_seconds"] = error
                errors[boundary].append(error)
    predicted_support = normalize(part for episode in predictions for part in episode["intervals"])
    reference_support = normalize(part for episode in references for part in episode["intervals"])
    predicted_scored = list(intersection(predicted_support, mask))
    reference_scored = list(intersection(reference_support, mask))
    predicted_seconds, reference_seconds = duration(predicted_scored), duration(reference_scored)
    shared_seconds = duration(intersection(predicted_scored, reference_scored))
    eligible_seconds = duration(intersection(normalize(system_eligible), mask)) if system_eligible is not None else None
    return {
        "matches": matches, "tp": matched, "fp": n - matched, "fn": m - matched,
        "predicted_episode_count": n, "reference_episode_count": m, "matched_episode_count": matched,
        "unmatched_prediction_reasons": reasons,
        "duplicate_event_rate": reasons["competing_eligible_match"] / n if n else None,
        "reference_events_with_multiple_prediction_overlaps": sum(count > 1 for count in reference_overlap.values()),
        "prediction_events_with_multiple_reference_overlaps": sum(count > 1 for count in predicted_overlap.values()),
        "boundary_support_errors": {boundary: summarize_boundaries(values) for boundary, values in errors.items()},
        "event_f1": 2 * matched / (n + m) if n + m else None,
        "event_sensitivity": matched / m if m else None, "event_ppv": matched / n if n else None,
        "false_events_per_hour": (n - matched) * 3600 / scored_seconds,
        "benchmark_scored_seconds": scored_seconds,
        "predicted_supported_seconds": predicted_seconds,
        "reference_af_seconds": reference_seconds,
        "matched_duration_seconds": shared_seconds,
        "duration_sensitivity": shared_seconds / reference_seconds if reference_seconds else None,
        "duration_ppv": shared_seconds / predicted_seconds if predicted_seconds else None,
        "predicted_benchmark_af_burden": predicted_seconds / scored_seconds,
        "reference_benchmark_af_burden": reference_seconds / scored_seconds,
        "benchmark_af_burden_signed_error": (predicted_seconds - reference_seconds) / scored_seconds,
        "system_analysis_eligible_seconds": eligible_seconds,
        "system_coverage": eligible_seconds / scored_seconds if eligible_seconds is not None else None,
        "censored_prediction_ids": sorted(item["id"] for item in predictions if item.get("censored")),
        "censored_reference_ids": sorted(item["id"] for item in references if item.get("censored")),
        "excluded_prediction_ids": excluded_pred, "excluded_reference_ids": excluded_ref,
        "iou_threshold": iou_threshold,
    }


def observable_boundary(episode, boundary, mask):
    value = episode.get("boundary_points_seconds", {}).get(boundary)
    if value is None:
        return None
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("boundary points must be finite seconds")
    intervals = intersection(normalize(episode["intervals"]), mask)
    if boundary == "onset":
        return value if any(start <= value < end for start, end in intervals) else None
    return value if any(start < value <= end for start, end in intervals) else None


def summarize_boundaries(values):
    if not values:
        return {"count": 0, "mae": None, "median_absolute_error": None, "signed_bias": None,
                "absolute_error_p90": None, "absolute_error_p95": None}
    errors = np.abs(values)
    return {"count": len(values), "mae": float(np.mean(errors)), "median_absolute_error": float(np.median(errors)),
            "signed_bias": float(np.mean(values)), "absolute_error_p90": float(np.percentile(errors, 90)),
            "absolute_error_p95": float(np.percentile(errors, 95))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="one context with predictions, references and benchmark_mask")
    parser.add_argument("--iou-threshold", required=True, type=float, help="frozen validation-selected threshold")
    args = parser.parse_args(argv)
    data = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    result = score_episodes(data["predictions"], data["references"], data["benchmark_mask"], args.iou_threshold,
                            system_eligible=data.get("system_analysis_eligible"))
    print(json.dumps(result, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
