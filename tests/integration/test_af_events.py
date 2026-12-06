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
from agent.reactive.ask import ask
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


def test_af_lifecycle_requires_full_negative_support_and_persists_versions(tmp_path, capsys):
    database = tmp_path / "af.sqlite3"
    with StateStore(database) as store:
        windows = load(store, 6)
        items = [observation(window, "AF_suspected" if i < 2 else "non_AF_or_other")
                 for i, window in enumerate(windows)]
        replay_af(store, SCOPE, PROFILE, until=shift(START, 20), observations=items)
        first, = events(store)
        assert first["status"] == "active" and first["supported_duration_seconds"] == 15
        assert first["termination_intervals"] == []
        replay_af(store, SCOPE, PROFILE, until=shift(START, 25))
        pending, = events(store)
        assert pending["pending_end"]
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
    command = ["--db", str(database), "event-history", "--patient", SCOPE[0], "--stream", SCOPE[1],
               "--event-id", first["event_id"], "--until", shift(START, 40), "--available-by"]
    assert main(command + [now(), "--limit", "1"]) == 0
    page = json.loads(capsys.readouterr().out)
    assert [row["event_version"] for row in page["versions"]] == [closed["event_version"]]
    assert page["next_before_version"] == closed["event_version"]
    assert main(command + [now(), "--before-version", str(closed["event_version"])]) == 0
    older = json.loads(capsys.readouterr().out)["versions"]
    assert [row["event_version"] for row in older] == [pending["event_version"], first["event_version"]]
    assert main(command + [first["available_at"]]) == 0
    assert [row["event_version"] for row in json.loads(capsys.readouterr().out)["versions"]] == [first["event_version"]]
    unknown = command.copy()
    unknown[unknown.index("--patient") + 1] = "other"
    assert main(unknown + [now()]) == 0
    assert json.loads(capsys.readouterr().out)["versions"] == []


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
        review, = run_pending_proposals(store, SCOPE)["tasks"]
        assert review["status"] == "evidence_available"
        run = json.loads(store.db.execute("SELECT body FROM runs WHERE id=?", (review["run_id"],)).fetchone()[0])
        assert run["task"]["intent"] == "reconcile_retracted_af_episode"
        assert run["result"]["status"] == "retracted"
        assert run["result"]["event_version"] > original["event_version"]
        assert run_pending_proposals(store, SCOPE)["processed"] == 0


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
        cutoff = now()
        options = {"until": windows[-1].end, "available_by": cutoff}
        answered = ask(store, SCOPE, "这次为什么告警？", alert_id=alert["alert_id"], **options)
        assert answered["facts"]["alert"]["alert_version"] == alert["alert_version"]
        assert answered["facts"]["episodes"][0]["event_version"] == episode["event_version"]
        assert {item["evidence_type"] for item in answered["evidence"]} >= {
            "alert_record_version", "event_episode_version", "rule_evaluation",
        }
        unavailable = ask(store, SCOPE, "为什么告警？", alert_id=alert["alert_id"],
                          **(options | {"available_by": shift(alert["available_at"], -0.000001)}))
        assert unavailable["facts"] is None and unavailable["stop_reason"] == "evidence_incomplete"


