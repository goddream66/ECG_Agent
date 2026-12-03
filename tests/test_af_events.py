import json
from dataclasses import replace

import numpy as np
import pytest

from agent.af_detection import AFProfile, RhythmObservation
from agent.af_store import latest_episodes, replay_af
from agent.core import Task, run_task
from agent.patient_state import project_pending
from agent.proactive import ProactiveEngine
from agent.schema import MonitoringProfile, SignalWindow, now, shift
from agent.state import StateStore


START = "2026-01-01T00:00:00+00:00"
SCOPE = ("patient", "test")
PROFILE = AFProfile("synthetic", "1", 2, 15, 2, 15, 0)


def load(store, count):
    engine = ProactiveEngine(store, MonitoringProfile(stride_seconds=5))
    cycle = np.arange(125) / 125
    pulse = np.tile(np.exp(-0.5 * (((cycle + 0.5) % 1 - 0.5) / 0.025) ** 2), 10)
    windows = []
    for i in range(count):
        window = SignalWindow(*SCOPE, "test", START, "replay", i * 625, 125, "I", "mV", "test", pulse)
        engine.ingest(window, source="test", cursor=i * 625 + 625)
        windows.append(window)
    return windows


def observation(window, label, *, revision="1", supersedes=None):
    return RhythmObservation(f"{window.window_id}-{revision}", window.window_id, "fixture", "1",
                             "usable", label=label, supersedes=supersedes)


def events(store, available_by=None):
    return latest_episodes(store, SCOPE, shift(START, 100), available_by or now(), include_inactive=True)


def test_af_lifecycle_requires_full_negative_support_and_persists_versions(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        windows = load(store, 6)
        items = [observation(window, "AF_suspected" if i < 2 else "non_AF_or_other")
                 for i, window in enumerate(windows)]
        replay_af(store, SCOPE, PROFILE, until=shift(START, 20), observations=items)
        first, = events(store)
        assert first["status"] == "active" and first["supported_duration_seconds"] == 15
        assert first["termination_intervals"] == []
        replay_af(store, SCOPE, PROFILE, until=shift(START, 25))
        assert events(store)[0]["pending_end"]
        result = replay_af(store, SCOPE, PROFILE, complete=True)
        assert result["episode_versions_written"] == 1
        closed, = events(store)
        assert closed["event_id"] == first["event_id"] and closed["status"] == "closed"
        assert closed["first_detection_available_at"] == first["first_detection_available_at"]
        assert closed["closed_available_at"] >= first["activated_available_at"]
        assert store.db.execute("SELECT count(*) FROM af_lifecycle_transitions").fetchone()[0] == 2
        assert closed["termination_boundary"] == [shift(START, 15), shift(START, 15)]
        assert events(store, first["available_at"]) == [first]
        assert replay_af(store, SCOPE, PROFILE, observations=items)["episode_versions_written"] == 0
        assert store.db.execute("SELECT count(*) FROM af_candidates").fetchone()[0] == 2
        state = project_pending(store, SCOPE)
        assert state["event_summary"]["af_episode_refs"][0]["event_version"] == closed["event_version"]
        with store.transaction(write=True):
            report = run_task(store, Task(*SCOPE, "af-events", shift(START, 40)))
        assert report["result"] == [closed]


def test_missing_assessment_splits_and_late_positive_merges(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        windows = load(store, 3)
        left, right = [observation(windows[i], "AF_suspected") for i in (0, 2)]
        replay_af(store, SCOPE, PROFILE, observations=[left, right])
        split = events(store)
        assert [event["status"] for event in split] == ["interrupted", "candidate"]
        middle = observation(windows[1], "AF_suspected")
        replay_af(store, SCOPE, PROFILE, observations=[middle])
        merged = events(store)
        active, = [item for item in merged if item["status"] == "active"]
        assert active["supported_duration_seconds"] == 20
        assert active["event_id"] == min(event["event_id"] for event in split)
        assert len(active["merged_from_event_ids"]) == 1
        revised = observation(windows[1], "indeterminate", revision="2", supersedes=middle.observation_id)
        replay_af(store, SCOPE, PROFILE, observations=[revised])
        fragments = events(store)
        assert len(fragments) == 2 and all(item["status"] in ("candidate", "interrupted") for item in fragments)
        assert all(item["supported_duration_seconds"] == 10 for item in fragments)


def test_unavailable_and_conflicting_rhythm_do_not_create_candidates(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        window, second = load(store, 2)
        left = observation(window, "AF_suspected")
        other = RhythmObservation("opposite", window.window_id, "other-model", "1", "usable",
                                  label="non_AF_or_other")
        replay_af(store, SCOPE, PROFILE, complete=True, observations=[left, other])
        statuses = [json.loads(row["body"])["status"] for row in store.db.execute("SELECT body FROM af_assessments")]
        assert statuses == ["indeterminate", "not_evaluable"]
        assert not events(store)
        with pytest.raises(ValueError, match="outside"):
            replay_af(store, SCOPE, PROFILE, observations=[
                observation(second, "AF_suspected"),
                RhythmObservation("bad", "bad-window", "fixture", "1", "usable", label="AF_suspected"),
            ])
        assert store.db.execute("SELECT count(*) FROM rhythm_observations").fetchone()[0] == 2
        replay_af(store, SCOPE, PROFILE, observations=[observation(second, "AF_suspected")])
        censored, = events(store)
        assert censored["status"] == "censored" and censored["right_censored"]


def test_stability_watermark_does_not_move_with_additional_negatives(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        windows = load(store, 8)
        profile = replace(PROFILE, stability_seconds=4, allowed_lateness_seconds=1)
        items = [observation(window, "AF_suspected" if i < 2 else "non_AF_or_other")
                 for i, window in enumerate(windows)]
        replay_af(store, SCOPE, profile, until=shift(START, 30), observations=items)
        pending, = events(store)
        assert pending["pending_end"]
        assert pending["termination_assessment"]["ready_at_event_time"] == shift(START, 35)
        replay_af(store, SCOPE, profile, until=shift(START, 35))
        closed, = events(store)
        assert closed["status"] == "closed"
        assert closed["termination_intervals"] == [[shift(START, 15), shift(START, 30)]]
        assert replay_af(store, SCOPE, profile)["episode_versions_written"] == 0


def test_explicit_completion_preserves_reason_for_quality_interruption(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        first, second, _ = load(store, 3)
        replay_af(store, SCOPE, PROFILE, observations=[observation(w, "AF_suspected") for w in (first, second)])
        stopped, = events(store)
        assert stopped["status"] == "interrupted"
        assert stopped["left_censored"]
        replay_af(store, SCOPE, PROFILE, complete=True)
        censored, = events(store)
        assert censored["status"] == "censored" and censored["right_censored"]
        assert censored["interruption"] == stopped["interruption"]
        assert censored["monitoring_end"] == shift(START, 20)
