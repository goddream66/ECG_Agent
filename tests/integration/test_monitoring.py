from contextlib import closing
import json
import sqlite3

import numpy as np
import pytest
import wfdb

from agent.evaluation.native_measurements import main as native_measurements_main
from agent.evaluation.noise_holter import main as noise_holter_main, record_paths

from agent.cli import main
from agent.core import Task, run_task
from agent.data import journal_windows
from agent.proactive import ProactiveEngine, drain_reviews
from agent.proactive import pipeline
from agent.schema import MonitoringProfile, SignalWindow, now, shift
from agent.state import StateStore


START = "2026-01-01T00:00:00+00:00"
FS = 125
WIDTH = 10 * FS


def waveform(hz=1):
    seconds = np.arange(WIDTH) / FS
    phase = (seconds * hz + 0.5) % 1 - 0.5
    return np.exp(-0.5 * (phase / (0.025 * hz)) ** 2)


def window(index, samples, patient="p"):
    return SignalWindow(patient, "lead1", "record", START, "replay", index * WIDTH, FS, "II", "mV", "fixture", samples)


def query(store, intent, end, *, patient="p", **kwargs):
    with store.transaction(write=True):
        return run_task(store, Task(patient, "lead1", intent, shift(START, end), **kwargs))


def test_recovery_deduplicates_alerts_and_preserves_history(tmp_path):
    path = tmp_path / "state.sqlite3"
    profile = MonitoringProfile(baseline_min_windows=2, experimental_hr_max=85)
    with StateStore(path) as store:
        engine = ProactiveEngine(store, profile)
        for i in range(3):
            engine.ingest(window(i, waveform(1.5)), source="fixture", cursor=i + 1)
        assert store.db.execute("SELECT count(*) FROM alerts").fetchone()[0] == 1
        assert store.db.execute("SELECT status FROM review_jobs").fetchone()[0] == "pending"

    with StateStore(path) as store:
        engine = ProactiveEngine(store, profile)
        drain_reviews(store, ("p", "lead1"))
        drain_reviews(store, ("p", "lead1"))
        assert store.db.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert not engine.ingest(window(2, waveform(1.5)), source="fixture", cursor=4)
        with pytest.raises(ValueError, match="conflicting"):
            engine.ingest(window(2, waveform()), source="fixture", cursor=5)
        assert store.checkpoint(("p", "lead1"), "fixture") == 4
        for i in (3, 4):
            engine.ingest(window(i, waveform()), source="fixture", cursor=i + 2)
        original = query(store, "events", 10)["result"][0]
        assert original["status"] == "candidate" and original["alert"] is None
        resolved = query(store, "event", 50, event_id=original["event_id"])["result"]
        assert resolved["status"] == "resolved"
        assert resolved["observed_until"] == shift(START, 50)
        assert resolved["last_matching_end"] == shift(START, 30)
        assert resolved["alert"]["channel"] == "internal_research_log"
        assert query(store, "latest", 50)["result"]["snapshot"]["baseline"]["window_count"] == 2
        assert query(store, "events", 50, patient="other")["status"] == "needs_review"
        assert query(store, "latest", 50, patient="other")["result"] is None


def test_gap_interrupts_episode_and_short_state_but_preserves_baseline(tmp_path):
    profile = MonitoringProfile(baseline_min_windows=2)
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = ProactiveEngine(store, profile)
        sequence = [(0, waveform()), (1, waveform()), (2, np.zeros(WIDTH)),
                    (3, np.zeros(WIDTH)), (7, waveform())]
        for index, samples in sequence:
            engine.ingest(window(index, samples), source="fixture", cursor=index + 1)
        with pytest.raises(ValueError, match="overlapping"):
            engine.ingest(window(6, waveform()), source="fixture", cursor=9)
        latest = query(store, "latest", 80)["result"]
        assert latest["gap_since"] == shift(START, 40)
        assert latest["snapshot"]["short"]["window_count"] == 1
        assert latest["snapshot"]["baseline"]["window_count"] == 3
        statuses = {event["kind"]: event["status"] for event in query(store, "events", 80)["result"]}
        assert statuses == {"stream_gap": "recorded", "signal_unusable": "interrupted"}
        assert query(store, "trend", 80, since=shift(START, 5))["result"]["window_count"] == 3
        assert query(store, "trend", 70, since=shift(START, 25))["status"] == "needs_review"
        assert query(store, "latest", 40)["trace"][0]["issues"] == ["latest_signal_unusable"]


