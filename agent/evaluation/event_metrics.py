"""Offline, one-to-one AF episode comparison on an independent benchmark mask."""

import argparse
import json
from math import isfinite
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment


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


def score_episodes(predictions, references, benchmark_mask, iou_threshold):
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
    scores = np.zeros((n + m, n + m))
    cardinality_weight = min(n, m) + 1
    for i, pid in enumerate(pids):
        for j, rid in enumerate(rids):
            shared = duration(intersection(pred[pid], ref[rid]))
            iou = shared / (duration(pred[pid]) + duration(ref[rid]) - shared)
            if iou >= iou_threshold:
                scores[i, j] = cardinality_weight + iou
    matches = [
        {"prediction_id": pids[i], "reference_id": rids[j], "iou": float(scores[i, j] - cardinality_weight)}
        for i, j in zip(*linear_sum_assignment(scores, maximize=True)) if scores[i, j] > 0
    ] if n and m else []
    matched = len(matches)
    return {
        "matches": matches, "tp": matched, "fp": n - matched, "fn": m - matched,
        "event_sensitivity": matched / m if m else None, "event_ppv": matched / n if n else None,
        "false_events_per_hour": (n - matched) * 3600 / scored_seconds,
        "benchmark_scored_seconds": scored_seconds,
        "predicted_supported_seconds": duration(normalize(part for group in pred.values() for part in group)),
        "reference_af_seconds": duration(normalize(part for group in ref.values() for part in group)),
        "excluded_prediction_ids": excluded_pred, "excluded_reference_ids": excluded_ref,
        "iou_threshold": iou_threshold,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="one context with predictions, references and benchmark_mask")
    parser.add_argument("--iou-threshold", required=True, type=float, help="frozen validation-selected threshold")
    args = parser.parse_args(argv)
    data = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    result = score_episodes(data["predictions"], data["references"], data["benchmark_mask"], args.iou_threshold)
    print(json.dumps(result, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