def test_ask_composes_verified_trends_and_rejects_model_scope_overrides(tmp_path, capsys):
    from agent.data.assets import sha256
    from agent.evaluation.agent_questions import evaluate_questions, main as eval_main
    from agent.evaluation.generate_question_cases import generate_question_protocol
    from agent.reviews.measurement_revision import MeasurementRevisionService

    db = tmp_path / "ask.sqlite3"
    snapshot = tmp_path / "frozen.sqlite3"
    with StateStore(db) as store:
        windows = load(store, 4)
        cutoff = now()
        options = {"until": windows[-1].end, "available_by": cutoff}
        missing = ask(store, SCOPE, "这个窗口的心率？", **options)
        assert missing["missing"] == ["window_id"] and not missing["task_runs"]

        def router(question):
            assert not store.db.in_transaction
            assert question == "这个窗口的心率？"
            return {"intent": "ecg-window-analysis", "patient": "wrong-scope"}

        answered = ask(store, SCOPE, "这个窗口的心率？", window_id=windows[-1].window_id,
                       mode="routed", router=router, **options)
        assert answered["routing"]["source"] == "template_fallback"
        assert answered["facts"]["window_id"] == windows[-1].window_id
        assert answered["facts"]["measurement"]["heart_rate_bpm"] == pytest.approx(60)
        wrong_scope = ask(store, ("other", SCOPE[1]), "这个窗口的心率？", window_id=windows[-1].window_id, **options)
        assert wrong_scope["facts"] is None and not wrong_scope["evidence"]
        compare = ask(store, SCOPE, "过去两段心率趋势如何变化？", since=windows[1].end,
                      reference_since=START, reference_until=windows[1].end, **options)
        assert compare["facts"]["mean_hr_change_bpm"] == pytest.approx(0)
        assert compare["facts"]["comparability"] == "same_lead_and_time_basis"
        assert compare["facts"]["reference"]["contributed_seconds"] == 15
        assert len(compare["task_runs"]) == 2
        assert store.db.execute("SELECT count(*) FROM windows").fetchone()[0] == 4
        store.backup_to(snapshot)
        revisions = MeasurementRevisionService(store)
        window = windows[-1]
        history = revisions.history(SCOPE, window.window_id, available_by=cutoff)
        revised = revisions.submit(
            SCOPE, window.window_id, "ask-revision", history["effective_observation_id"], actor="fixture",
            reason="fixture peak comparison", peaks=[window.sample_start + offset for offset in (100, 200, 300)],
        )["observation"]
        corrected = ask(store, SCOPE, "更正前后心率变化多少？", until=window.end, window_id=window.window_id,
                        available_by=revised["availability_time"], reference_available_by=cutoff)
        assert corrected["facts"]["heart_rate_change_bpm"] == pytest.approx(15)
        assert corrected["facts"]["reference"]["measurement"]["observation_id"] == history["effective_observation_id"]
        assert corrected["facts"]["current"]["measurement"]["observation_id"] == revised["object_id"]

    assert main(["--db", str(db), "ask", "这个窗口的心率？", "--patient", SCOPE[0], "--stream", SCOPE[1],
                 "--window-id", windows[-1].window_id, "--until", options["until"], "--available-by", cutoff]) == 0
    assert json.loads(capsys.readouterr().out)["facts"]["window_id"] == windows[-1].window_id
    case = {
        "case_id": "window-hr", "question_group": "fixture-window-1", "split": "test",
        "patient": SCOPE[0], "stream": SCOPE[1], "question": "这个窗口的心率？",
        "intent": "ecg-window-analysis", "status": "evidence_available",
        "parameters": options | {"window_id": windows[-1].window_id},
        "facts": [{"path": "/facts/measurement/heart_rate_bpm", "value": 60, "absolute_tolerance": 0.01}],
        "allowed_tools": ["get_ecg_window_analysis"], "required_tools": ["get_ecg_window_analysis"],
        "required_evidence": [{"evidence_type": "signal_window", "window_id": windows[-1].window_id}],
    }
    digest = sha256(snapshot)
    protocol = {"schema_version": "ecg-agent-qa-1", "snapshot_sha256": digest, "cases": [case]}
    manifest, output = tmp_path / "protocol.json", tmp_path / "results"
    manifest.write_text(json.dumps(protocol), encoding="utf-8")
    assert eval_main(["--snapshot", str(snapshot), "--protocol", str(manifest), "--split", "test",
                      "--repetitions", "2", "--output-dir", str(output)]) == 0
    metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))["template"]
    assert metrics["all_repetitions_pass_rate"] == 1 and metrics["attempts"] == 2
    assert not metrics["failure_counts"]
    assert sha256(snapshot) == digest
    generated = generate_question_protocol(snapshot, {SCOPE[0]: "test"}, windows_per_patient=2, seed=19)
    generated_metrics, generated_traces = evaluate_questions(snapshot, generated, split="test")
    assert len(generated["cases"]) == 4
    assert not any(trace["failures"] for trace in generated_traces)
    assert generated_metrics["template"]["attempt_pass_rate"] == 1

    class NoTools:
        metadata = {"endpoint_profile_id": "fixture"}

        def complete_json(self, system, data, **options):
            assert data == {"question": case["question"]}
            return {"intent": case["intent"], "status": case["status"],
                    "facts_json": '{"measurement":{"heart_rate_bpm":60}}'}

    control_metrics, control_traces = evaluate_questions(
        snapshot, protocol, split="test", modes=("no-tools",), control_client=NoTools(),
    )
    assert control_metrics["no-tools"]["fact_pass_rate"] == 1
    assert control_metrics["no-tools"]["attempt_pass_rate"] == 0
    assert control_traces[0]["tools"] == []
    assert set(control_traces[0]["failures"]) == {"required_evidence", "required_tool"}
    duplicate = case | {"case_id": "other-case", "split": "train"}
    with pytest.raises(ValueError, match="spans evaluation splits"):
        evaluate_questions(snapshot, protocol | {"cases": [case, duplicate]}, split="test")


