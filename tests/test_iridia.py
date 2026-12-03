from dataclasses import replace
import json

import h5py
import numpy as np
import pytest

from agent import iridia
from agent.cli import main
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
        "start_file_index,start_qrs_index,end_file_index,end_qrs_index\n0,7000,2,1000\n", encoding="utf-8",
    )
    episode, = reference_episodes(record, labels)
    assert episode["stream_sample_end"] == 17000
    assert episode["spans_unobservable_gap"]
    assert [s["source_file_index"] for s in episode["source_spans"]] == [0, 1, 2]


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