@pytest.mark.parametrize("legacy", (False, True))
def test_cli_replays_wfdb_and_resumes_at_committed_sample(tmp_path, capsys, legacy):
    signal = np.tile(waveform(), 3)
    wfdb.wrsamp("sample", fs=FS, units=["mV"], sig_name=["II"], p_signal=signal[:, None], write_dir=str(tmp_path))
    database = tmp_path / "state.sqlite3"
    prefix = ["--db", str(database)]
    scope = ["--patient", "p", "--stream", "lead1"]
    replay = [*prefix, "replay", *scope, "--record", "sample", "--start", START, str(tmp_path / "sample.hea")]
    profile = tmp_path / "legacy.json"
    profile.write_text('{"memory_model":"legacy"}', encoding="utf-8")
    assert main(replay + (["--profile", str(profile)] if legacy else [])) == 0
    assert json.loads(capsys.readouterr().out)["committed_windows"] == 3
    assert main(replay) == 0
    assert json.loads(capsys.readouterr().out)["committed_windows"] == 0
    assert main([*prefix, "query", *scope, "latest", "--until", shift(START, 30)]) == 0
    latest = json.loads(capsys.readouterr().out)["result"]
    assert latest["sample_end"] == 3 * WIDTH
    assert latest["measurement"]["heart_rate_bpm"] == pytest.approx(60, abs=0.5)
    with StateStore(database) as store:
        assert store.profile_for_ingest(("p", "lead1")).memory_model == ("legacy" if legacy else "vitalagent")
        assert store.snapshot_evidence == "anchors"
    assert main([*prefix, "source-assets", *scope, "--record", "sample"]) == 0
    assets = json.loads(capsys.readouterr().out)
    assert {asset["file_format"] for asset in assets} == {"wfdb_header", "wfdb_signal"}
    assert all(asset["file_size_bytes"] > 0 and asset["created_at"] and asset["storage_uri"].startswith("file:///")
               for asset in assets)
    assert main([*prefix, "source-assets", "--patient", "other", "--stream", "lead1", "--record", "sample"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    with StateStore(database) as store:
        manifest = store.manifest_checksum(("p", "lead1"), "sample")
        assert manifest
        window = json.loads(store.latest(("p", "lead1"))["body"])
        assert set(window["processing_run"]["provenance"]["source_asset_ids"]) == {
            asset["source_asset_id"] for asset in assets
        }
        with store.transaction(write=True):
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
            store.db.execute("DELETE FROM schema_migrations WHERE version>=13")
            store.db.execute("UPDATE state_repository_schema SET version=12")
            store.db.execute("PRAGMA user_version=12")
    assert main(replay) == 0
    assert json.loads(capsys.readouterr().out)["committed_windows"] == 0
    assert main([*prefix, "source-assets", *scope, "--record", "sample"]) == 0
    rebound = json.loads(capsys.readouterr().out)
    assert {row["source_asset_id"] for row in rebound} == {row["source_asset_id"] for row in assets}
    with StateStore(database) as store:
        assert store.manifest_checksum(("p", "lead1"), "sample") == manifest
        # Simulate a checkpoint created before source hashes were recorded.
        with store.transaction(write=True):
            store.db.execute("DELETE FROM replay_manifests")
    assert main(replay) == 0
    assert json.loads(capsys.readouterr().out)["committed_windows"] == 0

    data = tmp_path / "sample.dat"
    old = data.read_bytes()
    data.write_bytes(bytes([old[0] ^ 1]) + old[1:])
    assert main(replay) == 1
    assert "replay manifest changed" in capsys.readouterr().err
    with StateStore(database) as store:
        assert store.db.execute("SELECT count(*) FROM windows").fetchone()[0] == 3
        with store.transaction(write=True):
            store.db.execute("DELETE FROM replay_manifests")
    assert main(replay) == 1
    assert "disagrees with a committed window" in capsys.readouterr().err
    with StateStore(database) as store:
        assert store.manifest_checksum(("p", "lead1"), "sample") is None


def test_follow_waits_for_complete_line_and_resumes_by_byte_offset(tmp_path, monkeypatch, capsys):
    path = tmp_path / "stream.jsonl"
    item = {
        "record_id": "test", "record_start": START, "time_basis": "replay",
        "sample_start": 0, "fs": FS, "lead": "II", "unit": "mV", "samples": waveform().tolist(),
    }
    line = json.dumps(item).encode()
    path.write_bytes(line[:25])

    def finish_line(_):
        with path.open("ab") as file:
            file.write(line[25:] + b"\n")

    monkeypatch.setattr("agent.data.time.sleep", finish_line)
    reader = journal_windows(path, patient="p", stream="lead1", follow=True)
    first, cursor = next(reader)
    reader.close()
    assert first.sample_end == WIDTH and cursor == len(line) + 1
    db = tmp_path / "state.sqlite3"
    args = ["--db", str(db), "monitor", "--patient", "p", "--stream", "lead1", str(path)]
    assert main(args) == 0
    with path.open("ab") as file:
        file.write(json.dumps(item | {"sample_start": WIDTH}).encode() + b"\n")
    assert main(args) == 0
    assert [json.loads(line)["committed_windows"] for line in capsys.readouterr().out.splitlines()] == [1, 1]
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute("SELECT cursor FROM checkpoints").fetchone()[0] == path.stat().st_size


def test_state_and_trend_share_overlap_and_availability_cutoffs(tmp_path, monkeypatch):
    analyze = pipeline.analyze
    rates = iter((60, 90, 120))
    def with_rate(item):
        rate = next(rates)
        return analyze(item) | {"heart_rate_bpm": rate, "median_rr_ms": 60000 / rate}

    monkeypatch.setattr(pipeline, "analyze", with_rate)
    profile = MonitoringProfile(stride_seconds=5, short_seconds=15, medium_seconds=15)
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = ProactiveEngine(store, profile)
        for i in range(3):
            engine.ingest(SignalWindow(
                "p", "lead1", "record", START, "replay", i * 625, FS, "II", "mV", "fixture", np.tile(waveform()[:FS], 10),
            ), source="fixture", cursor=(i + 1) * 625)
        since = shift(START, 5)
        cutoff = store.latest(("p", "lead1"))["processed"]
        state = query(store, "state", 20, available_by=cutoff)["result"]["medium_term_state"]
        trend = query(store, "trend", 20, since=since, available_by=cutoff)["result"]
        assert {key: trend[key] for key in state} == state
        assert trend["mean_hr_bpm"] == pytest.approx(90, abs=0.5)
        assert store.summary(("p", "lead1"), since, shift(START, 20))["mean_hr_bpm"] == trend["mean_hr_bpm"]
        earlier = store.latest(("p", "lead1"), shift(START, 15))["processed"]
        assert query(store, "trend", 20, since=since, available_by=earlier)["result"]["window_count"] == 2
        assert query(store, "latest", 20, available_by=earlier)["result"]["end"] == shift(START, 15)


def test_alert_versions_with_independent_status_and_as_of_query(tmp_path, capsys):
    db = tmp_path / "alerts.sqlite3"
    with StateStore(db) as store:
        engine = ProactiveEngine(store, MonitoringProfile())
        for index in (0, 2):
            engine.ingest(window(index, waveform()), source="fixture", cursor=index + 1)
        opened, = query(store, "alerts", 30)["result"]
        assert query(store, "alerts", 20)["result"] is None
        assert opened["status"] == "open" and opened["alert_version"] == 1
    args = ["--db", str(db), "alert-update", "--patient", "p", "--stream", "lead1",
            "--alert-id", opened["alert_id"], "--expected-version", "1", "--actor", "reviewer",
            "--reason", "review started", "acknowledged"]
    assert main(args) == 0
    assert main(args) == 0
    first, repeat = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert first == repeat and first["alert_version"] == 2
    with StateStore(db) as store:
        older, = query(store, "alerts", 30, available_by=opened["available_at"])["result"]
        assert older == opened
        current, = query(store, "alerts", 30)["result"]
        assert current["status"] == "acknowledged"
        state = query(store, "state", 30, state_mode="recorded")["result"]
        assert state["alert_summary"]["active_alert_ids"] == [opened["alert_id"]]
        assert state["alert_summary"]["latest_alert_status"] == "acknowledged"
        assert state["alert_summary"]["unresolved_alert_count"] == 1
        assert state["alert_summary"]["source_event_ids"] == [opened["evidence_refs"][0]["event_id"]]
        assert state["alert_summary"]["alert_refs"] == [
            {"alert_id": opened["alert_id"], "alert_version": 2, "status": "acknowledged"},
        ]
        event, = query(store, "events", 30)["result"]
        assert event["status"] == "recorded" and event["event_version"] == 1
    assert main(["--db", str(db), "event-history", "--patient", "p", "--stream", "lead1",
                 "--event-id", event["event_id"], "--until", shift(START, 30), "--available-by", now()]) == 0
    history = json.loads(capsys.readouterr().out)
    entry, = history["versions"]
    assert entry["provenance"]["source"] == "operational"
    assert "alert" not in entry["payload"]


def test_dialogue_reuses_verified_alert_reference_across_cli_runs(tmp_path, capsys):
    db = tmp_path / "conversation.sqlite3"
    with StateStore(db) as store:
        engine = ProactiveEngine(store, MonitoringProfile())
        for index in (0, 2):
            engine.ingest(window(index, waveform()), source="fixture", cursor=index + 1)
        opened, = query(store, "alerts", 30)["result"]

    scope = ["--patient", "p", "--stream", "lead1"]
    base = ["--db", str(db)]

    def invoke(args):
        assert main(base + args) == 0
        return json.loads(capsys.readouterr().out)

    def ask_cli(question, *options, cutoff=None):
        return invoke(["ask", question, *scope, "--thread-id", "research-session", "--until", shift(START, 30),
                       "--available-by", cutoff or now(), *options])

    assert ask_cli("再看一次", "--follow-up", "same")["stop_reason"] == "conversation_alert_unavailable"
    initial = ask_cli("解释告警", "--alert-id", opened["alert_id"], cutoff=opened["available_at"])
    assert initial["facts"]["alert"]["alert_version"] == 1
    revised = invoke(["alert-update", *scope, "--alert-id", opened["alert_id"], "--expected-version", "1",
                      "--actor", "reviewer", "--reason", "review started", "acknowledged"])
    assert revised["alert_version"] == 2
    same = ask_cli("再解释一次。")
    assert same["facts"]["alert"]["alert_version"] == 1
    assert same["routing"]["source"] == "conversation"
    assert same["knowledge_cutoff"] == initial["knowledge_cutoff"]
    latest = ask_cli("看最新版本", "--follow-up", "latest")
    assert latest["facts"]["alert"]["alert_version"] == 2
    history = invoke(["ask-history", *scope, "--thread-id", "research-session", "--limit", "2"])
    assert [turn["run_id"] for turn in history] == [same["run_id"], latest["run_id"]]
    historical_latest = ask_cli("看看这条告警的最新版本", cutoff=opened["available_at"])
    assert historical_latest["facts"]["alert"]["alert_version"] == 1
    assert main(base + ["ask-history", "--patient", "unknown", "--stream", "lead1",
                        "--thread-id", "research-session"]) == 1
    assert "outside the requested scope" in capsys.readouterr().err

def test_native_benchmark_uses_annotated_beat_grid_and_reports_abstentions(tmp_path):
    fs = FS
    beats = np.arange(fs // 2, 35 * fs, fs)
    time = np.arange(35 * fs)
    signal = np.zeros(35 * fs)
    for peak in beats[:20]:
        signal += np.exp(-0.5 * ((time - peak) / (0.025 * fs)) ** 2)
    signal[20 * fs:] = 0
    wfdb.wrsamp("reference", fs=fs, units=["mV"], sig_name=["I"],
                p_signal=signal[:, None], write_dir=str(tmp_path))
    wfdb.wrann("reference", "qrsc", sample=beats, symbol=["N"] * len(beats), write_dir=str(tmp_path))
    output = tmp_path / "native.json"
    assert native_measurements_main([
        "--record", str(tmp_path / "reference"), "--annotation", "qrsc", "--lead", "I",
        "--beat-symbol", "N", "--tolerance-ms", "100", "--output", str(output),
    ]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["windows"] == 6 and result["reference_beats"] == 30
    assert result["reference_beats_in_abstained_windows"] == 10
    assert result["tp"] == 18 and result["fn"] == 12 and result["fp"] == 0
    assert result["matched_adjacent_rr_error_ms"]["mae"] < 1
    assert result["window_heart_rate_error_bpm"]["mae"] < 1

def test_noise_holter_scores_each_published_lead_and_keeps_short_strips_in_inventory(tmp_path):
    segments = tmp_path / "wfdb_files"
    segments.mkdir()
    roster = tmp_path / "RECORDS"
    roster.write_text("segments/001-001\nsegments/001-002\nsegments/002-001\n", encoding="utf-8")
    waveform = np.tile(np.exp(-0.5 * ((np.arange(200) - 100) / 5) ** 2), 2)
    for identity, label, seconds in (("001-001", "Clean", 20), ("001-002", "N1", 5), ("002-001", "N2", 10)):
        values = np.resize(waveform, seconds * 200)
        if label == "N2":
            values = np.zeros_like(values)
        wfdb.wrsamp(identity, fs=200, units=["mV", "mV"], sig_name=["A", "B"],
                    fmt=["16", "16"], adc_gain=[1000, 1000], baseline=[0, 0],
                    p_signal=np.column_stack([values, np.zeros_like(values)]), write_dir=str(segments),
                    comments=[f"CLASS: {label} | NOISE: fixture | EVENTS: None"])
    report = tmp_path / "noise.json"
    assert noise_holter_main(["--data", str(segments), "--records", str(roster), "--output", str(report)]) == 0
    result = json.loads(report.read_text(encoding="utf-8"))
    classes = result["by_reference_class"]
    assert result["listed_segments"] == 3
    assert classes["Clean"]["lead_windows"] == 6 and classes["Clean"]["raw_rejection_rate"] == 0.5
    clean = result["raw_diagnostics_by_reference_class"]["Clean"]
    assert clean["finite_sample_fraction"] == {"count": 6, "median": 1, "p95": 1}
    assert clean["high_frequency_power_fraction"]["count"] == 3

    assert classes["N1"]["excluded_segments"] == {"shorter_than_window": 1}
    assert classes["N2"]["measurement_rejection_rate"] == 1
    report5 = tmp_path / "noise-5.json"
    assert noise_holter_main(["--data", str(segments), "--records", str(roster), "--output", str(report5),
                             "--window-seconds", "5", "--lead", "A"]) == 0
    assert json.loads(report5.read_text(encoding="utf-8"))["by_reference_class"]["N1"]["lead_windows"] == 1

def test_noise_roster_accounts_for_unpublished_segments_but_requires_checksummed_files(tmp_path):
    records = tmp_path / "RECORDS"
    records.write_text("segments/001-001\nsegments/001-002\n", encoding="utf-8")
    (tmp_path / "001-001.hea").touch()
    sums = tmp_path / "SHA256SUMS.txt"
    sums.write_text("a" * 64 + " wfdb_files/001-001.hea\n", encoding="utf-8")
    paths, missing = record_paths(tmp_path, records, sums)
    assert paths == [tmp_path / "001-001"]
    assert missing == ["001-002"]
    with pytest.raises(ValueError, match="headers are missing"):
        record_paths(tmp_path, records)
    with sums.open("a", encoding="utf-8") as file:
        file.write("a" * 64 + " wfdb_files/001-002.dat\n")
    with pytest.raises(ValueError, match="checksummed Noise Holter records are missing"):
        record_paths(tmp_path, records, sums)