def test_simulated_delivery_has_scoped_receipts_and_retries_without_duplicate_delivery(tmp_path, capsys, monkeypatch):
    from agent.alerts.notifications import AlertNotificationDispatcher
    from agent.repositories.alert_delivery_repository import AlertDeliveryRepository

    path = tmp_path / "notification.sqlite3"
    rule_path = tmp_path / "rule.json"
    rule_path.write_text(json.dumps({
        "rule_set_id": "notification-fixture", "version": "1", "rules": [{
            "rule_id": mode, "version": "1", "enabled": True,
            "condition": {"field": "event.status", "operator": "eq", "value": "active"},
            "action": "raise_internal_alert", "task_intent": "review", "delivery_mode": mode,
        } for mode in ("internal_only", "simulated")],
    }), encoding="utf-8")
    with StateStore(path) as store:
        windows = load(store, 2)
        replay_af(store, SCOPE, PROFILE, observations=[observation(window, "AF_suspected") for window in windows])
        drain_rules(store, SCOPE, load_rule_set(rule_path))
        lifecycle = AlertLifecycle(store)
        assert lifecycle.drain_requests(SCOPE) == 2
        assert lifecycle.drain_requests(SCOPE) == 0
        simulated_id = store.db.execute(
            "SELECT alert_id FROM alert_versions WHERE json_extract(body,'$.delivery_mode')='simulated'",
        ).fetchone()[0]
        lifecycle.transition(SCOPE, simulated_id, 1, "acknowledged", actor="operator", reason="simulator example")

        # Existing simulated versions can be recovered from a pre-outbox db.
        with store.transaction(write=True):
            for table in ("conversation_turns", "conversation_threads", "rehab_context_versions"):
                store.db.execute(f"DROP TABLE {table}")
            store.db.execute("DROP INDEX window_record_progress")
            for table in ("simulated_alert_receipts", "alert_delivery_attempts", "alert_delivery_outbox"):
                store.db.execute(f"DROP TABLE {table}")
            store.db.execute("DELETE FROM schema_migrations WHERE version>=18")
            store.db.execute("UPDATE state_repository_schema SET version=17")
            store.db.execute("PRAGMA user_version=17")

    base = ("--db", str(path))
    scope = ("--patient", SCOPE[0], "--stream", SCOPE[1])
    other = ("--patient", "another", "--stream", SCOPE[1])

    def call(*args):
        assert main((*base, *args)) == 0
        return json.loads(capsys.readouterr().out)

    assert call("deliver-alerts", *other) == {"delivered": 0, "failed": 0, "pending": 0}
    assert call("alert-deliveries", *other, "--alert-id", simulated_id) == []
    pending = call("alert-deliveries", *scope)
    assert [row["alert_version"] for row in pending] == [2, 1]
    assert all(row["alert_id"] == simulated_id and row["received_at"] is None for row in pending)

    class FailingAdapter:
        def deliver(self, scope, notification):
            raise OSError("simulated delivery failure")

    with StateStore(path) as store:
        assert AlertNotificationDispatcher(store, FailingAdapter()).drain(SCOPE, limit=100) == {
            "delivered": 0, "failed": 1, "pending": 2,
        }

    record_result = AlertDeliveryRepository.record_result

    def interrupted_acknowledgement(self, *args, **kwargs):
        record_result(self, *args, **kwargs)
        raise RuntimeError("interrupted after receiving and before acknowledgement commit")

    with monkeypatch.context() as patch, StateStore(path) as store:
        patch.setattr(AlertDeliveryRepository, "record_result", interrupted_acknowledgement)
        with pytest.raises(RuntimeError, match="before acknowledgement"):
            AlertNotificationDispatcher(store).drain(SCOPE, limit=1)
    pending = call("alert-deliveries", *scope)
    first = pending[-1]
    assert first["delivery_status"] == "pending" and first["received_at"] is not None
    assert [(item["outcome"], item["error"]) for item in first["attempts"]] == [("failed", "simulated delivery failure")]
    assert call("deliver-alerts", *scope, "--limit", "1") == {"delivered": 1, "failed": 0, "pending": 1}
    assert call("deliver-alerts", *scope) == {"delivered": 1, "failed": 0, "pending": 0}
    assert call("deliver-alerts", *scope) == {"delivered": 0, "failed": 0, "pending": 0}
    assigned = call("alert-deliveries", *scope, "--alert-id", simulated_id)
    assert all(row["delivery_status"] == "delivered" for row in assigned)
    assert assigned[-1]["received_at"] == first["received_at"]
    assert assigned[-1]["payload_hash"] == first["payload_hash"]
    assert [item["outcome"] for item in assigned[-1]["attempts"]] == ["failed", "delivered"]
    with StateStore(path) as store:
        receipts = [json.loads(row["body"]) for row in store.db.execute("SELECT body FROM simulated_alert_receipts")]
        assert sorted(msg["alert_version"] for msg in receipts) == [1, 2]
        assert all("recorded_action" not in msg and "samples" not in msg for msg in receipts)


