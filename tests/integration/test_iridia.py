from dataclasses import replace
import json

import h5py
import numpy as np
import pytest

from agent import iridia
from agent.cli import main
from agent.data.assets import sha256
from agent.processing.ecgfounder_preprocessing import ECGFounderInputProfile, UPSTREAM_COMMIT
from agent.proactive.event_detector import AFProfile
from agent.proactive.event_pipeline import replay_af
from agent.core import Task, run_task
from agent.iridia_reference import reference_episodes
from agent.proactive import ProactiveEngine
from agent.schema import MonitoringProfile, shift
from agent.state import StateStore

START = "2026-01-01T00:00:00+00:00"
RECORD = "record_001"


def make_record(path, monkeypatch, lengths):
    monkeypatch.setattr(iridia, "PART_SAMPLES", 8000)
    for i, length in enumerate(lengths):
        time = (i * iridia.PART_SAMPLES + np.arange(length)) / iridia.FS
        phase = (time + 0.5) % 1 - 0.5
        values = np.exp(-0.5 * (phase / 0.025) ** 2)
        with h5py.File(path / f"{RECORD}_ecg_{i:02d}.h5", "w") as file:
            file["nested/ecg"] = np.column_stack([values, np.zeros(length)])
            file["not_ecg"] = np.arange(4)
    metadata = path / "metadata.csv"
    metadata.write_text(
        "patient_id,record_id,record_n_files,record_n_samples,record_start_time\n"
        f"anonymous,{RECORD},{len(lengths)},{sum(lengths)},2021-03-02T02:10:00\n", encoding="utf-8",
    )
    return metadata


