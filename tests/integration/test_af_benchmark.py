import json

import pytest

from agent.data.assets import sha256
from agent.evaluation.af_benchmark import held_out_report, load_frozen, select_config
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
    assert report["bootstrap"]["intervals"]["event_f1"]["percentile_95"] == [1.0, 1.0]
    with test.open("a", encoding="utf-8") as file:
        file.write("\n")
    with pytest.raises(ValueError, match="checksum"):
        held_out_report(test, frozen)
    freeze.write_text(json.dumps(result | {"iou_threshold": 0.9}), encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        load_frozen(freeze)
