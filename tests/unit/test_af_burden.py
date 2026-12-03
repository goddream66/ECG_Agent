import pytest

from agent.schema import shift
from agent.state.af_burden import calculate_burden
from agent.state.schema import AFBurdenProfile


def test_burden_clips_and_unions_positive_episode_support():
    origin = "2026-01-01T00:00:00+00:00"

    def at(offset):
        return shift(origin, offset)

    cells = [{"start": at(start), "end": at(end), "state": status} for start, end, status in (
        (0, 5, "positive"), (5, 10, "positive"), (10, 15, "indeterminate"), (15, 20, "negative"),
    )]

    def episode(identity, status, left, right):
        return {"event_id": identity, "event_version": 2, "status": status,
                "activation_assessment": {"satisfied": True}, "support_intervals": [[at(left), at(right)]]}

    episodes = [episode("left", "closed", 0, 8), episode("right", "closed", 5, 13),
                episode("retracted", "retracted", 0, 15)]
    result = calculate_burden(cells, episodes, (), at(2), at(18), AFBurdenProfile(60))
    assert result["numerator_seconds"] == 8
    assert result["denominator_seconds"] == 11
    assert result["value"] == pytest.approx(8 / 11)
    assert result["included_event_ids"] == ["left", "right"]
    assert result["excluded_intervals"] == [{"start": at(10), "end": at(15), "reason": "no_determinate_af_cell"}]

    stricter = calculate_burden(cells, episodes, (), at(2), at(18), AFBurdenProfile(60, minimum_coverage_ratio=0.9))
    assert stricter["numerator_seconds"] == 8
    assert stricter["value"] is None and stricter["uncertainty"]["reason"] == "below_profile_coverage"