def test_cross_file_replay_watermark_resume_and_coverage(tmp_path, monkeypatch, capsys):
    metadata = make_record(tmp_path, monkeypatch, [8000, 3500])
    # A malformed label file must not affect waveform replay.
    (tmp_path / f"{RECORD}_ecg_labels.csv").write_text("not parsed by runtime", encoding="utf-8")
    db = tmp_path / "state.sqlite3"
    command = ["--db", str(db), "replay-iridia", "--record", RECORD, "--stream", "v1",
               "--start", START, "--unit", "mV", "--metadata", str(metadata), str(tmp_path)]
    assert main([*command, "--visible-until", "8999"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["committed_windows"] == 1
    assert main([*command, "--visible-until", "9000"]) == 0
    assert json.loads(capsys.readouterr().out)["committed_windows"] == 1
    scope = first["patient_id"], "v1"
    with StateStore(db) as store:
        row = store.latest(scope)
        cross = json.loads(row["body"])
        assert cross["stream_sample_start"] == 7000
        assert cross["required_input_end_sample"] == 9000
        assert [(s["source_file_sample_start"], s["source_file_sample_end"])
                for s in cross["source_spans"]] == [(7000, 8000), (0, 1000)]
        from agent.repositories.source_asset_repository import SourceAssetRepository

        assets = SourceAssetRepository(store).for_record(scope, RECORD)
        assert len(assets) == 2
        assert set(cross["source_asset_ids"]) == {asset["source_asset_id"] for asset in assets}
        assert set(cross["processing_run"]["provenance"]["source_asset_ids"]) == set(cross["source_asset_ids"])
        observed, = cross["processing_run"]["output_observation_ids"]
        assert store.db.execute("SELECT 1 FROM evidence_objects WHERE object_id=?", (observed,)).fetchone()
        assert cross["processing_run"]["status"] == "success"

        assert cross["measurement"]["heart_rate_bpm"] == 60
        first_row = store.latest(scope, shift(START, 40))
        assert first_row["start"] == shift(START, 30)
        assert cross["gap_since"] is None
        with store.transaction(write=True):
            task = Task(*scope, "state", shift(START, 45), available_by=first_row["processed"])
            as_of = run_task(store, task)["result"]
            assert as_of["current_signal_state"]["window_id"] == first_row["id"]
            state = run_task(store, Task(*scope, "state", shift(START, 45)))["result"]
        assert state["data_coverage"]["received_duration_seconds"] == 15
        assert state["data_coverage"]["valid_duration_seconds"] == 15
        assert state["data_coverage"]["total_window_count"] == 2
        assert state["short_term_state"]["contributed_seconds"] == 15
        # The detector excludes peaks at each window edge. Shared RR pairs still count once.
        assert state["short_term_state"]["rr_summary"] == {"valid_interval_count": 13, "median_rr_ms": 1000}
    assert main(command) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["committed_windows"] == 2
    assert result["segment_tails"][0]["tail_remainder_samples"] == 500
    assert main(command) == 0
    assert json.loads(capsys.readouterr().out)["committed_windows"] == 0


def test_gap_and_reference_mapping_across_three_parts(tmp_path, monkeypatch):
    metadata = make_record(tmp_path, monkeypatch, [7500, 8000, 2300])
    record = iridia.manifest(tmp_path, metadata, RECORD)
    windows = list(iridia.windows(record, stream="v1", start=START, lead="I", unit="mV"))
    assert windows[0][0].sample_start == 8000
    assert all(window.sample_start >= 8000 for window, _ in windows)
    assert windows[0][0].preceding_gap == (7500, 8000)
    labels = tmp_path / "labels.csv"
    labels.write_text(
        "start_file_index,start_qrs_index,end_file_index,end_qrs_index,af_duration\n1,7001,3,1001,47.5\n",
        encoding="utf-8",
    )
    episode, = reference_episodes(record, labels, file_index_base=1, qrs_index_base=1,
                                  duration_tolerance_seconds=1)
    assert (episode["stream_sample_start"], episode["stream_sample_end"]) == (7000, 17000)
    assert episode["source_start_qrs_index"] == 7001
    assert episode["spans_unobservable_gap"]
    assert episode["continuity_status"] == "unknown_or_discontinuous"
    assert [s["source_file_index"] for s in episode["source_spans"]] == [0, 1, 2]
    assert episode["computed_af_duration_seconds"] == 50
    assert episode["observed_seconds"] == episode["source_af_duration_seconds"] == 47.5
    assert episode["duration_audit_status"] == "outside_tolerance"
    assert episode["annotation_provenance"]["asset_sha256"] == sha256(labels)
    with pytest.raises(ValueError, match="index outside"):
        list(reference_episodes(record, labels))


def test_overlap_payload_conflict_rolls_back_checkpoint(tmp_path, monkeypatch):
    metadata = make_record(tmp_path, monkeypatch, [8000, 2000])
    record = iridia.manifest(tmp_path, metadata, RECORD)
    first, second, *_ = iridia.windows(record, stream="v1", start=START, lead="I", unit="mV")
    with StateStore(tmp_path / "state.sqlite3") as store:
        engine = ProactiveEngine(store, MonitoringProfile(stride_seconds=5))
        assert engine.ingest(first[0], source="fixture", cursor=first[1])
        with pytest.raises(ValueError, match="conflicting ECG samples"):
            engine.ingest(replace(second[0], samples=np.zeros(2000)), source="fixture", cursor=second[1])
        assert store.checkpoint((record.patient_id, "v1"), "fixture") == first[1]
        assert engine.ingest(second[0], source="fixture", cursor=second[1])
        assert not engine.ingest(second[0], source="fixture", cursor=second[1])


def test_failure_after_window_write_rolls_back_resume_cursor(tmp_path, monkeypatch):
    metadata = make_record(tmp_path, monkeypatch, [8000, 3500])
    record = iridia.manifest(tmp_path, metadata, RECORD)
    source = "fixture"
    scope = record.patient_id, "v1"
    profile = MonitoringProfile(stride_seconds=5)
    path = tmp_path / "state.sqlite3"
    window, cursor = next(iridia.windows(record, stream="v1", start=START, lead="I", unit="mV"))

    def fail(*_):
        raise RuntimeError("injected after writing window and snapshot")

    with StateStore(path) as store:
        engine = ProactiveEngine(store, profile)
        monkeypatch.setattr(engine, "_update_events", fail)
        with pytest.raises(RuntimeError, match="injected"):
            engine.ingest(window, source=source, cursor=cursor)

    with StateStore(path) as store:
        assert store.checkpoint(scope, source) == 0
        assert store.window(window.window_id) is None
        engine = ProactiveEngine(store, profile)
        assert engine.ingest(window, source=source, cursor=cursor)
        assert store.checkpoint(scope, source) == cursor


def test_audited_offsets_allow_crossing_a_short_contiguous_file(tmp_path, monkeypatch):
    metadata = make_record(tmp_path, monkeypatch, [7500, 4000])
    default = iridia.manifest(tmp_path, metadata, RECORD)
    assert default.gaps == [(7500, 8000)]
    audit = tmp_path / "audit.json"
    audit.write_text(json.dumps({
        "dataset_version": "1.0.1", "record_id": RECORD,
        "audit_reference": "synthetic-verified-continuity",
        "parts": [{"source_file_index": p.index, "source_sha256": p.sha256,
                   "stream_sample_start": offset}
                  for p, offset in zip(default.parts, (0, 7500))],
    }), encoding="utf-8")
    audited = iridia.manifest(tmp_path, metadata, RECORD, continuity_audit=audit)
    assert audited.checksum != default.checksum and audited.gaps == []
    window, _ = next(iridia.windows(audited, stream="v1", start=START, lead="I", unit="mV", cursor=7000))
    assert [(s["source_file_sample_start"], s["source_file_sample_end"]) for s in window.source_spans] == [
        (7000, 7500), (0, 1500),
    ]


def test_model_replay_waits_for_raw_guard_and_preserves_native_path(tmp_path, monkeypatch, capsys):
    metadata = make_record(tmp_path, monkeypatch, [8000, 5000])
    artifact = tmp_path / "fixture.torchscript"
    artifact.write_bytes(b"synthetic-backend")
    training = tmp_path / "training.json"
    training.write_text('{"fixture": true}', encoding="utf-8")
    model = tmp_path / "model.json"
    model.write_text(json.dumps({
        "architecture_commit": UPSTREAM_COMMIT, "format": "torchscript",
        "artifact": artifact.name, "artifact_sha256": sha256(artifact),
        "training_manifest": training.name, "training_manifest_sha256": sha256(training),
        "backbone_sha256": "c" * 64, "class_mapping": ["non_AF", "AF"], "output_semantics": "class_logits",
        "preprocessing": {"left_guard_samples": 100, "right_guard_samples": 100},
    }), encoding="utf-8")
    inferred = []

    class FixtureRunner:
        producer = "fixture-ecgfounder"
        producer_version = "v1"
        provenance = {"mode": "synthetic"}

        def __init__(self, manifest, device):
            self.manifest = manifest
            assert device == "cpu"

        def infer(self, data):
            assert data.shape == (1, 1, 5000)
            assert data.dtype == np.float32 and np.isfinite(data).all()
            inferred.append(data.shape)
            if len(inferred) > 1:
                raise RuntimeError("simulated AF model failure")
            return self.manifest.score([[-2, 2]])

    monkeypatch.setattr("agent.streaming.rhythm_replay.ECGFounderRunner", FixtureRunner)
    db = tmp_path / "rhythm.sqlite3"
    command = ["--db", str(db), "replay-iridia", "--record", RECORD, "--stream", "v1",
               "--start", START, "--unit", "mV", "--metadata", str(metadata),
               "--rhythm-model-manifest", str(model), str(tmp_path)]
    assert main([*command, "--visible-until", "9000"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["committed_windows"] == 2 and result["rhythm"]["unavailable"] == 1
    assert result["rhythm"]["awaiting_guard"] and not inferred
    scope = result["patient_id"], "v1"

    assert main([*command, "--visible-until", "9100"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["committed_windows"] == 0 and result["rhythm"]["scored"] == 1
    with StateStore(db) as store:
        observations = [json.loads(row["body"]) for row in store.db.execute(
            "SELECT body FROM rhythm_observations ORDER BY rowid",
        )]
        assert observations[-1]["score"] == 4
        assert observations[-1]["required_input_end_sample"] == 9100
        assert len(observations[-1]["provenance"]["source_spans"]) == 2
        raw = json.loads(store.window(observations[-1]["window_id"])["body"])["measurement"]["raw_quality_assessment"]
        processed = observations[-1]["provenance"]["processed_quality_assessment"]
        assert raw["assessment_stage"] == "raw_signal" and raw["sampling_rate_hz"] == 200
        assert processed["assessment_stage"] == "model_input" and processed["sampling_rate_hz"] == 500
        assert raw["usable_intervals"] == processed["usable_intervals"] == [{"sample_start": 7000, "sample_end": 9000}]
        assert processed["metrics"]["shape"] == [1, 1, 5000]
        assert processed["metrics"]["normalized_std"] == pytest.approx(1)
        trace = observations[-1]["provenance"]["processing_run"]
        assert trace["status"] == "success" and trace["output_observation_ids"] == [observations[-1]["observation_id"]]
        assert trace["quality_assessment_ids"] == [raw["quality_assessment_id"], processed["quality_assessment_id"]]
        assert trace["provenance"]["requested_input_interval"] == [6900, 9100]
        assert trace["started_at"] <= trace["completed_at"] == processed["created_at"]


        profile = AFProfile("model-fixture", "1", 1, 10, 1, 10, 0, mode="score",
                            score_threshold=0, score_semantics="af_logit",
                            producer="fixture-ecgfounder", producer_version="v1")
        before = replay_af(store, scope, profile, until=shift(START, 45))
        assert before["episode_count"] == 0
        after = replay_af(store, scope, profile)
        assert after["episode_count"] == 1 and after["decision_watermark"] == shift(START, 45.5)
        with store.transaction(write=True):
            state = run_task(store, Task(*scope, "state", shift(START, 45.5)))["result"]
        assert state["event_summary"]["af_episode_refs"]
        assert state["current_signal_state"]["end"] == shift(START, 45)

    assert main([*command, "--visible-until", "10100"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["committed_windows"] == 1 and result["rhythm"]["failed"] == 1
    assert main([*command, "--visible-until", "10100"]) == 0
    assert json.loads(capsys.readouterr().out)["rhythm"]["published"] == 0
    with StateStore(db) as store:
        assert json.loads(store.latest(scope)["body"])["measurement"]["heart_rate_bpm"] == 60


def test_benchmark_mask_keeps_waveform_despite_model_abstention(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from agent.data.adapters import iridia_af
    from agent.evaluation.capture_af import benchmark_mask, window_scores

    metadata = make_record(tmp_path, monkeypatch, [8000, 6000])
    part = tmp_path / f"{RECORD}_ecg_01.h5"
    with h5py.File(part, "r+") as handle:
        handle["nested/ecg"][1000:1200, 0] = np.nan
    record = iridia_af.manifest(tmp_path, metadata, RECORD)
    prep = ECGFounderInputProfile(left_guard_samples=100, right_guard_samples=100)

    class Runner:
        manifest = SimpleNamespace(preprocessing=prep)

        def infer_batch(self, inputs):
            assert inputs.shape[1:] == (1, 5000)
            return [0.25] * len(inputs)

    visible = 14000
    with iridia_af.open_waveforms(record) as waveforms:
        mask = benchmark_mask(record, waveforms, visible)
        rows = window_scores(record, waveforms, Runner(), visible, "mV", 2)
        assert benchmark_mask(record, waveforms, visible, since=8400) == [[42, 45], [46, 70]]
        bounded = window_scores(record, waveforms, Runner(), visible, "mV", 2, since=8400)
    assert all(row["sample_start"] >= 8400 for row in bounded)
    assert mask == [[30, 45], [46, 70]]
    assert rows[0]["score"] is None and rows[0]["abstention_reason"] == "unavailable_guard"
    assert any(row["score"] == 0.25 for row in rows)
    assert any(row["raw_quality"] == "unusable" and row["score"] is None for row in rows)
