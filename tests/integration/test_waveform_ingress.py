"""Exercise raw delivery order, continuity and transactional restart via the CLI."""

from importlib.resources import files
import json

import numpy as np

from agent.cli import main
from agent.data.assets import sha256
from agent.processing.ecgfounder_preprocessing import UPSTREAM_COMMIT, prepare_input
from agent.repositories.af_repository import AFRepository, latest_episodes
from agent.repositories.sqlite_state_repository import StateStore
from agent.schema import shift
from agent.streaming.waveform_ingress import WaveformIngress


SCOPE = ("patient", "live")
RECORD = "record"
START = "2025-01-01T00:00:00Z"


def append(path, *entries):
    with path.open("a", encoding="utf-8") as journal:
        for item in entries:
            print(json.dumps(item), file=journal)


def chunk(left, right, asset="raw", correction=0):
    return {"type": "chunk", "stream_sample_start": left, "source_sample_start": left,
            "source_asset_id": asset, "source_file_name": asset + ".bin",
            "samples": [[sample % 130 / 100, (sample % 70 - 35) / 100 + correction]
                        for sample in range(left, right)]}


def release(end):
    return {"type": "release", "sample_end": end}


def monitoring_end(end):
    return {"type": "end", "sample_end": end}


def command(db, journal, *, record=RECORD, start=START, lead="II", fs=100):
    return ["--db", str(db), "monitor-chunks", str(journal), "--record", record, "--start", start,
            "--patient", SCOPE[0], "--stream", SCOPE[1], "--lead-name", "I", "--lead-name", "II",
            "--lead", lead, "--fs", str(fs), "--unit", "mV"]


def model_fixture(tmp_path):
    artifact, training, manifest = (tmp_path / name for name in ("head.pt", "training.json", "model.json"))
    artifact.write_bytes(b"fixture")
    training.write_text('{"source_waveform_unit":"mV"}', encoding="utf-8")
    manifest.write_text(json.dumps({
        "architecture_commit": UPSTREAM_COMMIT, "format": "torchscript",
        "artifact": artifact.name, "artifact_sha256": sha256(artifact),
        "training_manifest": training.name, "training_manifest_sha256": sha256(training),
        "backbone_sha256": "f" * 64, "class_mapping": ["AF"], "output_semantics": "binary_logit",
        "preprocessing": {"left_guard_samples": 100, "right_guard_samples": 100},
    }), encoding="utf-8")
    return manifest


def status(db, capsys, *options):
    assert main(["--db", str(db), "waveform-status", "--patient", SCOPE[0],
                 "--stream", SCOPE[1], "--record", RECORD, *options]) == 0
    return json.loads(capsys.readouterr().out)


def ingest(db, journal, capsys):
    assert main(command(db, journal)) == 0
    return json.loads(capsys.readouterr().out)


def windows(db):
    with StateStore(db) as store:
        return [json.loads(row[0]) for row in store.db.execute(
            "SELECT body FROM windows WHERE patient=? AND stream=? ORDER BY end", SCOPE)]


