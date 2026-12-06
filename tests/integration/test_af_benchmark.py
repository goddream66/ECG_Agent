from contextlib import closing
import json
import sqlite3

import pytest

from agent.data.assets import sha256
from agent.evaluation.af_benchmark import compare_aggregation, held_out_report, load_frozen, prediction_record, select_config
from agent.evaluation.capture_checkpoint import CaptureCheckpoint
from agent.evaluation.window_metrics import count_windows, summarize_windows
from agent.schema import encode


def write_capture(path, split, patient, *, protocol=None):
    header = {
        "schema_version": "1.0", "dataset_version": "1.0.1", "split": split,
        "split_id": "fixture-cohort", "split_sha256": "split-hash", "model_sha256": "model-hash",
        "capture_policy": {"visible_seconds": 150},
    }
    if protocol is not None:
        header["protocol_sha256"] = protocol
    record = {
        "patient_id": patient, "record_id": patient + "-right", "split": split,
        "visible_until_sample": 30000, "benchmark_mask": [[0, 150]],
        "references": [{"id": "r", "intervals": [[55, 90]]}],
        "windows": [
            {"segment": 0, "sample_start": start, "raw_quality": "usable",
             "score": 2 if 10000 <= start < 18000 else -2, "required_input_end_sample": start + 2000}
            for start in range(0, 28001, 1000)
        ],
    }
    path.write_text(encode(header) + "\n" + encode(record) + "\n", encoding="utf-8")
    path.with_suffix(path.suffix + ".complete.json").write_text(
        encode({"sha256": sha256(path), "counts": {"records": 1}}), encoding="utf-8",
    )


