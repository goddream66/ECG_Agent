"""Compute state values from already selected, scoped window evidence."""

import json

from .schema import CurrentPhysiologicalState, DataCoverageSummary
from .temporal_aggregation import interval_duration, seconds


def current_physiology(usable, end, stale_after) -> CurrentPhysiologicalState:
    if usable is None:
        return CurrentPhysiologicalState(
            heart_rate_bpm=None, median_rr_ms=None, source_window_id=None,
            source_observation_id=None, age_seconds=None, freshness="unavailable",
        )
    age = seconds(usable["end"], end)
    return CurrentPhysiologicalState(
        heart_rate_bpm=usable["hr"], median_rr_ms=json.loads(usable["measurement"])["median_rr_ms"],
        source_window_id=usable["id"], source_observation_id=usable["object_id"], age_seconds=age,
        freshness="stale" if age > stale_after else "fresh",
    )


def coverage_summary(rows, start, end) -> DataCoverageSummary:
    received = interval_duration((max(start, row["start"]), row["end"]) for row in rows)
    # Raw signal quality is independent of corrected physiological measurements.
    valid_rows = [row for row in rows if row["raw_quality"] == "usable"]
    valid = interval_duration((max(start, row["start"]), row["end"]) for row in valid_rows)
    expected = seconds(start, end)
    return DataCoverageSummary(
        period_start_time=start, period_end_time=end, expected_duration_seconds=expected,
        received_duration_seconds=received, valid_duration_seconds=valid,
        missing_duration_seconds=round(expected - received, 6), unusable_duration_seconds=round(received - valid, 6),
        coverage_ratio=received / expected, valid_coverage_ratio=valid / expected,
        total_window_count=len(rows), valid_window_count=len(valid_rows),
    )