def test_alert_escalation_replaces_pending_evidence_and_preserves_historical_priority(tmp_path, capsys):
    path = tmp_path / "escalation.sqlite3"
    profile_path = tmp_path / "escalation.json"
    active = {"field": "event.status", "operator": "eq", "value": "active"}
    profile_path.write_text(json.dumps({
        "rule_set_id": "escalation-fixture", "version": "1", "rules": [{
            "rule_id": "raise-priority", "version": "1", "enabled": True,
            "condition": {"all": [active, {"field": "event.previous_status", "operator": "eq", "value": "active"}]},
            "action": "raise_internal_alert", "task_intent": "review", "alert_priority": "P1",
            "target_alert_rule_id": "initial-alert",
        }, {
            "rule_id": "initial-alert", "version": "1", "enabled": True, "condition": active,
            "action": "raise_internal_alert", "task_intent": "review", "alert_priority": "P3",
            "delivery_mode": "simulated",
        }],
    }), encoding="utf-8")
    rules = load_rule_set(profile_path)
    with StateStore(path) as store:
        windows = load(store, 4)
        replay_af(store, SCOPE, PROFILE, until=windows[1].end,
                  observations=[observation(window, "AF_suspected") for window in windows[:2]])
        original, = events(store)
        drain_rules(store, SCOPE, rules)
        assert AlertLifecycle(store).apply_pending(SCOPE) == {"alerts_created": 1, "alerts_escalated": 0}
        alert_id = store.db.execute("SELECT alert_id FROM alert_versions").fetchone()[0]

        replay_af(store, SCOPE, PROFILE, until=windows[2].end,
                  observations=[observation(windows[2], "AF_suspected")])
        drain_rules(store, SCOPE, rules)
        assert store.db.execute("SELECT count(*) FROM alert_requests WHERE status='pending'").fetchone()[0] == 1

        # New evidence arrives before the escalation consumer runs.
        replay_af(store, SCOPE, PROFILE, observations=[observation(windows[3], "AF_suspected")])
        latest, = events(store)
        assert latest["event_id"] == original["event_id"]
        drain_rules(store, SCOPE, rules)
        assert AlertLifecycle(store).apply_pending(SCOPE) == {"alerts_created": 0, "alerts_escalated": 1}
        assert AlertLifecycle(store).apply_pending(SCOPE) == {"alerts_created": 0, "alerts_escalated": 0}
        assert store.db.execute("SELECT count(*) FROM alert_requests WHERE status='cancelled'").fetchone()[0] == 1
        project_pending(store, SCOPE)

    base = ("--db", str(path))
    scope = ("--patient", SCOPE[0], "--stream", SCOPE[1])
    target = ("--alert-id", alert_id)

    def call(*args):
        assert main((*base, *args)) == 0
        return json.loads(capsys.readouterr().out)

    first, escalated = call("alert-history", *scope, *target)
    assert first["priority"] == "P3" and escalated["priority"] == "P1"
    assert first["alert_id"] == escalated["alert_id"] and first["status"] == escalated["status"] == "open"
    assert escalated["priority_change"]["clinical_urgency"] == "not_assessed"
    assert escalated["priority_change"]["source"] == "rule"
    assert escalated["evidence_refs"][-1]["event_version"] == latest["event_version"]
    assert escalated["decision_watermark"] == latest["decision_watermark"]
    earlier, = call("query", *scope, "alerts", "--until", windows[2].end)["result"]
    assert earlier["priority"] == "P3"
    later, = call("query", *scope, "alerts", "--until", windows[3].end)["result"]
    assert later["priority"] == "P1"
    assert call("alert-deliveries", *scope, *target)[0]["alert_version"] == 2

    manual = ("alert-escalate", *scope, *target, "--expected-version", "2", "--actor", "operator",
              "--reason", "prioritize review")
    assert main((*base, *manual, "--priority", "P2")) == 1
    assert "higher than the current" in capsys.readouterr().err
    raised = call(*manual, "--priority", "P0")
    assert raised["alert_version"] == 3 and raised["priority_change"]["source"] == "manual"
    assert call(*manual, "--priority", "P0") == raised
    resolved = call("alert-update", *scope, *target, "--expected-version", "3", "--actor", "operator",
                    "--reason", "review complete", "resolved")
    assert resolved["priority"] == "P0" and resolved["alert_version"] == 4
    assert "priority_change" not in resolved
    assert main((*base, "alert-escalate", *scope, *target, "--expected-version", "4", "--priority", "P0",
                 "--actor", "operator", "--reason", "closed workflow")) == 1
    assert "only an active alert" in capsys.readouterr().err
    assert call(*manual, "--priority", "P0") == raised
    with StateStore(path) as store:
        assert events(store) == [latest]