def test_waveform_reorders_deduplicates_and_exposes_watermarked_gaps(tmp_path, capsys):
    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    progress = ["--db", str(db), "stream-progress", "--patient", SCOPE[0], "--stream", SCOPE[1], "--record"]
    assert main(progress + ["unknown"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "record_unavailable"
    append(journal, chunk(800, 1300, "second"))
    assert ingest(db, journal, capsys) == {
        "committed_windows": 0, "released_until_sample": 0, "staged": 1, "duplicate": 0, "conflicts": 0,
    }
    assert main(progress + [RECORD]) == 0
    initial = json.loads(capsys.readouterr().out)
    assert initial["record_progress"]["released_until_sample"] == 0
    assert initial["record_progress"]["last_committed_window"] is None
    append(journal, chunk(0, 900), chunk(800, 1300, "second"),
           chunk(850, 1050, "ambiguous", correction=0.1), release(1400))
    result = ingest(db, journal, capsys)
    assert (result["staged"], result["duplicate"], result["conflicts"], result["committed_windows"]) == (1, 1, 1, 1)
    first = windows(db)[0]
    assert main(progress + [RECORD]) == 0
    released = json.loads(capsys.readouterr().out)
    assert released["record_progress"]["released_until_sample"] == 1400
    assert released["record_progress"]["last_committed_window"]["sample_end"] == 1000
    assert released["stream_progress"]["af_workers"] == []
    assert first["lead"] == "II"
    assert [span["stream_sample_end"] for span in first["source_spans"]] == [900, 1000]

    append(journal, chunk(1300, 1400, "late"), chunk(1500, 3000), release(2999))
    assert ingest(db, journal, capsys)["committed_windows"] == 1
    append(journal, release(3000), chunk(1500, 3000), chunk(1550, 1700, "rechunked"),
           chunk(1550, 1700, "rechunked", correction=0.1))
    result = ingest(db, journal, capsys)
    assert (result["committed_windows"], result["duplicate"], result["conflicts"]) == (1, 2, 1)
    committed = windows(db)
    assert [row["sample_start"] for row in committed] == [0, 1500, 2000]
    assert committed[1]["gap_since"] == "2025-01-01T00:00:13.000000+00:00"
    assert committed[1]["gap_end"] == "2025-01-01T00:00:15.000000+00:00"
    assert committed[2]["gap_since"] is None
    assert committed[1]["stream_segment_id"] == committed[2]["stream_segment_id"]
    assert first["stream_segment_id"] != committed[1]["stream_segment_id"]
    report = status(db, capsys)
    assert report["segments"] == [{"sample_start": 0, "sample_end": 1300},
                                  {"sample_start": 1500, "sample_end": 3000}]
    assert [(gap["sample_start"], gap["sample_end"]) for gap in report["gaps"]] == [(1300, 1500)]
    assert report["gaps"][0]["incomplete_grid"] == {
        "first_start": 500, "stop_start": 1500, "step": 500, "width": 1000, "completeness_status": "incomplete",
    }
    assert [row["reason"] for row in report["recent_conflicts"]] == [
        "chunk_identity_conflict", "late_after_release", "overlap_ambiguous",
    ]
    assert status(db, capsys, "--limit", "1")["next_after_sample"] == 1300
    assert status(db, capsys, "--after-sample", "1300")["gaps"] == report["gaps"]
    with StateStore(db) as store:
        row = store.db.execute("SELECT samples FROM waveform_chunks WHERE sample_start=0").fetchone()
        assert np.frombuffer(row["samples"], "<f8").reshape(-1, 2)[35].tolist() == [0.35, 0.0]
        assert store.replay_release(SCOPE, RECORD)["event_time"] == "2025-01-01T00:00:30.000000+00:00"
    assert ingest(db, journal, capsys)["committed_windows"] == 0
    assert windows(db) == committed

    replacement, other_db = tmp_path / "other.jsonl", tmp_path / "other.db"
    append(replacement, chunk(0, 1300), chunk(1500, 3000), release(3000))
    assert ingest(other_db, replacement, capsys)["committed_windows"] == 3
    assert [row["window_id"] for row in windows(other_db)] == [row["window_id"] for row in committed]


def test_waveform_recovers_after_release_commits_before_window_processing(tmp_path, capsys, monkeypatch):
    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    append(journal, chunk(0, 1700), release(1700))
    accept = WaveformIngress._accept

    def stop_after_release(self, *entry):
        outcome = accept(self, *entry)
        if outcome == "release":
            raise OSError("interrupted after release commit")
        return outcome

    with monkeypatch.context() as patch:
        patch.setattr(WaveformIngress, "_accept", stop_after_release)
        assert main(command(db, journal)) == 1
    assert "interrupted after release commit" in capsys.readouterr().err
    assert windows(db) == []
    assert ingest(db, journal, capsys)["committed_windows"] == 2
    assert ingest(db, journal, capsys)["committed_windows"] == 0

    old = tmp_path / "moved.jsonl"
    journal.rename(old)
    append(journal, chunk(0, 1700), release(1700))
    assert main(command(db, journal)) == 1
    assert "waveform journal, acquisition format or grid changed" in capsys.readouterr().err
    assert len(windows(db)) == 2


def test_waveform_follow_waits_for_complete_release_line(tmp_path, capsys, monkeypatch):
    from agent.data.adapters import journal as adapter

    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    append(journal, chunk(0, 1000))
    with journal.open("ab") as output:
        output.write(b'{"type":"release","sample_end":1000}')
    sleeps = 0

    def wait_for_writer(_):
        nonlocal sleeps
        sleeps += 1
        if sleeps == 1:
            assert not windows(db)
            with journal.open("ab") as output:
                output.write(b"\n")
        else:
            raise KeyboardInterrupt()

    monkeypatch.setattr(adapter.time, "sleep", wait_for_writer)
    assert main([*command(db, journal), "--follow"]) == 130
    result = json.loads(capsys.readouterr().out)
    assert result["end"] == "2025-01-01T00:00:10.000000+00:00"
    assert ingest(db, journal, capsys)["committed_windows"] == 0


def test_waveform_rejects_invalid_payload_without_advancing_offset(tmp_path, capsys):
    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    append(journal, chunk(0, 1000) | {"checksum": "incorrect"}, release(1000))
    for _ in range(2):
        assert main(command(db, journal)) == 1
        assert "at byte 0: waveform checksum does not match the payload" in capsys.readouterr().err
    assert status(db, capsys)["released_until_sample"] == 0


def test_waveform_rhythm_waits_for_guards_and_restarts_between_inference_and_commit(tmp_path, capsys, monkeypatch):
    from agent.streaming import waveform_rhythm

    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    manifest = model_fixture(tmp_path)
    inferred = []
    expected = np.array(chunk(900, 3100)["samples"])[:, 0]

    class FixtureRunner:
        producer = "fixture-founder"
        producer_version = "v1"
        provenance = {"fixture": True}

        def __init__(self, manifest, device):
            assert device == "cuda"
            self.manifest = manifest

        def infer(self, data):
            if len(inferred) < 2:
                np.testing.assert_array_equal(data, prepare_input(expected, self.manifest.preprocessing))
            inferred.append(data.shape)
            return 3.0

    def release_samples(*entries):
        append(journal, *entries)
        assert main(command(db, journal, fs=200, lead="I")) == 0
        return json.loads(capsys.readouterr().out)

    rhythm_command = ["--db", str(db), "waveform-rhythm", "--patient", SCOPE[0], "--stream", SCOPE[1],
                      "--record", RECORD, "--model-manifest", str(manifest)]

    def rhythm_report():
        assert main(rhythm_command) == 0
        return json.loads(capsys.readouterr().out)

    def observations():
        with StateStore(db) as store:
            return [json.loads(row[0]) for row in store.db.execute(
                "SELECT body FROM rhythm_observations ORDER BY rowid")]

    monkeypatch.setattr(waveform_rhythm, "ECGFounderRunner", FixtureRunner)
    assert release_samples(chunk(0, 3000), release(3000), chunk(3000, 4000, "second"))["committed_windows"] == 2
    report = rhythm_report()
    assert report["awaiting_guard"] and report["unavailable"] == 1 and not inferred
    assert observations()[0]["provenance"]["reason"] == "left_guard_crosses_segment"

    assert release_samples(release(3100))["committed_windows"] == 0
    write_observation = waveform_rhythm.import_observation

    def fail_to_commit(*args):
        write_observation(*args)
        raise RuntimeError("stopped before rhythm transaction commit")

    with monkeypatch.context() as patch:
        patch.setattr(waveform_rhythm, "import_observation", fail_to_commit)
        assert main(rhythm_command) == 1
    assert "stopped before rhythm transaction commit" in capsys.readouterr().err
    assert len(observations()) == 1
    report = rhythm_report()
    assert report["scored"] == 1 and report["published"] == 1
    assert inferred == [(1, 1, 5000)] * 2
    positive = observations()[1]
    assert positive["producer"] == "fixture-founder:waveform-journal"
    assert positive["required_input_end_sample"] == 3100
    provenance = positive["provenance"]
    assert provenance["window_sample_interval"] == [1000, 3000]
    assert provenance["requested_sample_interval"] == [900, 3100]
    assert [span["source_asset_id"] for span in provenance["source_spans"]] == ["raw", "second"]
    assert provenance["processing_run"]["provenance"]["source_binding_sha256"] == provenance["source_binding_sha256"]
    assert rhythm_report()["published"] == 0

    assert release_samples(release(4000))["committed_windows"] == 1
    assert rhythm_report()["awaiting_guard"]
    assert release_samples(release(4200), chunk(4200, 7200, "third"), release(7200))["committed_windows"] == 1
    report = rhythm_report()
    assert (report["unavailable"], report["scored"], report["awaiting_guard"]) == (1, 1, False)
    right_gap = observations()[2]
    assert right_gap["provenance"]["reason"] == "right_guard_crosses_gap"
    assert right_gap["required_input_end_sample"] == 4001
    with StateStore(db) as store:
        repository = AFRepository(store)
        assert not repository.effective_rhythm(right_gap["window_id"], "2025-01-01T00:00:20.000000+00:00")
        eligible = repository.effective_rhythm(right_gap["window_id"], "2025-01-01T00:00:20.005000+00:00")
        assert eligible[0]["observation_id"] == right_gap["observation_id"]
    assert len(inferred) == 3
    assert rhythm_report()["published"] == 0


def test_waveform_end_resumes_native_processing_and_accounts_for_incomplete_tail(tmp_path, capsys, monkeypatch):
    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    append(journal, chunk(0, 1700))
    assert ingest(db, journal, capsys)["committed_windows"] == 0
    with StateStore(db) as store, store.transaction(write=True):
        for table in ("simulated_alert_receipts", "alert_delivery_attempts", "alert_delivery_outbox"):
            store.db.execute(f"DROP TABLE {table}")
        store.db.execute("DROP INDEX agent_tasks_review_queue")
        store.db.execute("DROP TABLE agent_task_review_versions")
        store.db.execute("DROP TABLE waveform_delivery_interruptions")
        store.db.execute("DROP TABLE waveform_watches")
        store.db.execute("DROP INDEX waveform_chunk_receipts")
        store.db.execute("DROP TABLE waveform_rhythm_ends")
        store.db.execute("DROP TABLE waveform_monitoring_ends")
        store.db.execute("DELETE FROM schema_migrations WHERE version>=15")
        store.db.execute("UPDATE state_repository_schema SET version=14")
        store.db.execute("PRAGMA user_version=14")

    append(journal, monitoring_end(1699))
    assert main(command(db, journal)) == 1
    assert "monitoring end precedes staged waveform samples" in capsys.readouterr().err
    assert status(db, capsys)["monitoring_end"] is None

    # This run has only committed the chunk, so an invalid end is still at the
    # first uncommitted byte. Use a separate valid journal to test interruption.
    journal, db = tmp_path / "terminal.jsonl", tmp_path / "terminal.db"
    append(journal, chunk(0, 1700), monitoring_end(1800))
    accept = WaveformIngress._accept

    def stop_after_end(self, *entry):
        outcome = accept(self, *entry)
        if outcome == "end":
            raise OSError("interrupted after committing the monitoring end")
        return outcome

    with monkeypatch.context() as patch:
        patch.setattr(WaveformIngress, "_accept", stop_after_end)
        assert main(command(db, journal)) == 1
    assert "after committing the monitoring end" in capsys.readouterr().err
    assert windows(db) == []
    assert status(db, capsys)["monitoring_end"]["ready_at"] is None

    # Following a journal that has ended drains remaining work and returns.
    assert main([*command(db, journal), "--follow"]) == 0
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert reports[-1]["committed_windows"] == 2
    assert reports[-1]["monitoring_end"] == "2025-01-01T00:00:18.000000+00:00"
    report = status(db, capsys)
    assert report["tails"] == [{"sample_start": 1500, "sample_end": 1700, "tail_remainder_samples": 200,
                                "tail_disposition": "recorded_not_analyzed"}]
    assert [(gap["sample_start"], gap["sample_end"]) for gap in report["gaps"]] == [(1700, 1800)]
    with StateStore(db) as store:
        assert store.replay_release(SCOPE, RECORD)["event_time"] == "2025-01-01T00:00:17.000000+00:00"
        assert store.observation_horizon(SCOPE, RECORD)["event_time"] == reports[-1]["monitoring_end"]
        state = json.loads(store.db.execute("SELECT body FROM state_snapshots ORDER BY version DESC LIMIT 1").fetchone()[0])
        assert state["as_of_event_time"] == reports[-1]["monitoring_end"]
    append(journal, monitoring_end(1800))
    assert ingest(db, journal, capsys)["committed_windows"] == 0
    append(journal, chunk(1800, 2800))
    assert main(command(db, journal)) == 1
    assert "monitoring context has ended" in capsys.readouterr().err
    assert len(windows(db)) == 2


def test_af_worker_censors_at_declared_monitoring_end_after_rhythm_receipt(tmp_path, capsys, monkeypatch):
    from agent.streaming import waveform_rhythm

    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    manifest = model_fixture(tmp_path)
    calls = []

    class FixtureRunner:
        producer = "terminal-fixture"
        producer_version = "v1"
        provenance = {"fixture": True}

        def __init__(self, manifest, device):
            assert device == "cuda"
            self.manifest = manifest

        def infer(self, data):
            calls.append(data.shape)
            return 3.0

    monkeypatch.setattr(waveform_rhythm, "ECGFounderRunner", FixtureRunner)
    scope_options = ("--patient", SCOPE[0], "--stream", SCOPE[1])
    args = command(db, journal, fs=200, lead="I")
    scorer = ("waveform-rhythm", *scope_options, "--record", RECORD, "--model-manifest", str(manifest))
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({
        "profile_id": "fixture", "version": "1", "activation_windows": 1, "activation_seconds": 10,
        "termination_windows": 1, "termination_seconds": 10, "stability_seconds": 0,
        "mode": "score", "score_threshold": 0, "score_semantics": "af_logit",
        "producer": "terminal-fixture:waveform-journal", "producer_version": "v1",
    }), encoding="utf-8")

    def call(*options):
        assert main(["--db", str(db), *options]) == 0
        return json.loads(capsys.readouterr().out)

    def episodes():
        with StateStore(db) as store:
            return latest_episodes(store, SCOPE, "2025-01-02T00:00:00.000000+00:00", "~")

    append(journal, chunk(0, 3100), release(3100))
    assert main(args) == 0
    capsys.readouterr()
    call("af-subscribe", *scope_options, "--profile", str(profile))
    assert call(*scorer)["scored"] == 1
    call("af-worker", *scope_options)
    assert episodes()[0]["status"] == "active"
    append(journal, chunk(3100, 4050), monitoring_end(4050))
    assert main(args) == 0
    capsys.readouterr()
    call("af-worker", *scope_options)
    assert not call("af-jobs", *scope_options)["jobs"][0]["complete"]
    assert main(["--db", str(db), "af-replay", *scope_options, "--profile", str(profile), "--complete"]) == 1
    assert "required rhythm receipts" in capsys.readouterr().err

    result = call(*scorer, "--follow")
    assert result["monitoring_complete"] and result["unavailable"] == 1 and not result["awaiting_guard"]
    assert calls == [(1, 1, 5000)]
    with StateStore(db) as store:
        tail = json.loads(store.db.execute("SELECT body FROM rhythm_observations ORDER BY rowid DESC LIMIT 1").fetchone()[0])
        assert tail["provenance"]["reason"] == "right_guard_crosses_monitoring_end"
        assert tail["required_input_end_sample"] == 4050
    call("af-worker", *scope_options)
    assert call("af-jobs", *scope_options)["jobs"][0]["complete"]
    episode, = episodes()
    assert episode["status"] == "censored" and episode["right_censored"]
    assert episode["monitoring_end"] == "2025-01-01T00:00:20.250000+00:00"
    assert episode["end"] == "2025-01-01T00:00:15.000000+00:00"
    assert episode["termination_boundary"] is None
    with StateStore(db) as store:
        before_end, = latest_episodes(store, SCOPE, "2025-01-01T00:00:19.000000+00:00", "~")
        assert before_end["status"] == "active"
    assert call(*scorer)["published"] == 0
    assert call("af-worker", *scope_options)["aggregation_steps"] == 0


def test_waveform_end_waits_for_released_windows_in_an_earlier_record(tmp_path, capsys, monkeypatch):
    earlier, later, db = tmp_path / "first.jsonl", tmp_path / "second.jsonl", tmp_path / "state.db"
    append(earlier, chunk(0, 1700), release(1000))
    assert ingest(db, earlier, capsys)["committed_windows"] == 1
    append(later, chunk(0, 1500, "later"), monitoring_end(1500))
    close = command(db, later, record="next", start="2025-01-01T00:00:30Z")
    assert main(close) == 1
    assert "earlier records" in capsys.readouterr().err

    append(earlier, release(1700))
    accept = WaveformIngress._accept

    def stop_after_release(self, *entry):
        outcome = accept(self, *entry)
        if outcome == "release":
            raise OSError("interrupted before draining prior record")
        return outcome

    with monkeypatch.context() as patch:
        patch.setattr(WaveformIngress, "_accept", stop_after_release)
        assert main(command(db, earlier)) == 1
    capsys.readouterr()
    assert main(close) == 1
    assert "earlier records" in capsys.readouterr().err
    assert ingest(db, earlier, capsys)["committed_windows"] == 1
    assert main(close) == 0
    final = json.loads(capsys.readouterr().out)
    assert final["committed_windows"] == 2
    assert final["monitoring_end"] == "2025-01-01T00:00:45.000000+00:00"


def test_acquisition_watch_records_recovery_without_changing_sample_time(tmp_path, capsys, monkeypatch):
    clock = "2025-02-01T00:00:00.000000+00:00"
    for module in (
        "agent.streaming.waveform_ingress", "agent.streaming.waveform_delivery",
        "agent.repositories.waveform_delivery_repository", "agent.ingestion.service",
        "agent.trackers.health_state_tracker", "agent.repositories.projection_repository",
        "agent.repositories.monitoring_end_repository",
    ):
        monkeypatch.setattr(f"{module}.now", lambda: clock)

    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    append(journal, chunk(0, 1000), release(1000))
    assert main([*command(db, journal), "--idle-timeout-seconds", "10"]) == 0
    capsys.readouterr()
    sample_end = "2025-01-01T00:00:10.000000+00:00"
    at_start = clock

    def check():
        assert main(["--db", str(db), "waveform-watch", "--patient", SCOPE[0], "--stream", SCOPE[1],
                     "--record", RECORD]) == 0
        return json.loads(capsys.readouterr().out)

    def state(available_by):
        assert main(["--db", str(db), "query", "--patient", SCOPE[0], "--stream", SCOPE[1], "state",
                     "--until", sample_end, "--available-by", available_by]) == 0
        return json.loads(capsys.readouterr().out)["result"]

    assert check()["status"] == "receiving"
    clock = shift(at_start, 9)
    assert check()["status"] == "receiving"
    clock = shift(at_start, 11)
    assert status(db, capsys)["waveform_delivery"]["status"] == "timeout_not_evaluated"
    interrupted = check()
    assert interrupted["status"] == "interrupted"
    assert interrupted["deadline_at"] == shift(at_start, 10)
    first_id = interrupted["interruption_id"]
    assert check()["interruption_id"] == first_id
    report = status(db, capsys)
    assert report["gaps"] == [] and report["released_until_sample"] == 1000
    assert len(report["recent_delivery_interruptions"]) == 1
    assert report["recent_delivery_interruptions"][0]["detected_at"] == clock
    assert state(clock)["current_signal_state"]["waveform_delivery"]["status"] == "interrupted"

    clock = shift(at_start, 12)
    append(journal, chunk(0, 1000), release(1000))
    assert ingest(db, journal, capsys)["duplicate"] == 1
    assert check()["interruption_id"] == first_id

    clock = shift(at_start, 13)
    append(journal, chunk(1000, 1200))
    assert ingest(db, journal, capsys)["committed_windows"] == 0
    assert check()["status"] == "receiving"
    restored = state(clock)
    assert restored["current_signal_state"]["waveform_delivery"]["status"] == "receiving"
    assert restored["as_of_event_time"] == sample_end
    assert state(shift(at_start, 12))["current_signal_state"]["waveform_delivery"]["status"] == "interrupted"
    with StateStore(db) as store:
        assert store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
        latest = json.loads(store.db.execute("SELECT body FROM state_snapshots ORDER BY version DESC LIMIT 1").fetchone()[0])
        assert latest["current_signal_state"]["waveform_delivery"]["status"] == "receiving"

    clock = shift(at_start, 23)
    second = check()
    assert second["status"] == "interrupted" and second["interruption_id"] != first_id
    clock = shift(at_start, 25)
    append(journal, monitoring_end(1200))
    assert ingest(db, journal, capsys)["monitoring_end"] == "2025-01-01T00:00:12.000000+00:00"
    assert check()["status"] == "monitoring_ended"
    history = status(db, capsys)["recent_delivery_interruptions"]
    assert [row["resolution"] for row in history] == ["monitoring_ended", "waveform_received"]
    assert history[0]["resumed_chunk_id"] is None and history[1]["resumed_chunk_id"]
    assert history[1]["last_chunk_received_at"] == at_start


def test_follow_checks_timeout_while_waiting_for_a_first_complete_line(tmp_path, capsys, monkeypatch):
    from agent.data.adapters import journal as adapter
    from agent.streaming import waveform_delivery

    clock = "2025-02-01T00:00:00.000000+00:00"
    monkeypatch.setattr(waveform_delivery, "now", lambda: clock)
    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    journal.write_text('{"type":"chunk"', encoding="utf-8")
    calls = 0

    def wait(_):
        nonlocal clock, calls
        calls += 1
        if calls == 1:
            clock = shift(clock, 3)
        else:
            raise KeyboardInterrupt()

    monkeypatch.setattr(adapter.time, "sleep", wait)
    assert main([*command(db, journal), "--follow", "--idle-timeout-seconds", "2"]) == 130
    message = json.loads(capsys.readouterr().out)
    assert message["delivery_status"] == "interrupted" and message["last_chunk_id"] is None
    assert message["detected_at"] > message["deadline_at"]
    assert windows(db) == []


def test_recorded_replay_cannot_enable_the_wall_clock_watch(tmp_path, capsys):
    journal, db = tmp_path / "replay.jsonl", tmp_path / "state.db"
    journal.touch()
    assert main([*command(db, journal), "--time-basis", "replay", "--idle-timeout-seconds", "10"]) == 1
    assert "requires acquisition time basis" in capsys.readouterr().err
    with StateStore(db) as store:
        assert store.db.execute("SELECT COUNT(*) FROM waveform_watches").fetchone()[0] == 0


def test_opt_in_delivery_rule_deduplicates_and_pins_wall_clock_review(tmp_path, capsys, monkeypatch):
    started = "2025-02-01T00:00:00.000000+00:00"
    clock = started
    for module in (
        "agent.streaming.waveform_ingress", "agent.streaming.waveform_delivery",
        "agent.repositories.waveform_delivery_repository", "agent.proactive.rule_engine",
    ):
        monkeypatch.setattr(f"{module}.now", lambda: clock)

    journal, db = tmp_path / "live.jsonl", tmp_path / "state.db"
    journal.touch()
    assert main([*command(db, journal), "--idle-timeout-seconds", "10"]) == 0
    capsys.readouterr()
    scope = ("--patient", SCOPE[0], "--stream", SCOPE[1])
    watcher = ("waveform-watch", *scope, "--record", RECORD)
    profile = str(files("agent.proactive.rules").joinpath("waveform_delivery_review_v1.json"))

    def call(*args, patient_scope=scope):
        assert main(["--db", str(db), *args, *patient_scope]) == 0
        return json.loads(capsys.readouterr().out)

    def watch(*args):
        assert main(["--db", str(db), *watcher, *args]) == 0
        return json.loads(capsys.readouterr().out)

    clock = shift(started, 11)
    interrupted = watch()
    assert interrupted["status"] == "interrupted" and interrupted["last_new_chunk_at"] is None
    assert call("rule-replay")["proposals_created"] == 0
    matched = watch("--rule-profile", profile)
    assert matched["rules"]["proposals_created"] == 1
    assert watch("--rule-profile", profile)["rules"]["inputs_processed"] == 0
    assert call("rule-replay", "--rule-profile", profile, patient_scope=("--patient", "other", "--stream", SCOPE[1]))[
        "proposals_created"
    ] == 0

    clock = shift(started, 12)
    append(journal, chunk(0, 200))
    assert ingest(db, journal, capsys)["committed_windows"] == 0
    assert watch()["status"] == "receiving"
    accepted, = call("run-proposals")["tasks"]
    assert accepted["status"] == "evidence_available"
    assert call("run-proposals")["processed"] == 0
    review = call("review-submit", "--task-id", accepted["task_id"], "--expected-revision", "0",
                  "--reviewer", "reviewer", "--reviewer-role", "data_quality", "--decision", "supported")
    assert review["resolution_status"] == "reviewed" and review["reviewed_event_id"] is None
    assert review["reviewed_evidence"]["delivery_interruption_id"] == interrupted["interruption_id"]
    assert review["reviewed_evidence"]["delivery_record_id"] == RECORD

    with StateStore(db) as store:
        rows = [json.loads(row["body"]) for row in store.db.execute("SELECT body FROM rule_evaluations")]
        evaluation, = rows
        assert evaluation["event_time_cutoff"] is None
        assert evaluation["time_basis"] == "availability"
        assert evaluation["evidence_refs"]["episode"] is None
        assert evaluation["evidence_refs"]["delivery_interruption"]["id"] == interrupted["interruption_id"]

        run = json.loads(store.db.execute("SELECT body FROM runs WHERE id=?", (accepted["run_id"],)).fetchone()[0])
        assert run["result"]["status"] == "interrupted" and run["result"]["resolved_at"] is None
        assert run["result"]["record_id"] == RECORD and run["result"]["time_basis"] == "availability"
        assert run["completion"]["human_review_required"]
        assert run["completion"]["requirements"] == [{
            "step_id": "delivery", "tool_name": "get_waveform_delivery_evidence",
            "evidence_type": "waveform_delivery_interruption", "status": "verified",
        }]
        assert store.db.execute("SELECT COUNT(*) FROM windows").fetchone()[0] == 0
        assert store.db.execute("SELECT COUNT(*) FROM af_episode_versions").fetchone()[0] == 0

    clock = shift(started, 22)
    assert watch()["status"] == "interrupted"
    clock = shift(started, 23)
    append(journal, chunk(200, 400))
    assert ingest(db, journal, capsys)["committed_windows"] == 0
    delayed = watch("--rule-profile", profile)
    assert (delayed["rules"]["evaluations_written"], delayed["rules"]["proposals_created"]) == (1, 0)
    assert call("run-proposals")["processed"] == 0


def test_delivery_rule_rejects_alert_action_and_wrong_review_intent():
    import pytest

    from agent.proactive.rules.profile import RuleDefinition

    condition = {"field": "delivery.status", "operator": "eq", "value": "interrupted"}
    with pytest.raises(ValueError, match="requires event evidence"):
        RuleDefinition("invalid", "1", True, condition, action="raise_internal_alert",
                       task_intent="investigate_data_gap", source_type="waveform_delivery")
    with pytest.raises(ValueError, match="waveform delivery source"):
        RuleDefinition("invalid", "1", True, condition, action="create_agent_task",
                       task_intent="investigate_waveform_delivery", source_type="operational_event")
