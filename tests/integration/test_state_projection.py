from dataclasses import replace
import sqlite3
import json
from contextlib import closing

import numpy as np
import pytest

from agent.cli import main
from agent.core import Task, run_task
from agent.patient_state import project_pending
from agent.proactive import ProactiveEngine
from agent.projection_store import ProjectionRepository
from agent.schema import MonitoringProfile, SignalWindow, now, shift
from agent.state import StateStore

START = "2026-01-01T00:00:00+00:00"
SCOPE = ("p1", "lead-i")


def signal(index, *, flat=False):
    t = np.arange(1250) / 125
    phase = (t + 0.5) % 1 - 0.5
    values = np.zeros(1250) if flat else np.exp(-0.5 * (phase / 0.025) ** 2)
    return SignalWindow(*SCOPE, "record", START, "replay", index * 1250, 125, "I", "mV", "fixture", values)


def acquire(store, window):
    return ProactiveEngine(store, MonitoringProfile()).ingest(window, source="fixture", cursor=window.sample_end)


def state_query(store, *, cutoff, mode):
    with store.transaction(write=True):
        return run_task(store, Task(*SCOPE, "state", shift(START, 60),
                                    available_by=cutoff, state_mode=mode))["result"]


def test_recorded_history_and_late_revision(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        repo = ProjectionRepository(store)
        window = signal(0)
        assert acquire(store, window)
        evidence_only = now()
        assert state_query(store, cutoff=evidence_only, mode="recorded") is None
        rebuilt = state_query(store, cutoff=evidence_only, mode="reconstructed")
        assert rebuilt["current_physiological_state"]["heart_rate_bpm"] == 60
        assert rebuilt["query_mode"] == "as_of_rebuild"
        original = project_pending(store, SCOPE)
        assert original["state_version"] == 1
        assert acquire(store, signal(1, flat=True))
        with store.transaction(write=True):
            available = now()
            corrected = {"quality": "usable", "heart_rate_bpm": 75, "median_rr_ms": 800}
            assert repo.append_observation_revision(
                SCOPE, window.window_id, corrected, revision_id="correction-A", available_at=available,
            )
            assert not repo.append_observation_revision(
                SCOPE, window.window_id, corrected, revision_id="correction-A", available_at=available,
            )
            with pytest.raises(ValueError, match="idempotency"):
                repo.append_observation_revision(
                    SCOPE, window.window_id, dict(corrected, heart_rate_bpm=80, median_rr_ms=750),
                    revision_id="correction-A", available_at=available,
                )
        latest = project_pending(store, SCOPE)
        assert latest["state_version"] == 2
        assert latest["current_signal_state"]["quality"] == "unusable"
        assert latest["current_physiological_state"]["heart_rate_bpm"] == 75
        assert latest["current_physiological_state"]["age_seconds"] == 10
        assert latest["data_coverage"]["valid_duration_seconds"] == 10
        assert state_query(store, cutoff=original["generated_at"], mode="recorded") == original
        assert state_query(store, cutoff=evidence_only, mode="reconstructed") == rebuilt
        assert state_query(store, cutoff=now(), mode="recorded") == latest


def test_projection_failure_replays_atomic_commit_and_outbox(tmp_path, monkeypatch):
    path = tmp_path / "state.sqlite3"
    with StateStore(path) as store:
        acquire(store, signal(0))
        original_commit = ProjectionRepository.commit

        def fail_after_commit_logic(self, *args, **kwargs):
            original_commit(self, *args, **kwargs)
            raise RuntimeError("simulated crash before transaction commit")

        with monkeypatch.context() as patch:
            patch.setattr(ProjectionRepository, "commit", fail_after_commit_logic)
            with pytest.raises(RuntimeError, match="simulated crash"):
                project_pending(store, SCOPE)
        assert store.checkpoint(SCOPE, "fixture") == 1250
        assert ProjectionRepository(store).pending(SCOPE)["attempt_count"] == 1
        for table in ("state_snapshots", "state_heads", "projection_checkpoints", "state_components", "outbox_events"):
            assert store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0

    with StateStore(path) as store:
        state = project_pending(store, SCOPE)
        repo = ProjectionRepository(store)
        assert state["state_version"] == 1
        assert repo.pending(SCOPE) is None
        assert project_pending(store, SCOPE) is None
        assert store.db.execute("SELECT count(*) FROM state_snapshot_evidence").fetchone()[0] == 4
        outbox, = repo.pending_outbox(SCOPE)

        def refuse(_):
            raise RuntimeError("offline consumer")

        with pytest.raises(RuntimeError, match="offline consumer"):
            repo.publish_pending(SCOPE, refuse)
        assert repo.pending_outbox(SCOPE) == [outbox]
        received = []
        assert repo.publish_pending(SCOPE, received.append) == 1
        assert received == [outbox]
        assert repo.publish_pending(SCOPE, received.append) == 0
        backup = tmp_path / "backup.sqlite3"
        store.backup_to(backup)
        with pytest.raises(FileExistsError):
            store.backup_to(backup)
    with closing(sqlite3.connect(backup)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert restored.execute("SELECT version FROM state_heads").fetchone()[0] == 1


def test_late_revision_rebuilds_historical_trend_bucket(tmp_path):
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = ProactiveEngine(store, MonitoringProfile(short_seconds=10, medium_seconds=20))
        for i in range(4):
            window = signal(i)
            engine.ingest(window, source="fixture", cursor=window.sample_end)
        project_pending(store, SCOPE)
        repo = ProjectionRepository(store)
        with store.transaction(write=True):
            repo.append_observation_revision(
                SCOPE, signal(0).window_id, {"quality": "usable", "heart_rate_bpm": 80, "median_rr_ms": 750},
                revision_id="earlier-bucket", available_at=now(),
            )
        snapshot = project_pending(store, SCOPE)
        revised = snapshot["component_refs"][f"trend_revision:{shift(START, 20)}"]
        row = store.db.execute("SELECT body FROM state_components WHERE id=?", (revised,)).fetchone()
        assert json.loads(row["body"])["mean_hr_bpm"] == 70
        assert snapshot["trend"]["mean_hr_bpm"] == 60


def test_patient_summary_pins_explicit_contexts_and_never_reads_other_patient(tmp_path, capsys):
    path = tmp_path / "contexts.sqlite3"
    with StateStore(path) as store:
        first = signal(0)
        second = replace(first, stream_id="secondary", time_basis="acquisition")
        outsider = replace(first, patient_id="other-patient", stream_id="external")
        for window in (first, second, outsider):
            acquire(store, window)
            project_pending(store, (window.patient_id, window.stream_id))
        previous = now()
        acquire(store, signal(1))
        project_pending(store, SCOPE)
    args = [
        "--db", str(path), "patient-summary", "--patient", SCOPE[0],
        "--context", SCOPE[1], "--context", "secondary", "--context", "external",
        "--until", shift(START, 30), "--available-by", previous,
    ]
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scope_type"] == "patient" and report["monitoring_context_id"] is None
    assert report["as_of_event_time"] is None
    assert report["unavailable_context_ids"] == ["external"]
    assert report["snapshot_status"] == "partial"
    assert [(row["monitoring_context_id"], row["time_domain_id"], row["state_version"])
            for row in report["contexts"]] == [(SCOPE[1], "replay", 1), ("secondary", "acquisition", 1)]
    assert len(report["source_refs"]["recorded_context_snapshots"]) == 2
    assert main(args[:-2]) == 0
    later = json.loads(capsys.readouterr().out)
    assert later["contexts"][0]["state_version"] > report["contexts"][0]["state_version"]
    assert later["snapshot_id"] != report["snapshot_id"]


def test_measurement_revision_cli_updates_queries_and_recovers_projection_on_retry(tmp_path, capsys, monkeypatch):
    path = tmp_path / "state.sqlite3"
    window = signal(0)
    with StateStore(path) as store:
        acquire(store, window)
        original_state = project_pending(store, SCOPE)

    scope = ("--patient", SCOPE[0], "--stream", SCOPE[1])
    base = ("--db", str(path))
    target = (*scope, "--window-id", window.window_id)
    prior_cutoff = original_state["generated_at"]

    def call(*args):
        assert main((*base, *args)) == 0
        return json.loads(capsys.readouterr().out)

    original = call("measurement-history", *target)
    native_id = original["effective_observation_id"]
    options = ("measurement-revise", *target, "--expected-observation-id", native_id,
               "--revision-id", "manual-a", "--actor", "reviewer", "--reason", "checked source markers",
               "--r-peak", "50", "--r-peak", "150", "--r-peak", "250", "--r-peak", "350")

    def fail_projection(*args, **kwargs):
        raise RuntimeError("interrupted after saving the observation")

    with monkeypatch.context() as patch:
        patch.setattr(ProjectionRepository, "commit", fail_projection)
        assert main((*base, *options)) == 1
    assert "interrupted after saving the observation" in capsys.readouterr().err
    durable = call("measurement-history", *target)
    result = call(*options)
    revision = result["observation"]
    assert not result["added"]
    assert durable["effective_observation_id"] == revision["object_id"]
    assert revision["producer_name"] == "manual_measurement_revision"
    assert revision["payload"]["supersedes_observation_id"] == native_id
    assert revision["payload"]["revision_provenance"]["actor"] == "reviewer"
    assert revision["payload"]["rr_intervals_ms"] == [800.0, 800.0, 800.0]
    assert call(*options) == result

    latest = call("query", *scope, "latest", "--until", window.end)["result"]
    assert latest["measurement"]["heart_rate_bpm"] == 75
    assert latest["measurement_observation_id"] == revision["object_id"]
    assert latest["source_measurement"]["heart_rate_bpm"] == 60
    trend = call("query", *scope, "trend", "--since", window.start, "--until", window.end)["result"]
    assert trend["mean_hr_bpm"] == 75 and trend["rr_summary"]["median_rr_ms"] == 800
    current = call("query", *scope, "state", "--until", window.end, "--state-mode", "recorded")["result"]
    assert current["current_physiological_state"]["source_observation_id"] == revision["object_id"]
    assert current["current_physiological_state"]["heart_rate_bpm"] == 75
    older = call("query", *scope, "state", "--until", window.end, "--state-mode", "recorded",
                 "--available-by", prior_cutoff)["result"]
    assert older == original_state
    assert call("query", *scope, "latest", "--until", window.end, "--available-by", prior_cutoff)[
        "result"]["measurement"]["heart_rate_bpm"] == 60

    stale = ("measurement-revise", *target, "--expected-observation-id", native_id, "--revision-id", "stale",
             "--actor", "reviewer", "--reason", "parallel request", "--withhold")
    assert main((*base, *stale)) == 1
    assert "effective observation changed" in capsys.readouterr().err
    invalid = ("measurement-revise", *target, "--expected-observation-id", revision["object_id"],
               "--revision-id", "invalid", "--actor", "reviewer", "--reason", "check samples",
               "--r-peak", "50", "--r-peak", "50", "--r-peak", "300")
    assert main((*base, *invalid)) == 1
    assert "increasing R-peak indices" in capsys.readouterr().err

    withheld = call("measurement-revise", *target, "--expected-observation-id", revision["object_id"],
                    "--revision-id", "manual-b", "--actor", "reviewer", "--reason", "insufficient context", "--withhold")
    assert withheld["added"] and withheld["observation"]["payload"]["quality"] == "unusable"
    assert call("query", *scope, "latest", "--until", window.end)["completion_issues"] == ["latest_signal_unusable"]
    final = call("measurement-history", *target)
    assert final["effective_observation_id"] == withheld["observation"]["object_id"]
    assert [row["object_id"] for row in final["observations"]] == [
        native_id, revision["object_id"], withheld["observation"]["object_id"],
    ]
    assert final["source_measurement"]["heart_rate_bpm"] == 60
    assert call(*options)["observation"]["object_id"] == revision["object_id"]