def test_alert_workflow_keeps_human_action_and_event_history_independent(tmp_path, capsys):
    path = tmp_path / "review-alert.sqlite3"
    profile_path = tmp_path / "alert-rule.json"
    profile_path.write_text(json.dumps({
        "rule_set_id": "alert-review-fixture", "version": "1", "rules": [{
            "rule_id": "af-alert", "version": "1", "enabled": True,
            "condition": {"field": "event.status", "operator": "eq", "value": "active"},
            "action": "raise_internal_alert", "task_intent": "review",
        }],
    }), encoding="utf-8")
    with StateStore(path) as store:
        windows = load(store, 2)
        replay_af(store, SCOPE, PROFILE, observations=[observation(window, "AF_suspected") for window in windows])
        original, = events(store)
        project_pending(store, SCOPE)
        drain_rules(store, SCOPE, load_rule_set(profile_path))
        assert AlertLifecycle(store).drain_requests(SCOPE) == 1
        drain_rules(store, SCOPE)
        task, = run_pending_proposals(store, SCOPE)["tasks"]
        alert = store.db.execute("SELECT alert_id FROM alert_versions").fetchone()[0]
        replay_af(store, SCOPE, PROFILE, complete=True)
        final_episode, = events(store)
        assert final_episode["event_version"] > original["event_version"]

    base = ("--db", str(path))
    scope = ("--patient", SCOPE[0], "--stream", SCOPE[1])
    target = ("--alert-id", alert)
    reviewed_task = ("--review-task-id", task["task_id"], "--review-revision", "1")
    editor = (*base, "alert-update", *scope, *target, "--actor", "operator", "--reason", "workflow review")

    def call(*args):
        assert main(args) == 0
        return json.loads(capsys.readouterr().out)

    def transition(version, status, *options):
        return call(*editor, "--expected-version", str(version), status, *options)

    submitted = call(*base, "review-submit", *scope, "--task-id", task["task_id"], "--expected-revision", "0",
                     "--reviewer", "annotator", "--reviewer-role", "research", "--decision", "supported",
                     "--action-taken", "checked the pinned source windows")
    assert submitted["reviewed_event_version"] == original["event_version"]
    transition(1, "acknowledged")
    under_review = transition(2, "under_review")
    assert main((*editor, "--expected-version", "3", "action_recorded")) == 1
    assert "recorded alert action requires a description" in capsys.readouterr().err
    assert main((*editor, "--expected-version", "3", "action_recorded", "--review-task-id", task["task_id"],
                 "--review-revision", "2")) == 1
    assert "does not cover" in capsys.readouterr().err

    recorded = transition(3, "action_recorded", *reviewed_task)
    assert recorded["recorded_action"]["description"] == "checked the pinned source windows"
    assert recorded["recorded_action"]["review"]["review_id"] == submitted["review_id"]
    state = call(*base, "query", *scope, "state", "--until", windows[-1].end, "--state-mode", "recorded")["result"]
    assert alert in state["alert_summary"]["active_alert_ids"]
    assert state["alert_summary"]["latest_alert_status"] == "action_recorded"

    transition(4, "resolved")
    closed = transition(5, "closed")
    assert closed["recorded_action"] == recorded["recorded_action"]
    assert transition(3, "action_recorded", *reviewed_task) == recorded
    assert main((*editor, "--expected-version", "3", "action_recorded", "--action-taken", "different action")) == 1
    assert "alert version changed" in capsys.readouterr().err
    history = call(*base, "alert-history", *scope, *target)
    assert [row["status"] for row in history] == [
        "open", "acknowledged", "under_review", "action_recorded", "resolved", "closed",
    ]
    older = call(*base, "alert-history", *scope, *target, "--available-by", under_review["available_at"])
    assert older == history[:3]
    assert call(*base, "alert-history", "--patient", "another", "--stream", SCOPE[1], *target) == []
    state = call(*base, "query", *scope, "state", "--until", windows[-1].end, "--state-mode", "recorded")["result"]
    assert state["alert_summary"]["active_alert_count"] == 0
    assert state["alert_summary"]["latest_alert_status"] == "closed"
    with StateStore(path) as store:
        assert events(store) == [final_episode]


def test_proposal_workflow_pins_evidence_and_records_one_run(tmp_path, monkeypatch):
    from agent.core import proposal_workflow

    def interrupt(*args, **kwargs):
        raise RuntimeError("interrupted before committing proposal task")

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
        with monkeypatch.context() as patch:
            patch.setattr(proposal_workflow, "run_task", interrupt)
            with pytest.raises(RuntimeError, match="interrupted"):
                run_pending_proposals(store, SCOPE)
        assert store.db.execute("SELECT count(*) FROM agent_tasks").fetchone()[0] == 0
        result = run_pending_proposals(store, SCOPE)
        item, = result["tasks"]
        assert item["status"] == "evidence_available"
        run = json.loads(store.db.execute("SELECT body FROM runs WHERE id=?", (item["run_id"],)).fetchone()[0])
        assert run["result"]["event_version"] == episode["event_version"]
        assert run["trace"][1]["data"]["snapshot_id"] == snapshot["snapshot_id"]
        task = json.loads(store.db.execute("SELECT body FROM agent_tasks WHERE id=?", (item["task_id"],)).fetchone()[0])
        assert task["definition"] == run["task"]["definition"]
        assert task["definition"]["objective"] == "review_detected_af_episode_at_trigger"
        assert run["completion"]["human_review_required"]
        assert run["completion"]["reason"] == "requirements_verified"
        assert [(check["evidence_type"], check["status"]) for check in run["completion"]["requirements"]] == [
            ("signal_window", "verified"), ("event_episode_version", "verified"),
            ("signal_window", "verified"), ("patient_state_snapshot", "verified"),
        ]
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