def test_validation_freeze_rejects_other_protocols_and_overlapping_patients(tmp_path):
    validation = tmp_path / "validation.jsonl"
    test = tmp_path / "test.jsonl"
    freeze = tmp_path / "frozen.json"
    write_capture(validation, "validation", "v1")
    profile = {"activation_cells": 2, "activation_seconds": 10, "termination_cells": 2,
               "termination_seconds": 10, "known_negative_bridge_seconds": 0, "score_threshold": 0}
    result = select_config(validation, [profile, dict(profile, score_threshold=3)], iou_threshold=0.5)
    assert result["selected"]["config"]["score_threshold"] == 0
    freeze.write_text(encode(result), encoding="utf-8")
    frozen = load_frozen(freeze)
    write_capture(test, "test", "v1", protocol=frozen["protocol_sha256"])
    with pytest.raises(ValueError, match="overlaps"):
        held_out_report(test, frozen)
    write_capture(test, "test", "t1", protocol="other-protocol")
    with pytest.raises(ValueError, match="not bound"):
        held_out_report(test, frozen)
    write_capture(test, "test", "t1", protocol=frozen["protocol_sha256"])
    report = held_out_report(test, frozen, bootstrap_iterations=10)
    assert report["tp"] == 1 and report["fp"] == report["fn"] == 0
    assert report["system_coverage"] == 1
    assert report["reference_episode_count"] == report["predicted_episode_count"] == 1
    assert report["window_metrics"]["tp"] == 6
    assert report["window_metrics"]["coverage"] == 1
    assert report["record_metrics"][0]["window_metrics"]["tp"] == 6
    assert report["bootstrap"]["intervals"]["event_f1"]["percentile_95"] == [1.0, 1.0]
    paired = compare_aggregation(test, frozen, bootstrap_iterations=10)["conditions"]
    assert paired["temporal_cell"] == report
    assert paired["window_support"]["window_metrics"] == report["window_metrics"]
    assert paired["window_support"]["test_capture_sha256"] == report["test_capture_sha256"]
    with test.open("a", encoding="utf-8") as file:
        file.write("\n")
    with pytest.raises(ValueError, match="checksum"):
        held_out_report(test, frozen)
    freeze.write_text(json.dumps(result | {"iou_threshold": 0.9}), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        load_frozen(freeze)


def test_window_support_does_not_double_count_overlapping_positive_windows():
    config = {"activation_cells": 2, "activation_seconds": 25, "termination_cells": 2,
              "termination_seconds": 10, "known_negative_bridge_seconds": 0, "score_threshold": 0}
    record = {"patient_id": "p", "record_id": "r", "visible_until_sample": 12000,
              "benchmark_mask": [[0, 60]], "references": [], "windows": [
                  {"sample_start": start, "segment": 0, "raw_quality": "usable",
                   "required_input_end_sample": start + 2000, "score": 2 if 1000 <= start <= 3000 else -2}
                  for start in range(0, 10001, 1000)
              ]}
    assert not prediction_record(record, config, aggregation="window_support")["predictions"]
    expected, = prediction_record(record, config | {"activation_seconds": 20},
                                  aggregation="window_support")["predictions"]
    assert expected["intervals"] == [[5, 25]]


def test_capture_checkpoint_resumes_and_publishes_records_in_split_order(tmp_path, monkeypatch):
    destination = tmp_path / "validation.jsonl"
    header = {"split": "validation"}
    records = ["a", "b"]

    def item(identity):
        return {"record_id": identity, "record_manifest_sha256": identity + "-source", "windows": [0, 1]}

    with closing(CaptureCheckpoint(destination, header, records)) as partial:
        partial.save(item("b"))
        with pytest.raises(ValueError, match="not completed a"):
            partial.finish()
    assert not destination.exists()
    receipt = destination.with_suffix(".jsonl.complete.json")
    assert not receipt.exists()
    with pytest.raises(ValueError, match="different model"):
        CaptureCheckpoint(destination, header | {"model_sha256": "different"}, records)
    with closing(CaptureCheckpoint(destination, header, records)) as resumed:
        assert resumed.contains("b", "b-source")
        assert not resumed.contains("a", "a-source")
        with pytest.raises(ValueError, match="source manifest changed"):
            resumed.contains("b", "different")
        resumed.save(item("a"))
        original_publish = resumed.publish

        def interrupt_after_output(temporary, digest, counts):
            from agent.evaluation.capture_checkpoint import commit_file

            commit_file(temporary, resumed.output)
            raise InterruptedError

        monkeypatch.setattr(resumed, "publish", interrupt_after_output)
        with pytest.raises(InterruptedError):
            resumed.finish()
        rows = [json.loads(line) for line in destination.read_bytes().splitlines()]
        assert rows == [header, item("a"), item("b")]
        assert not receipt.exists()
        monkeypatch.setattr(resumed, "publish", original_publish)
        assert resumed.finish() == {"records": 2, "windows": 4}
        assert json.loads(receipt.read_bytes()) == {
            "sha256": sha256(destination), "counts": {"records": 2, "windows": 4},
        }
        assert resumed.finish() == {"records": 2, "windows": 4}
    with sqlite3.connect(destination.with_suffix(".jsonl.progress.sqlite3")) as db:
        db.execute("UPDATE records SET payload = ? WHERE id = ?", (b"corrupt", "b"))
    with closing(CaptureCheckpoint(destination, header, records)) as resumed:
        with pytest.raises(ValueError, match="checkpoint checksum changed"):
            resumed.contains("b", "b-source")

def test_window_metrics_keep_abstentions_and_exclude_boundary_and_censored_windows():
    record = {
        "benchmark_mask": [[0, 30], [35, 70]],
        "references": [{"intervals": [[5, 20]]}, {"intervals": [[40, 50]], "censored": True}],
        "windows": [
            {"sample_start": start * 200, "score": score, "raw_quality": quality}
            for start, score, quality in [
                (0, 1, "usable"), (5, 1, "usable"), (10, None, "unusable"), (15, 1, "usable"),
                (20, 1, "usable"), (25, 1, "usable"), (35, -1, "usable"), (40, 1, "usable"),
                (50, -1, "usable"), (55, None, "usable"),
            ]
        ],
    }
    stats = summarize_windows(count_windows(record, threshold=0))
    assert stats["input_window_count"] == 10
    assert stats["tp"] == stats["tn"] == stats["fp"] == stats["af_abstained"] == stats["non_af_abstained"] == 1
    assert stats["excluded_outside_mask"] == 1
    assert stats["excluded_reference_boundary_or_censoring"] == 4
    assert stats["coverage"] == 3 / 5
    assert stats["sensitivity_on_scored_windows"] == 1
    assert stats["sensitivity_including_af_abstention"] == 0.5

def test_benchmark_bridges_only_bounded_indeterminate_runs_and_checks_minimum_support():
    record = {
        "record_id": "fixture", "patient_id": "patient", "visible_until_sample": 10000,
        "benchmark_mask": [[0, 50]], "references": [],
        "windows": [
            {"sample_start": i * 1000, "segment": 0, "raw_quality": "usable",
             "score": score, "required_input_end_sample": (i + 2) * 1000}
            for i, score in enumerate((-1, -1, 1, 1, -1, 1, 1, -1, -1))
        ],
    }
    settings = {"activation_cells": 1, "activation_seconds": 5, "termination_cells": 2, "termination_seconds": 10,
                "score_threshold": 0, "known_negative_bridge_seconds": 0, "activation_coverage": 0.5}
    assert len(prediction_record(record, settings)["predictions"]) == 2
    settings["indeterminate_bridge_seconds"] = 5
    assert len(prediction_record(record, settings)["predictions"]) == 2
    settings["indeterminate_bridge_seconds"] = 10
    episode, = prediction_record(record, settings)["predictions"]
    assert episode["intervals"] == [[15, 20], [30, 35]]
    settings["minimum_episode_duration_seconds"] = 11
    assert not prediction_record(record, settings)["predictions"]
