import pytest

from agent.proactive.event_detector import AFProfile, RhythmObservation, assess
from agent.proactive.rules.conditions import evaluate, validate


def test_typed_conditions_keep_unknown_distinct():
    missing = {"field": "state.valid_coverage_ratio", "operator": "gte", "value": 0.8}
    false = {"field": "event.status", "operator": "eq", "value": "active"}
    tree = {"any": [false, {"not": missing}]}
    validate(tree)
    assert evaluate(tree, {"event.status": "closed"}) == (None, ["state.valid_coverage_ratio"])
    assert evaluate({"all": [false, missing]}, {"event.status": "closed"}) == (False, [])
    with pytest.raises(ValueError):
        validate({**missing, "value": "0.8"})
    with pytest.raises(ValueError):
        validate({**missing, "operator": "eval"})


def test_native_measurement_failure_does_not_discard_eligible_rhythm():
    window = {
        "window_id": "w", "record_id": "r", "lead": "I", "time_basis": "replay", "sample_start": 0,
        "gap_since": None, "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:00:10Z",
        "measurement": {"quality": "unusable", "raw_quality_status": "usable"},
    }
    profile = AFProfile("test", "1", 1, 0, 1, 0, 0)
    rhythm = RhythmObservation("obs", "w", "model", "1", "usable", label="AF_suspected")
    assert assess(window, [rhythm], profile)["status"] == "candidate"
    window["measurement"]["raw_quality_status"] = "unusable"
    assert assess(window, [rhythm], profile)["status"] == "not_evaluable"