def test_human_review_versions_are_scoped_atomic_and_keep_the_original_evidence(tmp_path, capsys, monkeypatch):
    from agent.repositories.task_repository import TaskRepository

    path = tmp_path / "review.sqlite3"
    with StateStore(path) as store:
        windows = load(store, 2)
        replay_af(store, SCOPE, PROFILE, observations=[observation(window, "AF_suspected") for window in windows])
        episode, = events(store)
        snapshot = project_pending(store, SCOPE)
        drain_rules(store, SCOPE)
        item, = run_pending_proposals(store, SCOPE)["tasks"]
        # Review feedback must continue to refer to the accepted version after
        # newer AF versions have been committed.
        replay_af(store, SCOPE, PROFILE, complete=True)
        closed_version = events(store)[0]["event_version"]
        assert closed_version > episode["event_version"]

        # Simulate an existing v16 database with completed evidence runs.
        with store.transaction(write=True):
            for table in ("simulated_alert_receipts", "alert_delivery_attempts", "alert_delivery_outbox"):
                store.db.execute(f"DROP TABLE {table}")
            store.db.execute("DROP INDEX agent_tasks_review_queue")
            store.db.execute("DROP TABLE agent_task_review_versions")
            store.db.execute("DELETE FROM schema_migrations WHERE version>=17")
            store.db.execute("UPDATE state_repository_schema SET version=16")
            store.db.execute("PRAGMA user_version=16")

    base = ("--db", str(path))
    scope = ("--patient", SCOPE[0], "--stream", SCOPE[1])
    selector = ("--task-id", item["task_id"])
    queue = (*base, "review-tasks", *scope)
    direct = (*base, "review-submit", *scope, *selector)
    initial = ("--expected-revision", "0", "--reviewer", "annotator-1", "--reviewer-role", "research",
               "--decision", "inconclusive", "--notes", "check the selected recording", "--follow-up-required")

    def call(*args):
        assert main(args) == 0
        return json.loads(capsys.readouterr().out)

    pending, = call(*queue)
    assert pending["task_id"] == item["task_id"] and pending["review_revision"] == 0
    before = call(*queue, *selector)
    assert before["reviews"] == [] and before["run"]["result"]["event_version"] == episode["event_version"]

    with monkeypatch.context() as patch:
        def interrupt(*args, **kwargs):
            raise RuntimeError("interrupted before saving task status")
        patch.setattr(TaskRepository, "advance", interrupt)
        assert main((*direct, *initial)) == 1
    assert "interrupted before saving task status" in capsys.readouterr().err
    assert call(*queue, *selector)["reviews"] == []
    reviewed = call(*direct, *initial)
    assert reviewed["review_revision"] == 1 and reviewed["feedback"]["reviewer_id"] == "annotator-1"
    assert reviewed["reviewed_event_id"] == episode["event_id"]
    assert reviewed["reviewed_event_version"] == episode["event_version"]
    assert reviewed["reviewed_evidence"]["snapshot_id"] == snapshot["snapshot_id"]
    assert reviewed["reviewed_evidence"]["source_refs"] == before["run"]["evidence"]
    assert call(*direct, *initial) == reviewed
    assert call(*queue) == []
    assert call(*queue, "--status", "follow_up_required")[0]["review_revision"] == 1

    next_review = ("--reviewer", "annotator-2", "--reviewer-role", "research", "--decision", "supported",
                   "--action-taken", "reviewed the saved source windows")
    assert main((*direct, "--expected-revision", "0", *next_review)) == 1
    assert "review revision changed" in capsys.readouterr().err
    wrong_scope = (*base, "review-submit", "--patient", "other", "--stream", SCOPE[1], *selector)
    assert main((*wrong_scope, "--expected-revision", "1", *next_review)) == 1
    assert "outside the monitoring scope" in capsys.readouterr().err
    follow_up = call(*direct, "--expected-revision", "1", *next_review)
    assert follow_up["review_revision"] == 2 and follow_up["resolution_status"] == "reviewed"
    assert call(*direct, *initial) == reviewed
    finished = call(*queue, *selector)
    assert finished["reviews"] == [reviewed, follow_up]
    assert finished["status"] == "reviewed" and finished["run"] == before["run"]
    assert [transition["status"] for transition in finished["transitions"]][-2:] == ["follow_up_required", "reviewed"]
    window = windows[0]
    history = call(*base, "measurement-history", *scope, "--window-id", window.window_id)
    updated = call(*base, "measurement-revise", *scope, "--window-id", window.window_id,
                   "--expected-observation-id", history["effective_observation_id"], "--revision-id", "reviewed",
                   "--actor", "annotator-2", "--reason", "document the selected review",
                   "--review-task-id", item["task_id"], "--review-revision", "2", "--withhold")
    assert updated["observation"]["payload"]["revision_provenance"]["review"]["review_id"] == follow_up["review_id"]
    with StateStore(path) as store:
        assert events(store)[0]["event_version"] == closed_version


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
            for table in ("simulated_alert_receipts", "alert_delivery_attempts", "alert_delivery_outbox"):
                store.db.execute(f"DROP TABLE {table}")
            store.db.execute("DROP INDEX agent_tasks_review_queue")
            store.db.execute("DROP TABLE agent_task_review_versions")
            for table in ("waveform_delivery_interruptions", "waveform_watches",
                          "waveform_rhythm_ends", "waveform_monitoring_ends", "waveform_conflicts",
                          "waveform_segments", "waveform_chunks", "waveform_journals"):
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
            for table in ("simulated_alert_receipts", "alert_delivery_attempts", "alert_delivery_outbox"):
                store.db.execute(f"DROP TABLE {table}")
            store.db.execute("DROP INDEX agent_tasks_review_queue")
            store.db.execute("DROP TABLE agent_task_review_versions")
            for table in ("waveform_delivery_interruptions", "waveform_watches",
                          "waveform_rhythm_ends", "waveform_monitoring_ends", "waveform_conflicts",
                          "waveform_segments", "waveform_chunks", "waveform_journals"):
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
    progress = ["--db", str(path), "stream-progress", *scope_args, "--record", "test"]
    assert main(progress) == 0
    streaming = json.loads(capsys.readouterr().out)
    assert streaming["record_progress"]["released_until_sample"] is None
    assert streaming["record_progress"]["last_committed_window"]["window_id"] == windows[1].window_id
    cursor, = streaming["stream_progress"]["af_workers"]
    assert cursor["phase"] == "downstream" and cursor["watermark"] == windows[0].end
    assert main(work) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["aggregation_steps"] == 1 and result["downstream_steps"] == 2 and not result["work_pending"]
    assert main(progress) == 0
    settled, = json.loads(capsys.readouterr().out)["stream_progress"]["af_workers"]
    assert settled["phase"] == "idle" and settled["requested_seq"] == settled["processed_seq"]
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


