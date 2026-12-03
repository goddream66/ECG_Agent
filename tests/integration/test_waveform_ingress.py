"""Exercise raw delivery order, continuity and transactional restart via the CLI."""

import json

import numpy as np

from agent.cli import main
from agent.data.assets import sha256
from agent.processing.ecgfounder_preprocessing import UPSTREAM_COMMIT, prepare_input
from agent.repositories.af_repository import AFRepository
from agent.repositories.sqlite_state_repository import StateStore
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


def command(db, journal):
    return ["--db", str(db), "monitor-chunks", str(journal), "--record", RECORD, "--start", START,
            "--patient", SCOPE[0], "--stream", SCOPE[1], "--lead-name", "I", "--lead-name", "II",
            "--lead", "II", "--fs", "100", "--unit", "mV"]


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
    append(journal, chunk(800, 1300, "second"))
    assert ingest(db, journal, capsys) == {
        "committed_windows": 0, "released_until_sample": 0, "staged": 1, "duplicate": 0, "conflicts": 0,
    }
    append(journal, chunk(0, 900), chunk(800, 1300, "second"),
           chunk(850, 1050, "ambiguous", correction=0.1), release(1400))
    result = ingest(db, journal, capsys)
    assert (result["staged"], result["duplicate"], result["conflicts"], result["committed_windows"]) == (1, 1, 1, 1)
    first = windows(db)[0]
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
        args = command(db, journal)
        args[args.index("--fs") + 1] = "200"
        args[args.index("--lead") + 1] = "I"
        assert main(args) == 0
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
