"""Shared temporal aggregation for event-time query intervals."""

from datetime import datetime
import json
from math import sqrt
from statistics import median, stdev

from agent.repositories.tool_access import check_tool_deadline
from agent.schema import shift
from .schema import MeasurementSummary, RRSummary, TemporalSummary


def seconds(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def interval_duration(intervals):
    end = None
    duration = 0.0
    for start, stop in intervals:
        left = max(start, end) if end is not None else start
        if left < stop:
            duration += seconds(left, stop)
            end = stop
    return round(duration, 6)


def measurement_summary(rows, start, end) -> MeasurementSummary:
    # Windows are committed in grid order. The earliest eligible window wins shared time.
    covered_until = start
    weighted = []
    for index, row in enumerate(rows):
        if index % 128 == 0:
            check_tool_deadline()
        if row["quality"] != "usable" or row["hr"] is None:
            continue
        left = max(start, row["start"], covered_until)
        right = min(end, row["end"])
        if left < right:
            weighted.append((row["id"], row["hr"], seconds(left, right)))
            covered_until = right
    duration = sum(weight for _, _, weight in weighted)
    values = [hr for _, hr, _ in weighted]
    return {
        "since": start, "until": end, "window_count": len(weighted),
        "contributed_seconds": round(duration, 6),
        "mean_hr_bpm": round(sum(hr * weight for _, hr, weight in weighted) / duration, 3) if duration else None,
        "min_hr_bpm": min(values, default=None), "max_hr_bpm": max(values, default=None),
        "contribution_policy": "earliest_eligible_window_per_grid_interval",
        "source_window_ids": [window_id for window_id, _, _ in weighted],
    }


def rr_summary(rows, start, end, *, include_hrv=False) -> RRSummary:
    intervals = {}
    for index, row in enumerate(rows):
        if index % 128 == 0:
            check_tool_deadline()
        if row["end"] <= start or row["quality"] != "usable":
            continue
        measurement = json.loads(row["measurement"])
        peaks = measurement.get("stream_rpeak_sample_indices", ())
        for left, right in zip(peaks, peaks[1:]):
            if right <= left:
                continue
            interval_start = shift(row["record_start"], left / row["fs"])
            interval_end = shift(row["record_start"], right / row["fs"])
            if start <= interval_start and interval_end <= end:
                key = (row["time_basis"], row["record"], row["lead"], left, right)
                intervals.setdefault(key, 1000 * (right - left) / row["fs"])
    result = {"valid_interval_count": len(intervals),
              "median_rr_ms": round(median(intervals.values()), 3) if intervals else None}
    if include_hrv:
        eligible = [(key, rr) for key, rr in sorted(intervals.items()) if 300 <= rr <= 2000]
        pairs = [(right_rr - left_rr) ** 2 for (left, left_rr), (right, right_rr) in zip(eligible, eligible[1:])
                 if left[:3] == right[:3] and left[-1] == right[-2]]
        enough = len(eligible) >= 3
        result["sdnn_ms"] = round(stdev(rr for _, rr in eligible), 2) if enough else None
        result["rmssd_ms"] = round(sqrt(sum(pairs) / len(pairs)), 2) if enough and pairs else None
    return result


def summarize_measurements(rows, start, end, *, include_hrv=False) -> TemporalSummary:
    return TemporalSummary(**measurement_summary(rows, start, end),
                           rr_summary=rr_summary(rows, start, end, include_hrv=include_hrv))