def test_rehab_review_pins_af_evidence_and_versions_late_context(tmp_path, monkeypatch, capsys):
    from datetime import date

    from agent.evaluation.rehab_reviews import evaluate_reviews
    from agent.reviews.rehab import compose_rehab_review, register_rehab_context
    from agent.reviews.judge_workflow import execute_rehab_judge, judge_gate
    from agent.reviews.judge_endpoint import JudgeEndpoint, _model_evidence
    from agent.reviews.rehab_judge import run_rehab_judge

    database = tmp_path / "rehab.sqlite3"
    with StateStore(database) as store:
        windows = load(store, 2)
        observations = [observation(window, "AF_suspected") for window in windows]
        observations.append(replace(observation(windows[-1], "non_AF_or_other", revision="second"),
                                    producer="comparison"))
        replay_af(store, SCOPE, replace(PROFILE, producer="fixture", producer_version="1"),
                  observations=observations)
        project_pending(store, SCOPE)
        drain_rules(store, SCOPE)
        review, = run_pending_proposals(store, SCOPE)["tasks"]
        run = json.loads(store.db.execute("SELECT body FROM runs WHERE id=?", (review["run_id"],)).fetchone()[0])
        cutoff = run["knowledge_cutoff"]
        later = shift(cutoff, 5)
        monkeypatch.setattr("agent.reviews.rehab.now", lambda: later)
        record = {"version": "1", "source": "training log", "available_at": cutoff}
        document = {
            "patient": SCOPE[0], "stream": SCOPE[1], "session_id": "exercise-session",
            "version": "1", "time_domain_id": "replay", "scenario": "supervised_training",
            "population": "heart_failure",
            "phases": [record | {"id": "exercise-phase", "phase": "exercise",
                                 "start": START, "end": shift(START, 60)}],
            "af_history": record | {"id": "af-history", "status": "known_af", "effective_from": START},
            "prescriptions": [record | {"id": "prescription", "phase": "exercise",
                                       "effective_from": START, "effective_until": shift(START, 60),
                                       "max_heart_rate_bpm": 100}],
            "observations": [
                record | {"id": "no-symptoms", "kind": "symptoms", "quality": "usable",
                          "observed_at": shift(START, 3), "unit": "list", "value": []},
                record | {"id": "workload", "kind": "workload", "quality": "usable",
                          "observed_at": shift(START, 6), "unit": "W", "value": 45},
                record | {"id": "bp-late", "kind": "systolic_bp", "quality": "usable", "available_at": later,
                          "observed_at": shift(START, 8), "unit": "mmHg", "value": 110},
                record | {"id": "bp-after-event-cutoff", "kind": "diastolic_bp", "quality": "usable",
                          "available_at": later, "observed_at": shift(START, 50), "unit": "mmHg", "value": 75},
            ],
        }
        options = {"guideline_as_of": date(2026, 12, 3)}
        first = compose_rehab_review(store, SCOPE, review["task_id"], document, **options)
        assert first["window_analysis"] is not None
        gate = judge_gate(first, "targeted")
        assert gate["invoke"] and "missing_or_unusable_context" in gate["reasons"]
        assert ("rhythm_evidence_conflict" in gate["reasons"]) == first["window_analysis"]["branch_disagreement"]
        assert first["window_evidence"]
        assert first["run_id"] == review["run_id"]
        assert first["context"]["observations"]["symptoms"]["value"] == []
        assert "symptoms" not in first["missing_or_unusable_context"]
        assert "systolic_bp" in first["missing_or_unusable_context"]
        assert first["guideline_lookup"]["status"] == "applicable"
        assert first["prescription_comparison"]["above_recorded_ceiling"] is False
        assert first["report_id"] == compose_rehab_review(store, SCOPE, review["task_id"], document, **options)["report_id"]
        later_report = compose_rehab_review(store, SCOPE, review["task_id"], document, available_by=later, **options)
        assert later_report["report_id"] != first["report_id"]
        assert later_report["window_analysis"] == first["window_analysis"]
        assert later_report["event"] == first["event"]
        assert later_report["context"]["observations"]["systolic_bp"]["id"] == "bp-late"
        assert "diastolic_bp" in later_report["missing_or_unusable_context"]
        monkeypatch.setattr("agent.repositories.rehab_context_repository.now", lambda: later)
        registered = register_rehab_context(store, SCOPE, document)
        assert register_rehab_context(store, SCOPE, document) == registered
        with pytest.raises(ValueError, match="different content"):
            register_rehab_context(store, SCOPE, document | {"observations": []})
        with pytest.raises(ValueError, match="observation kind or unit"):
            register_rehab_context(store, SCOPE, document | {
                "version": "bad", "observations": [document["observations"][0] | {"unit": "mmHg"}],
            })
        with pytest.raises(ValueError, match="requested cutoff"):
            compose_rehab_review(store, SCOPE, review["task_id"], session_id=document["session_id"], **options)
        registered_report = compose_rehab_review(
            store, SCOPE, review["task_id"], session_id=document["session_id"], available_by=later, **options,
        )
        assert registered_report == later_report
        v2 = options | {"schema_version": "hf-rehab-review-2"}
        bundle = compose_rehab_review(store, SCOPE, review["task_id"], document, **v2)
        by_role = {role: entry for entry in bundle["evidence_windows"] for role in entry["roles"]}
        assert {"anchor", "first_positive", "disagreement"} <= by_role.keys()
        assert by_role["first_positive"]["analysis"]["window_id"] == windows[0].window_id
        assert by_role["disagreement"]["analysis"]["window_id"] == windows[-1].window_id
        assert judge_gate(bundle, "targeted")["invoke"]
        assert "rhythm_evidence_conflict" in judge_gate(bundle, "targeted")["reasons"]
        updated = compose_rehab_review(store, SCOPE, review["task_id"], document, available_by=later, **v2)
        assert updated["evidence_windows"] == bundle["evidence_windows"]
        assert updated["report_id"] != bundle["report_id"]

        def reviewer(request):
            aliases, request_body = _model_evidence(request)
            reference = windows[-1].window_id
            assert reference not in json.dumps(request_body)
            assert aliases[reference] in {window["window_evidence_id"] for window in request_body["ecg_windows"]}
            return {"report_id": request["report_id"], "findings": [{
                "kind": "evidence_conflict", "question": "Can the disagreement be resolved?",
                "patient_evidence_ids": [reference], "guideline_clause_ids": [],
            }]}

        judged = run_rehab_judge(bundle, reviewer, model_id="synthetic", model_version="1")
        assert judged["status"] == "shadow_review" and judged["prompt_version"] == "hf-rehab-judge-2.1"
        endpoint = JudgeEndpoint("http://127.0.0.1:8000/v1", "fixture", "1")

        def synthetic_execute(report, configured, *, mode):
            assert report == bundle

            def configured_reviewer(request):
                return reviewer(request)

            configured_reviewer.metadata = {"endpoint_profile_id": "synthetic", "attempts": [{"status": "received"}]}
            return execute_rehab_judge(report, configured, mode=mode, reviewer=configured_reviewer)

        applicable = [row["clause_id"] for row in bundle["guideline_lookup"]["references"] if row["status"] == "applicable"]
        case = {
            "case_id": "fixture", "report_id": bundle["report_id"],
            "expected_lookup_status": "applicable", "top_k": 5, "expected_applicable_clause_ids": applicable,
            "allowed_applicable_clause_ids": applicable,
        }
        evaluation = evaluate_reviews([(case, bundle)], [("fixture_model", endpoint)], gate="targeted",
                                      execute=synthetic_execute)
        assert evaluation["retrieval_metrics"]["5"]["applicable_recall"] == 1
        assert evaluation["conditions"] == {"fixture_model": {"shadow_review": 1}}
        assert all("condition" not in row for row in evaluation["candidates"])
        assert {row["candidate_id"] for row in evaluation["candidates"]} == {
            row["candidate_id"] for row in evaluation["blind_key"]
        }
        assert store.db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        with pytest.raises(ValueError, match="scope"):
            compose_rehab_review(store, SCOPE, review["task_id"], document | {"patient": "other"}, **options)
        with pytest.raises(ValueError, match="time domains"):
            compose_rehab_review(store, SCOPE, review["task_id"], document | {"time_domain_id": "acquisition"}, **options)

    context_file, output = tmp_path / "session.json", tmp_path / "report.json"
    context_file.write_text(json.dumps(document), encoding="utf-8")
    args = ["--db", str(database), "rehab-review", "--patient", SCOPE[0], "--stream", SCOPE[1],
            "--task-id", review["task_id"], "--context", str(context_file), "--guideline-as-of", "2026-12-03",
            "--output", str(output)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert main(args) == 1
    capsys.readouterr()
    assert json.loads(output.read_text(encoding="utf-8")) == first
    assert main(args[:-2] + ["--schema-version", "hf-rehab-review-2"]) == 0
    assert json.loads(capsys.readouterr().out) == bundle
    register_args = args[:2] + ["rehab-context-add", *args[3:7], "--context", str(context_file)]
    assert main(register_args) == 0
    assert json.loads(capsys.readouterr().out) == registered
    session_args = args[:9] + ["--session-id", document["session_id"], "--guideline-as-of", "2026-12-03",
                              "--available-by", later]
    assert main(session_args) == 0
    assert json.loads(capsys.readouterr().out) == later_report
