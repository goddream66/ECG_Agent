import json
from dataclasses import asdict, replace

import numpy as np
import pytest

from agent.af_detection import AFProfile, RhythmObservation
from agent.af_store import latest_episodes, replay_af
from agent.alerts.lifecycle import AlertLifecycle
from agent.cli import main
from agent.core import Task, run_task
from agent.core.proposal_workflow import run_pending_proposals
from agent.patient_state import project_pending
from agent.proactive import ProactiveEngine, event_pipeline
from agent.proactive import af_worker
from agent.proactive.rule_engine import drain_rules
from agent.proactive.rules.profile import load_rule_set
from agent.repositories.af_worker_repository import AFWorkerRepository
from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.rhythm_ingress_repository import RhythmIngress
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


def test_committed_activation_proposes_review_and_retraction_cancels_it(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        windows = load(store, 2)
        first, last = [observation(window, "AF_suspected") for window in windows]
        replay_af(store, SCOPE, PROFILE, observations=[first, last])
        snapshot = project_pending(store, SCOPE)
        original, = events(store)
        counters = drain_rules(store, SCOPE)
        assert counters == {"inputs_processed": 1, "evaluations_written": 6, "proposals_created": 1}
        proposal, = [json.loads(row["body"]) for row in store.db.execute("SELECT body FROM rule_proposal_versions")]
        assert proposal["task_intent"] == "review_af_episode"
        assert proposal["evidence_refs"]["snapshot_id"] == snapshot["snapshot_id"]
        assert drain_rules(store, SCOPE)["evaluations_written"] == 0
        assert store.db.execute("SELECT count(*) FROM alerts").fetchone()[0] == 0

        revisions = [
            observation(window, "non_AF_or_other", revision="correction", supersedes=superseded.observation_id)
            for window, superseded in zip(windows, (first, last))
        ]
        replay_af(store, SCOPE, PROFILE, observations=revisions)
        project_pending(store, SCOPE)
        assert drain_rules(store, SCOPE)["proposals_created"] == 1
        revised = store.db.execute(
            "SELECT body FROM rule_proposal_versions WHERE proposal_id=? ORDER BY revision DESC LIMIT 1",
            (proposal["proposal_id"],),
        ).fetchone()
        assert json.loads(revised["body"])["status"] == "cancelled"
        assert events(store, original["available_at"]) == [original]


def test_lookahead_evidence_is_withheld_until_required_samples_arrive(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        first, second, _ = load(store, 3)
        profile = replace(PROFILE, activation_windows=1, activation_seconds=0)
        evidence = replace(observation(first, "AF_suspected"), required_input_end_sample=second.sample_end)
        replay_af(store, SCOPE, profile, until=first.end, observations=[evidence])
        assert not events(store)
        replay_af(store, SCOPE, profile, until=second.end)
        episode, = events(store)
        assert episode["candidate_ids"]
        assert episode["decision_watermark"] == second.end


def test_shared_event_contract_and_opt_in_gap_rule(tmp_path):
    with StateStore(tmp_path / "combined.sqlite3") as store:
        windows = load(store, 2)
        later = replace(windows[-1], sample_start=5000)
        ProactiveEngine(store, MonitoringProfile(stride_seconds=5)).ingest(
            later, source="test", cursor=5625,
        )
        replay_af(store, SCOPE, PROFILE, observations=[observation(window, "AF_suspected") for window in windows])
        state = project_pending(store, SCOPE)
        with store.transaction(write=True):
            report = run_task(store, Task(*SCOPE, "episodes", later.end))
            before_gap = run_task(store, Task(*SCOPE, "episodes", windows[-1].end))
        af, gap = report["result"]
        assert [row["event_type"] for row in report["result"]] == ["atrial_fibrillation", "stream_gap"]
        assert gap["event_version"] == 1 and gap["boundary_semantics"] == "stream_gap"
        assert af["payload"]["candidate_ids"] and af["evidence_refs"]
        assert af["time_domain_id"] == gap["time_domain_id"] == "replay"
        assert all(row["event_type"] != "stream_gap" for row in (before_gap["result"] or []))
        assert state["event_summary"]["episode_refs"] == [
            {key: row[key] for key in ("event_id", "event_version", "event_type", "status")} for row in (af, gap)
        ]
        profile_path = tmp_path / "gap_rule.json"
        profile_path.write_text(json.dumps({
            "rule_set_id": "operational-fixture", "version": "1", "rules": [{
                "rule_id": "gap-review", "version": "1", "enabled": True, "source_type": "operational_event",
                "condition": {"field": "event.event_type", "operator": "eq", "value": "stream_gap"},
                "action": "request_data_quality_review", "task_intent": "review-gap",
            }],
        }), encoding="utf-8")
        rules = load_rule_set(profile_path)
        assert drain_rules(store, SCOPE, rules) == {
            "inputs_processed": 1, "evaluations_written": 1, "proposals_created": 1,
        }
        assert drain_rules(store, SCOPE, rules)["inputs_processed"] == 0
        entry = json.loads(store.db.execute("SELECT body FROM rule_evaluations").fetchone()[0])
        assert entry["evidence_refs"]["episode"] == {"id": gap["event_id"], "version": 1}


def test_label_profile_pins_producer_versions(tmp_path):
    with StateStore(tmp_path / "af.sqlite3") as store:
        windows = load(store, 2)
        rejected = replace(observation(windows[0], "AF_suspected"), producer_version="unapproved")
        accepted = observation(windows[1], "AF_suspected")
        strict = replace(PROFILE, allowed_producers=[["fixture", "1"]])
        replay_af(store, SCOPE, strict, observations=[rejected, accepted])
        episode, = events(store)
        assert episode["status"] == "candidate"
        assert episode["member_windows"] == [windows[1].window_id]
        assert store.db.execute("SELECT count(*) FROM af_candidates").fetchone()[0] == 1
        with pytest.raises(ValueError, match="declared together"):
            replace(PROFILE, producer="fixture")


def test_snapshot_evidence_honors_episode_decision_watermark(tmp_path):
    with StateStore(tmp_path / "watermark.sqlite3") as store:
        windows = load(store, 3)
        replay_af(store, SCOPE, PROFILE, until=shift(START, 17), observations=[
            observation(window, "AF_suspected") for window in windows[:2]
        ])
        episode, = events(store)
        snapshot = project_pending(store, SCOPE)
        assert snapshot["event_summary"]["episode_refs"][0]["event_version"] == episode["event_version"]
        repo = ProjectionRepository(store)
        assert repo.evidence_watermark(SCOPE, windows[1].end, now()) < episode["available_at"]
        assert repo.evidence_watermark(SCOPE, windows[2].end, now()) >= episode["available_at"]


def test_af_assessment_checkpoint_replays_new_and_revised_windows_only(tmp_path, monkeypatch):
    path = tmp_path / "incremental.sqlite3"
    with StateStore(path) as store:
        windows = load(store, 4)
        replay_af(store, SCOPE, PROFILE, until=windows[1].end, observations=[
            observation(window, "AF_suspected") for window in windows[:2]
        ])
    assessed = []
    assess = event_pipeline.assess

    def record(window, observations, profile):
        assessed.append(window["window_id"])
        return assess(window, observations, profile)

    monkeypatch.setattr(event_pipeline, "assess", record)
    with StateStore(path) as store:
        report = replay_af(store, SCOPE, PROFILE, until=windows[2].end)
        assert report["updated_assessments"] == 1
        assert assessed == [windows[2].window_id]
        assessed.clear()
        late = observation(windows[0], "non_AF_or_other", revision="2", supersedes=observation(
            windows[0], "AF_suspected",
        ).observation_id)
        replay_af(store, SCOPE, PROFILE, until=windows[2].end, observations=[late])
        assert assessed == [windows[0].window_id]
        assessed.clear()
        identical = replay_af(store, SCOPE, PROFILE, until=windows[2].end, observations=[late])
        assert identical["episode_versions_written"] == 0 and assessed == []


def test_rule_alert_request_is_applied_once_by_lifecycle(tmp_path):
    path = tmp_path / "rule-alert.sqlite3"
    profile_path = tmp_path / "rule.json"
    profile_path.write_text(json.dumps({
        "rule_set_id": "alert-fixture", "version": "1", "rules": [{
            "rule_id": "af-alert", "version": "1", "enabled": True,
            "condition": {"field": "event.status", "operator": "eq", "value": "active"},
            "action": "raise_internal_alert", "task_intent": "review",
        }],
    }), encoding="utf-8")
    with StateStore(path) as store:
        windows = load(store, 2)
        replay_af(store, SCOPE, PROFILE, observations=[observation(window, "AF_suspected") for window in windows])
        episode, = events(store)
        drain_rules(store, SCOPE, load_rule_set(profile_path))
        assert store.db.execute("SELECT status FROM alert_requests").fetchone()[0] == "pending"
        assert store.db.execute("SELECT count(*) FROM alert_versions").fetchone()[0] == 0
    with StateStore(path) as store:
        assert AlertLifecycle(store).drain_requests(SCOPE) == 1
        assert AlertLifecycle(store).drain_requests(SCOPE) == 0
        assert store.db.execute("SELECT status FROM alert_requests").fetchone()[0] == "applied"
        snapshot = project_pending(store, SCOPE)
        with store.transaction(write=True):
            report = run_task(store, Task(*SCOPE, "alerts", windows[-1].end))
        alert, = report["result"]
        assert alert["delivery_mode"] == "internal_only"
        assert alert["evidence_refs"] == [{
            "event_id": episode["event_id"], "event_version": episode["event_version"],
        }]
        assert alert["trigger_refs"]
        assert snapshot["alert_summary"]["alert_refs"][0]["alert_id"] == alert["alert_id"]


def test_proposal_workflow_pins_evidence_and_records_one_run(tmp_path):
    path = tmp_path / "proposal.sqlite3"
    with StateStore(path) as store:
        windows = load(store, 2)
        replay_af(store, SCOPE, PROFILE, observations=[observation(window, "AF_suspected") for window in windows])
        episode, = events(store)
        snapshot = project_pending(store, SCOPE)
        assert drain_rules(store, SCOPE)["proposals_created"] == 1
        replay_af(store, SCOPE, PROFILE, complete=True)
        assert events(store)[0]["event_version"] > episode["event_version"]
    with StateStore(path) as store:
        assert run_pending_proposals(store, ("another", SCOPE[1]))["processed"] == 0
        result = run_pending_proposals(store, SCOPE)
        item, = result["tasks"]
        assert item["status"] == "evidence_available"
        run = json.loads(store.db.execute("SELECT body FROM runs WHERE id=?", (item["run_id"],)).fetchone()[0])
        assert run["result"]["event_version"] == episode["event_version"]
        assert run["trace"][1]["data"]["snapshot_id"] == snapshot["snapshot_id"]
        assert [step["tool_name"] for step in run["plan"]["steps"]] == [
            "get_pinned_episode", "get_pinned_state", "get_latest_window",
        ]
        statuses = [row[0] for row in store.db.execute(
            "SELECT status FROM agent_task_transitions WHERE task_id=? ORDER BY sequence", (item["task_id"],),
        )]
        assert statuses == ["created", "planned", "running", "evidence_available"]
    with StateStore(path) as store:
        assert run_pending_proposals(store, SCOPE)["processed"] == 0
        assert store.db.execute("SELECT count(*) FROM agent_tasks").fetchone()[0] == 1


def test_af_local_ranges_match_full_replay_across_append_and_late_edits(tmp_path, monkeypatch):
    incremental = tmp_path / "ranges.sqlite3"
    full = tmp_path / "full.sqlite3"
    aggregate = event_pipeline.aggregate_ranges

    def force_full(repository, scope, key, watermark, complete, dirty, stride, indexed):
        return aggregate(repository, scope, key, watermark, complete, dirty, stride, indexed=False)

    def timeline(store):
        rows = store.db.execute("SELECT body FROM af_episode_versions ORDER BY event_id,version")
        fields = {"available_at", "first_detection_available_at", "activated_available_at", "closed_available_at"}
        return [{key: value for key, value in json.loads(row["body"]).items() if key not in fields} for row in rows]

    with StateStore(incremental) as local, StateStore(full) as reference:
        windows = load(local, 80)
        load(reference, 80)
        positives = {2, 3, 5, 6, 7, 26, 27, 54, 55, 72, 73}
        negatives = {8, 9, 10, 11, 12, 28, 29, 30, 31, 32, 56, 57, 58, 59, 60}
        initial = [observation(window, "AF_suspected" if i in positives else "non_AF_or_other")
                   for i, window in enumerate(windows) if i in positives or i in negatives]
        changes = [
            (63, initial, False),
            (74, [], False),
            (79, [observation(windows[4], "AF_suspected"), observation(windows[53], "AF_suspected")], False),
            (79, [observation(windows[4], "non_AF_or_other", revision="2",
                              supersedes=observation(windows[4], "AF_suspected").observation_id)], False),
            (79, [], True),
        ]
        sizes = []
        for end, observations, complete in changes:
            args = dict(until=windows[end].end, observations=observations, complete=complete)
            report = replay_af(local, SCOPE, PROFILE, **args)
            sizes.append(report["aggregated_windows"])
            with monkeypatch.context() as patch:
                patch.setattr(event_pipeline, "aggregate_ranges", force_full)
                comparison = replay_af(reference, SCOPE, PROFILE, **args)
            assert timeline(local) == timeline(reference)
            assert report["episode_count"] == comparison["episode_count"]
        assert sizes[0] == 64
        assert sizes[1] < 20
        assert sizes[2] < 40
        assert sizes[3] < 20


def test_aggregation_migration_preserves_legacy_episode_heads(tmp_path):
    path = tmp_path / "previous.sqlite3"
    with StateStore(path) as store:
        windows = load(store, 4)
        replay_af(store, SCOPE, PROFILE, observations=[observation(window, "AF_suspected") for window in windows[:2]])
        original = events(store)
        with store.transaction(write=True):
            store.db.execute("DROP TABLE af_aggregation_boundaries")
            store.db.execute("DROP TABLE af_episode_heads")
            store.db.execute("DROP TABLE replay_source_releases")
            store.db.execute("DROP TABLE af_temporal_cell_heads")
            store.db.execute("DROP TABLE af_temporal_cell_versions")
            store.db.execute("DROP INDEX af_coverage_evidence_asof")
            store.db.execute("DROP INDEX af_episode_evidence_identity")
            for trigger in ("af_runtime_queue_input", "af_runtime_window", "af_runtime_rhythm", "af_runtime_release"):
                store.db.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            for table in ("af_worker_jobs", "af_runtime_inputs", "af_worker_subscriptions", "rhythm_ingress"):
                store.db.execute(f"DROP TABLE {table}")
            for table in ("waveform_conflicts", "waveform_segments", "waveform_chunks", "waveform_journals"):
                store.db.execute(f"DROP TABLE {table}")
            store.db.execute("DROP TABLE replay_source_assets")
            store.db.execute("DROP TABLE source_assets")
            store.db.execute("DELETE FROM schema_migrations WHERE version>=6")
            store.db.execute("UPDATE state_repository_schema SET version=5")
            store.db.execute("PRAGMA user_version=5")
    with StateStore(path) as store:
        assert store.db.execute("SELECT version FROM af_episode_heads").fetchone()[0] == original[0]["event_version"]
        first = replay_af(store, SCOPE, PROFILE)
        assert first["episode_versions_written"] == 0 and first["aggregated_windows"] == 4
        assert replay_af(store, SCOPE, PROFILE)["aggregated_windows"] == 0
        assert events(store) == original


def temporal_heads(store):
    return [
        json.loads(row["body"]) for row in store.db.execute(
            """SELECT v.body FROM af_temporal_cell_heads h JOIN af_temporal_cell_versions v
               ON h.cell_id=v.cell_id AND h.version=v.version ORDER BY h.cell_end""",
        )
    ]


def test_cell_vote_support_excludes_ties_and_replays_late_revision(tmp_path, capsys):
    with StateStore(tmp_path / "cells.sqlite3") as store:
        windows = load(store, 3)
        profile = replace(PROFILE, activation_windows=1, activation_seconds=5, temporal_cells={})
        initial = [observation(windows[0], "AF_suspected"), observation(windows[1], "non_AF_or_other")]
        replay_af(store, SCOPE, profile, until=windows[1].end, observations=initial)
        original, = events(store)
        assert original["supported_duration_seconds"] == 5
        assert original["boundary_semantics"] == "temporal_cell_support"
        assert [cell["state"] for cell in temporal_heads(store)] == ["positive", "indeterminate", "negative"]

        late = observation(windows[1], "AF_suspected", revision="2", supersedes=initial[1].observation_id)
        replay_af(store, SCOPE, profile, until=windows[1].end, observations=[late])
        revised, = events(store)
        assert revised["event_id"] == original["event_id"] and revised["event_version"] > original["event_version"]
        assert revised["supported_duration_seconds"] == 15
        assert revised["member_windows"] == [window.window_id for window in windows[:2]]
        assert [cell["cell_version"] for cell in temporal_heads(store)] == [1, 2, 2]
        assert events(store, original["available_at"]) == [original]
        assert replay_af(store, SCOPE, profile, until=windows[1].end)["aggregated_cells"] == 0
    args = ["--db", str(tmp_path / "cells.sqlite3"), "af-cells", "--patient", SCOPE[0], "--stream", SCOPE[1],
            "--profile-id", profile.profile_id, "--profile-version", profile.version, "--until", windows[1].end]
    assert main([*args, "--available-by", original["available_at"]]) == 0
    historical = json.loads(capsys.readouterr().out)
    assert [cell["state"] for cell in historical] == ["positive", "indeterminate", "negative"]
    assert main([*args, "--since", shift(START, 5)]) == 0
    latest = json.loads(capsys.readouterr().out)
    assert len(latest) == 2 and all(cell["state"] == "positive" and cell["cell_version"] == 2 for cell in latest)


def test_calibrated_cell_fusion_respects_right_guard_and_window_quality(tmp_path):
    with StateStore(tmp_path / "cell-guard.sqlite3") as store:
        windows = load(store, 4)
        profile = replace(
            PROFILE, activation_windows=1, activation_seconds=5,
            mode="score", score_threshold=0.95, score_semantics="af_probability",
            producer="fixture", producer_version="1", temporal_cells={
                "fusion": "calibrated_probability", "calibration_id": "validation-locked",
                "probability_threshold": 0.5,
            },
        )
        items = [
            replace(observation(windows[0], None), score=0.7, score_semantics="af_probability"),
            replace(observation(windows[1], None), score=0.1, score_semantics="af_probability",
                    required_input_end_sample=windows[2].sample_end),
            replace(observation(windows[2], None), score=1.0, score_semantics="af_probability", quality="unusable"),
        ]
        replay_af(store, SCOPE, profile, until=windows[1].end, observations=items)
        previous, = events(store)
        assert previous["candidate_ids"] == [] and previous["supported_duration_seconds"] == 10
        assert temporal_heads(store)[1]["probability"] == pytest.approx(0.7)
        replay_af(store, SCOPE, profile, until=windows[2].end)
        updated, = events(store)
        assert updated["event_id"] == previous["event_id"]
        assert updated["supported_duration_seconds"] == 5
        cells = temporal_heads(store)
        assert [cell["state"] for cell in cells] == ["positive", "negative", "negative", "unobservable"]
        assert cells[1]["probability"] == pytest.approx(0.4)
        from agent.repositories.rule_repository import RuleRepository
        assert RuleRepository(store).support_is_traceable(SCOPE, updated)


def test_unobservable_fragment_links_survive_incremental_replay_and_clear_after_late_negative(tmp_path):
    with StateStore(tmp_path / "gap-links.sqlite3") as store:
        windows = load(store, 5)
        profile = replace(PROFILE, activation_windows=1, activation_seconds=5, temporal_cells={})
        left = observation(windows[0], "AF_suspected")
        right = observation(windows[4], "AF_suspected")
        replay_af(store, SCOPE, profile, until=windows[2].end, observations=[left])
        first, = events(store)
        assert first["status"] == "interrupted"
        assert first["continuity_status"] == "interrupted_by_unobservable_gap"
        assert first["unobservable_intervals"] == [[shift(START, 10), shift(START, 15)]]
        assert first["termination_boundary"] is None

        replay_af(store, SCOPE, profile, observations=[right])
        earlier, later = events(store)
        assert earlier["event_id"] == first["event_id"]
        assert later["possible_continuation_of"] == [earlier["event_id"]]
        assert later["status"] == "active" and later["previous_status"] is None
        assert store.db.execute("SELECT count(*) FROM af_lifecycle_transitions WHERE event_id=?",
                                (later["event_id"],)).fetchone()[0] == 1
        project_pending(store, SCOPE)
        drain_rules(store, SCOPE)
        activations = store.db.execute(
            """SELECT count(*) FROM rule_trigger_versions
               WHERE subject_id=? AND json_extract(body,'$.rule_id')='RE_EVT_001'""",
            (later["event_id"],),
        ).fetchone()[0]
        assert activations == 1
        assert later["preceding_unobservable_interval"] == [shift(START, 10), shift(START, 20)]
        assert sum(item["supported_duration_seconds"] for item in (earlier, later)) == 20
        assert replay_af(store, SCOPE, profile)["episode_versions_written"] == 0

        replay_af(store, SCOPE, profile, observations=[observation(windows[2], "non_AF_or_other")])
        corrected_earlier, corrected_later = events(store)
        assert corrected_later["event_id"] == later["event_id"]
        assert "possible_continuation_of" not in corrected_later
        assert corrected_later["event_version"] > later["event_version"]
        assert corrected_earlier["supported_duration_seconds"] == corrected_later["supported_duration_seconds"] == 10
        assert events(store, later["available_at"])[1] == later
        assert replay_af(store, SCOPE, profile)["episode_versions_written"] == 0


def test_physical_gap_with_no_cells_preserves_separate_af_fragments(tmp_path):
    with StateStore(tmp_path / "physical-gap.sqlite3") as store:
        first, second = load(store, 2)
        profile = replace(PROFILE, activation_windows=1, activation_seconds=5, temporal_cells={"max_bridge_indeterminate_seconds": 20})
        engine = ProactiveEngine(store, MonitoringProfile(stride_seconds=5))
        after = replace(second, sample_start=25 * 125)
        engine.ingest(after, source="test", cursor=after.sample_start + 625)
        replay_af(store, SCOPE, profile,
                  observations=[observation(window, "AF_suspected") for window in (first, second, after)])
        left, right = events(store)
        assert left["supported_duration_seconds"] == 15
        assert right["supported_duration_seconds"] == 10
        assert left["unobservable_intervals"] == [[shift(START, 15), shift(START, 25)]]
        assert right["preceding_unobservable_interval"] == [shift(START, 15), shift(START, 25)]
        assert right["possible_continuation_of"] == [left["event_id"]]


def test_legacy_temporal_profiles_rebuild_gap_evidence_through_worker(tmp_path):
    path = tmp_path / "legacy-continuation.sqlite3"
    profile = replace(PROFILE, activation_windows=1, activation_seconds=5, temporal_cells={})
    with StateStore(path) as store:
        windows = load(store, 6)
        af_worker.subscribe_af(store, SCOPE, profile, load_rule_set(None))
        items = [observation(windows[i], "AF_suspected") for i in (0, 4)]
        replay_af(store, SCOPE, profile, observations=items)
        af_worker.drain_af_work(store, SCOPE)
        left, right = events(store)
        assert right["possible_continuation_of"] == [left["event_id"]]
        with store.transaction(write=True):
            store.db.execute(
                """UPDATE af_episode_versions
                   SET body=json_remove(body,'$.continuity_status','$.interruption.kind','$.interruption.interval',
                        '$.unobservable_intervals','$.possible_continuation_of','$.preceding_unobservable_interval')"""
            )
            for table in ("waveform_conflicts", "waveform_segments", "waveform_chunks", "waveform_journals"):
                store.db.execute(f"DROP TABLE {table}")
            store.db.execute("DROP TABLE replay_source_assets")
            store.db.execute("DROP TABLE source_assets")
            store.db.execute("DELETE FROM schema_migrations WHERE version>=12")
            store.db.execute("UPDATE state_repository_schema SET version=11")
            store.db.execute("PRAGMA user_version=11")

    with StateStore(path) as store:
        assert "possible_continuation_of" not in events(store)[1]
        result = af_worker.drain_af_work(store, SCOPE)
        assert not result["work_pending"]
        left_after, right_after = events(store)
        assert right_after["possible_continuation_of"] == [left_after["event_id"]]
        assert right_after["event_id"] == right["event_id"]
        assert right_after["event_version"] > right["event_version"]
        assert af_worker.drain_af_work(store, SCOPE)["episode_versions_written"] == 0


def test_indeterminate_bridge_preserves_support_and_refreshes_after_late_abstention(tmp_path):
    with StateStore(tmp_path / "uncertain-bridge.sqlite3") as store:
        windows = load(store, 9)
        profile = replace(PROFILE, activation_windows=1, activation_seconds=5, activation_coverage=0.5,
                          minimum_episode_duration_seconds=10,
                          temporal_cells={"max_bridge_indeterminate_seconds": 10})
        positive = {2, 3, 5, 6}
        items = [
            observation(window, "AF_suspected" if i in positive else "non_AF_or_other")
            for i, window in enumerate(windows)
        ]
        replay_af(store, SCOPE, profile, observations=items[:5], until=windows[4].end)
        early, = events(store)
        assert early["supported_duration_seconds"] == 5
        assert not early["activation_assessment"]["satisfied"]
        assert early["termination_boundary"] is None
        replay_af(store, SCOPE, profile, observations=items[5:])
        merged, = events(store)
        assert merged["event_id"] == early["event_id"]
        assert merged["continuity_status"] == "uncertain_gap"
        assert merged["bridged_indeterminate_intervals"] == [[shift(START, 20), shift(START, 30)]]
        assert len(merged["bridged_indeterminate_cell_revision_ids"]) == 2
        assert merged["supported_duration_seconds"] == 10 and merged["activation_assessment"]["satisfied"]
        assert merged["support_intervals"] == [
            [shift(START, 15), shift(START, 20)], [shift(START, 30), shift(START, 35)],
        ]
        assert not merged["termination_boundary"]
        assert replay_af(store, SCOPE, profile)["episode_versions_written"] == 0

        abstentions = [
            observation(windows[i], "analysis_unavailable", revision="2", supersedes=items[i].observation_id)
            for i in (3, 4)
        ]
        replay_af(store, SCOPE, profile, observations=abstentions)
        left, right = events(store)
        assert "bridged_indeterminate_intervals" not in left and "bridged_indeterminate_intervals" not in right
        assert left["end"] < right["start"]
        assert events(store, merged["available_at"]) == [merged]

def test_known_negative_bridge_counts_only_positive_cells(tmp_path):
    with StateStore(tmp_path / "cell-bridge.sqlite3") as store:
        windows = load(store, 5)
        profile = replace(PROFILE, activation_windows=2, activation_seconds=10, temporal_cells={
            "max_bridge_known_negative_seconds": 5,
        })
        # Missing neighboring evidence contributes no vote. An eligible negative
        # window controls the middle cells, as opposed to an unknown gap.
        labels = ("AF_suspected", "analysis_unavailable", "non_AF_or_other", "AF_suspected", "AF_suspected")
        items = [observation(window, label) for window, label in zip(windows, labels)]
        replay_af(store, SCOPE, profile, observations=items)
        result = events(store)
        assert len(result) == 2  # The tied cell is indeterminate and cannot be bridged.

    with StateStore(tmp_path / "bridge.sqlite3") as store:
        windows = load(store, 4)
        # Calibrated probabilities make the two overlaps on either side of
        # the five-second negative span independently observable.
        profile = replace(PROFILE, activation_windows=2, activation_seconds=10, mode="score",
                          score_threshold=0.5, score_semantics="af_probability", producer="fixture",
                          producer_version="1", temporal_cells={
                              "fusion": "calibrated_probability", "calibration_id": "frozen",
                              "probability_threshold": 0.6, "max_bridge_known_negative_seconds": 5,
                          })
        items = [
            replace(observation(window, None), score=score, score_semantics="af_probability")
            for window, score in zip(windows, (1.0, 0.3, 0.3, 1.0))
        ]
        replay_af(store, SCOPE, profile, observations=items)
        episode, = events(store)
        assert episode["supported_duration_seconds"] == 20
        assert episode["bridged_known_negative_intervals"] == [[shift(START, 10), shift(START, 15)]]
        assert episode["support_intervals"] == [
            [shift(START, 0), shift(START, 10)], [shift(START, 15), shift(START, 25)],
        ]


def test_af_burden_projects_coverage_without_episode_and_retains_earlier_version(tmp_path):
    with StateStore(tmp_path / "burden.sqlite3") as store:
        windows = load(store, 4)
        project_pending(store, SCOPE)
        profile = replace(PROFILE, activation_windows=2, activation_seconds=10, temporal_cells={}, af_burden={
            "period_seconds": 25, "included_statuses": ["active", "interrupted", "closed"],
        })
        original = [observation(window, "non_AF_or_other") for window in windows]
        stats = replay_af(store, SCOPE, profile, observations=original)
        assert stats["episode_versions_written"] == 0
        snapshot = project_pending(store, SCOPE)
        assert snapshot["long_term_state"]["af_burden"] == 0
        initial, = snapshot["long_term_state"]["af_burden_metrics"]
        assert initial["denominator_seconds"] == 25 and initial["quality_status"] == "complete"
        assert not initial["included_event_ids"]
        updates = [observation(window, "AF_suspected", revision="2", supersedes=prior.observation_id)
                   for window, prior in zip(windows[:2], original[:2])]
        replay_af(store, SCOPE, profile, observations=updates)
        revised = project_pending(store, SCOPE)
        burden, = revised["long_term_state"]["af_burden_metrics"]
        assert (burden["numerator_seconds"], burden["denominator_seconds"], burden["value"]) == (10, 20, 0.5)
        assert burden["included_event_versions"][0]["event_version"] == revised["event_summary"]["af_episode_refs"][0]["event_version"]
        assert burden["coverage_ratio"] == 0.8
        assert burden["excluded_intervals"] == [{
            "start": shift(START, 10), "end": shift(START, 15), "reason": "no_determinate_af_cell",
        }]
        assert "partial_af_burden_coverage" in revised["unresolved_items"]
        repository = ProjectionRepository(store)
        historical = repository.recorded(SCOPE, windows[-1].end, snapshot["generated_at"])
        assert historical["long_term_state"] == snapshot["long_term_state"]
        with store.transaction(write=True):
            as_of = run_task(store, Task(*SCOPE, "state", windows[-1].end,
                                          available_by=snapshot["generated_at"]))["result"]
        assert as_of["long_term_state"]["af_burden_metrics"] == [initial]
        evidence_ids = {row[0] for row in store.db.execute(
            "SELECT object_id FROM state_snapshot_evidence WHERE snapshot_id=?", (revised["snapshot_id"],),
        )}
        assert burden["evidence_object_id"] in evidence_ids
        episode_evidence, = revised["source_refs"]["af_episode_evidence_ids"]
        assert episode_evidence in evidence_ids
        saved = store.db.execute("SELECT body FROM evidence_objects WHERE object_id=?", (episode_evidence,)).fetchone()
        assert json.loads(saved["body"])["payload"]["event_version"] == burden["included_event_versions"][0]["event_version"]


def test_af_burden_does_not_mix_profiles_or_fill_unclassified_rhythm(tmp_path):
    with StateStore(tmp_path / "burden-scope.sqlite3") as store:
        windows = load(store, 3)
        profile = replace(PROFILE, activation_windows=1, activation_seconds=5, temporal_cells={}, af_burden={
            "period_seconds": 20, "denominator_definition": "elapsed_monitoring_duration", "included_statuses": ["active"],
        })
        replay_af(store, SCOPE, profile, observations=[observation(windows[0], "AF_suspected")])
        first, = project_pending(store, SCOPE)["long_term_state"]["af_burden_metrics"]
        assert first["denominator_seconds"] == 20
        assert first["determinate_rhythm_seconds"] == 10
        assert first["uncertainty"]["lower_bound"]
        other = replace(profile, profile_id="valid-signal", af_burden={
            "period_seconds": 20, "denominator_definition": "valid_monitoring_duration",
        })
        replay_af(store, SCOPE, other)
        projected = project_pending(store, SCOPE)["long_term_state"]
        assert projected["af_burden"] is None
        metrics = {item["af_profile_id"]: item for item in projected["af_burden_metrics"]}
        incomplete = metrics["valid-signal"]
        assert incomplete["denominator_seconds"] == 20 and incomplete["value"] is None
        assert incomplete["uncertainty"]["reason"] == "valid_signal_contains_unclassified_rhythm"
        assert metrics[profile.profile_id] == first


def test_worker_restarts_between_aggregation_and_downstream_and_resolves_out_of_order_input(tmp_path, capsys):
    path = tmp_path / "worker.sqlite3"
    scope_args = ["--patient", SCOPE[0], "--stream", SCOPE[1]]
    config = tmp_path / "profile.json"
    config.write_text(json.dumps(asdict(PROFILE)), encoding="utf-8")
    with StateStore(tmp_path / "fixture-source.sqlite3") as fixture:
        windows = load(fixture, 2)
    early = observation(windows[0], "AF_suspected")
    late_parent = observation(windows[1], "non_AF_or_other")
    child = observation(windows[1], "AF_suspected", revision="2", supersedes=late_parent.observation_id)
    journal = tmp_path / "rhythm.jsonl"
    journal.write_text("\n".join(json.dumps(asdict(item)) for item in (child, early, late_parent)), encoding="utf-8")
    assert main(["--db", str(path), "af-subscribe", *scope_args, "--profile", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["subscribed"]
    submit = ["--db", str(path), "rhythm-submit", *scope_args, str(journal)]
    assert main(submit) == 0 and json.loads(capsys.readouterr().out)["pending"] == 3
    with StateStore(path) as store:
        load(store, 2)
    work = ["--db", str(path), "af-worker", *scope_args]
    assert main([*work, "--step-limit", "1"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["aggregation_steps"] == 1 and first["rhythm_committed"] == 3 and first["work_pending"]
    with StateStore(path) as store:
        job, = AFWorkerRepository(store).jobs(SCOPE)
        assert job["phase"] == "downstream" and job["watermark"] == windows[0].end
        assert job["requested_seq"] == 5
        assert job["pending_event_start"] == windows[0].start
    assert main(work) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["aggregation_steps"] == 1 and result["downstream_steps"] == 2 and not result["work_pending"]
    assert main(submit) == 0 and json.loads(capsys.readouterr().out)["submitted"] == 0
    assert main(work) == 0 and json.loads(capsys.readouterr().out)["episode_versions_written"] == 0
    with StateStore(path) as store:
        event, = events(store)
        assert event["status"] == "active" and event["event_version"] == 2
        assert store.db.execute("SELECT count(*) FROM af_lifecycle_outbox").fetchone()[0] == 2
        assert store.db.execute("SELECT count(*) FROM rule_proposal_versions").fetchone()[0] == 1
        job, = AFWorkerRepository(store).jobs(SCOPE)
        assert job["requested_seq"] == job["processed_seq"] and job["phase"] == "idle"


def test_worker_rolls_back_aggregate_failure_and_recovers_downstream_failure(tmp_path, monkeypatch):
    path = tmp_path / "recover.sqlite3"
    with StateStore(path) as store:
        windows = load(store, 2)
        af_worker.subscribe_af(store, SCOPE, PROFILE, load_rule_set())
        with store.transaction(write=True):
            inbox = RhythmIngress(store)
            for window in windows:
                inbox.submit(SCOPE, observation(window, "AF_suspected"))
            inbox.drain(SCOPE)

        def fail(*_args, **_kwargs):
            raise RuntimeError("simulated worker failure")

        with monkeypatch.context() as patch:
            patch.setattr(AFWorkerRepository, "begin_downstream", fail)
            with pytest.raises(RuntimeError, match="simulated worker failure"):
                af_worker.drain_af_work(store, SCOPE, window_limit=10)
        assert events(store) == []
        assert store.db.execute("SELECT count(*) FROM af_assessments").fetchone()[0] == 0
        job, = AFWorkerRepository(store).jobs(SCOPE)
        assert job["phase"] == "aggregate" and job["failed_attempts"] == 1

        with monkeypatch.context() as patch:
            patch.setattr(af_worker, "project_pending", fail)
            with pytest.raises(RuntimeError, match="simulated worker failure"):
                af_worker.drain_af_work(store, SCOPE, window_limit=10)
        committed, = events(store)
        job, = AFWorkerRepository(store).jobs(SCOPE)
        assert committed["status"] == "active" and job["phase"] == "downstream"
        assert job["failed_attempts"] == 1

    with StateStore(path) as store:
        recovered = af_worker.drain_af_work(store, SCOPE, window_limit=10)
        assert recovered["downstream_steps"] == 1 and recovered["aggregation_steps"] == 0
        assert events(store) == [committed]
        assert store.db.execute("SELECT count(*) FROM rule_proposal_versions").fetchone()[0] == 1


def test_worker_reconsiders_guarded_observation_when_raw_watermark_advances(tmp_path):
    with StateStore(tmp_path / "raw-release.sqlite3") as store:
        windows = load(store, 2)
        af_worker.subscribe_af(store, SCOPE, PROFILE, load_rule_set())
        guarded = replace(observation(windows[1], "AF_suspected"),
                          required_input_end_sample=windows[1].sample_end + 125)
        with store.transaction(write=True):
            inbox = RhythmIngress(store)
            inbox.submit(SCOPE, observation(windows[0], "AF_suspected"))
            inbox.submit(SCOPE, guarded)
        af_worker.drain_af_work(store, SCOPE)
        assert all(event["status"] != "active" for event in events(store))
        release = shift(windows[-1].end, 1)
        with store.transaction(write=True):
            store.record_release(SCOPE, windows[-1].record_id, release, now())
        advanced = af_worker.drain_af_work(store, SCOPE)
        assert advanced["aggregation_steps"] == 1 and not advanced["work_pending"]
        episode, = events(store)
        assert episode["status"] == "active" and episode["decision_watermark"] == release


def test_rhythm_ingress_quarantines_wrong_scope_and_rejects_cycles(tmp_path):
    with StateStore(tmp_path / "rhythm-inbox.sqlite3") as store:
        window, = load(store, 1)
        inbox = RhythmIngress(store)
        with store.transaction(write=True):
            wrong = ("another-patient", SCOPE[1])
            outsider = replace(observation(window, "AF_suspected"), observation_id="wrong-patient")
            inbox.submit(wrong, outsider)
            assert inbox.drain(wrong) == {"committed": 0, "conflicts": 1}
            assert inbox.conflicts(wrong)[0]["observation_id"] == "wrong-patient"
            prior = replace(observation(window, "AF_suspected"), observation_id="cycle-a", supersedes="cycle-b")
            inbox.submit(SCOPE, prior)
            with pytest.raises(ValueError, match="contain a cycle"):
                inbox.submit(SCOPE, replace(prior, observation_id="cycle-b", supersedes="cycle-a"))
            assert inbox.drain(SCOPE) == {"committed": 0, "conflicts": 0}
            assert inbox.counts(SCOPE)["pending"] == 1
