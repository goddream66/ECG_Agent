import csv
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from agent.data.adapters import iridia_af as iridia
from agent.data.assets import sha256
from agent.data.iridia_preprocessed import open_preprocessed
from agent.evaluation import af_latency, af_monitoring, capture_af, guard_audit, prepare_iridia
from agent.evaluation.af_benchmark import select_config
from agent.evaluation.patient_split import main as split_main
from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
from agent.schema import encode
from agent.training import train_af_head


def test_training_exports_replay_artifact_and_does_not_read_test_waveform(tmp_path, monkeypatch, capsys):
    torch = pytest.importorskip("torch")
    metadata = tmp_path / "metadata.csv"
    fields = "patient_id,record_id,record_n_files,record_n_samples,record_start_time\n"
    metadata.write_text(fields + "".join(f"patient-{i},r{i},1,24000,2021-01-02T00:00:00\n" for i in range(3)),
                        encoding="utf-8")
    for i in range(3):
        directory = tmp_path / f"r{i}"
        directory.mkdir()
        time = np.arange(24000) / 200
        signal = np.sin(time * 2 * np.pi * np.where((time >= 50) & (time < 90), 7, 2))
        with h5py.File(directory / f"r{i}_ecg_00.h5", "w") as file:
            file["ecg"] = np.column_stack([signal, signal])
        (directory / f"r{i}_ecg_labels.csv").write_text(
            "start_file_index,start_qrs_index,end_file_index,end_qrs_index,af_duration\n0,10000,0,18000,40\n",
            encoding="utf-8",
        )

    split = tmp_path / "split_manifest.csv"
    split_main(["--metadata", str(metadata), "--records", str(tmp_path), "--output", str(split),
                "--version", "fixture-v1", "--seed", "3", "--fractions", "1/3", "1/3", "1/3"])
    with split.open(newline="", encoding="utf-8") as file:
        assignments = {row["split"]: row["record_id"] for row in csv.DictReader(file)}
    held_out = assignments["test"]
    (tmp_path / held_out / f"{held_out}_ecg_00.h5").unlink()

    class FeatureFixture(torch.nn.Module):
        def forward(self, value):
            curvature = value[:, :, 1:] - value[:, :, :-1]
            return curvature.square().mean(dim=2)

    monkeypatch.setattr(train_af_head, "load_backbone",
                        lambda *_: (FeatureFixture(), 1, {"weights_sha256": "1" * 64}))
    output = tmp_path / "training"
    argv = ["--metadata", str(metadata), "--records", str(tmp_path), "--split-manifest", str(split),
            "--upstream-source", str(tmp_path), "--backbone", str(tmp_path / "fixture.pt"),
            "--output", str(output), "--unit", "mV", "--left-guard-samples", "100", "--right-guard-samples", "100",
            "--seed", "3", "--per-class", "4", "--annotation-tolerance-seconds", "1",
            "--label-margin-samples", "200", "--l2", "0.01"]
    assert train_af_head.main(argv) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["validation"]["window_f1"] == 1.0
    manifest = ECGFounderModelManifest.load(output / "model_manifest.json")
    assert manifest.source_waveform_unit == "mV"
    assert manifest.training_manifest_sha256 == sha256(output / "training_manifest.json")
    assert np.isfinite(ECGFounderRunner(manifest).infer(np.zeros((1, 1, 5000), dtype=np.float32)))
    rows = [json.loads(line) for line in (output / "training_examples.jsonl").read_text().splitlines()]
    assert {row["split"] for row in rows} == {"train", "validation"}
    assert held_out not in {row["record_id"] for row in rows}
    assert Path(report["model_manifest"]).is_file()

    prepared = tmp_path / "preprocessed"
    assert prepare_iridia.main([
        "--metadata", str(metadata), "--records", str(tmp_path), "--model-manifest", str(output / "model_manifest.json"),
        "--record", assignments["validation"], "--output", str(prepared),
    ]) == 0
    prepared_result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert prepared_result["windows"] == 17 and prepared_result["prepared_inputs"] == 15
    record_id = assignments["validation"]
    record = iridia.manifest(tmp_path / record_id, metadata, record_id)
    with open_preprocessed(prepared, record, manifest) as cache:
        row, tensor = cache.window(7000, visible=9099)
        assert row["abstention_reason"] == "unavailable_guard" and tensor is None
        _, tensor = cache.window(7000, visible=9100)
        assert tensor.shape == (1, 5000)
    capture = tmp_path / "validation.jsonl"
    command = [
        "--metadata", str(metadata), "--records", str(tmp_path), "--split-manifest", str(split),
        "--model-manifest", str(output / "model_manifest.json"), "--output", str(capture),
        "--split", "validation", "--batch-size", "4", "--inference-threads", "1",
        "--annotation-tolerance-seconds", "1",
    ]
    assert capture_af.main([*command, "--workers", "2"]) == 0
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result["records"] == 1 and result["windows"] == 17
    digest = sha256(capture)
    cached_capture = tmp_path / "cached.jsonl"
    cached_command = list(command)
    cached_command[cached_command.index(str(capture))] = str(cached_capture)
    cached_command += ["--preprocessed", str(prepared)]
    assert capture_af.main(cached_command) == 0
    assert cached_capture.read_bytes().splitlines()[1:] == capture.read_bytes().splitlines()[1:]

    def unexpected_capture(*_):
        pytest.fail("resume recalculated a complete record")

    monkeypatch.setattr(capture_af, "capture_record", unexpected_capture)
    assert capture_af.main(command) == 0
    assert sha256(capture) == digest

    settings = {
        "activation_cells": 2, "activation_seconds": 10, "termination_cells": 2, "termination_seconds": 10,
        "known_negative_bridge_seconds": 0, "score_threshold": report["validation"]["threshold"],
    }
    frozen = tmp_path / "frozen.json"
    frozen.write_text(encode(select_config(cached_capture, [settings], 0.5)), encoding="utf-8")
    timing = tmp_path / "latency"
    assert af_latency.main([
        "--metadata", str(metadata), "--records", str(tmp_path), "--split-manifest", str(split),
        "--model-manifest", str(output / "model_manifest.json"), "--frozen", str(frozen),
        "--output", str(timing), "--split", "validation", "--record", assignments["validation"],
        "--preprocessed", str(prepared), "--monitoring-workflow",
    ]) == 0
    result = json.loads((timing / "report.json").read_text())
    assert result["processing_temporal_mode"] == "bounded_lookahead"
    assert not result["preprocessing_in_timed_path"]
    assert result["scored_windows"] == 15
    trace = [json.loads(line) for line in (timing / "timing.jsonl").read_text().splitlines()]
    observations = [row for row in trace if row["type"] == "rhythm_observation" and row["scored"]]
    assert all(row["released_until_sample"] == row["required_input_end_sample"] for row in observations)
    assert all(row["required_input_end_replay_seconds"] < row["evidence_available_replay_seconds"]
               for row in observations)
    metrics = result["monitoring_workflow"]
    assert metrics["reference_coverage_by_stage"] == {"detection": 1, "confirmation": 1, "alert": 1}
    assert metrics["alert_outcomes"] == {"in_reference_af": 1, "unmatched": 0, "unknown_reference": 0}
    assert metrics["report_outcomes"] == {"linked": 1, "evidence_available": 1, "needs_review": 0, "missing": 0}
    outcome, = metrics["reference_outcomes"]
    assert 0 < outcome["detection_latency_seconds"] < outcome["confirmation_latency_seconds"]
    assert outcome["confirmation_latency_seconds"] < outcome["alert_latency_seconds"]
    assert metrics["alert_to_report_completion_replay_seconds"]["median"] > 0
    assert any(row["type"] == "evidence_report" and row["run_id"] == outcome["report"]["run_id"] for row in trace)
    evidence_file = timing / "evidence-reports.jsonl"
    assert sha256(evidence_file) == metrics["evidence_reports_sha256"]
    exported, = [json.loads(line) for line in evidence_file.read_text(encoding="utf-8").splitlines()]
    assert exported["alert_id"] == outcome["alert"]["alert_id"]
    assert exported["event_version"] == exported["report"]["task"]["event_version"]
    assert exported["report"]["run_id"] == outcome["report"]["run_id"]
    assert exported["report"]["status"] == "evidence_available"
    pooled = af_monitoring.cohort_report([timing / "report.json"])
    for key in ("reference_coverage_by_stage", "report_outcomes", "latency_seconds", "alert_outcomes"):
        assert pooled[key] == metrics[key]
    assert pooled["primary_alert_metrics"]["metrics"] == result["primary_alert_metrics"]["metrics"]
    assert result["primary_alert_metrics"]["counts"]["alerted_af_episodes"] == 1
    table8_log = [json.loads(line) for line in (timing / "af-alert-windows.jsonl").read_text().splitlines()]
    assert table8_log[-1]["windows_written"] == len(table8_log) - 2
    with pytest.raises(ValueError, match="duplicate monitoring record"):
        af_monitoring.cohort_report([timing / "report.json"] * 2)
    diagnostics = result["episode_boundary_diagnostics"]
    assert diagnostics["matched_events"] == 1
    match, = diagnostics["matches"]
    assert 0 < match["first_detection_latency_seconds"] < match["episode_confirmation_latency_seconds"]
    # Mixed votes at the transition interrupt the episode without a confirmed termination.
    assert "termination_decision" not in match

    for mode in ("rr", "fusion"):
        destination = tmp_path / mode
        args = [
            "--metadata", str(metadata), "--records", str(tmp_path), "--split-manifest", str(split),
            "--model-manifest", str(output / "model_manifest.json"), "--frozen", str(frozen),
            "--output", str(destination), "--split", "validation", "--record", record_id, "--screening", mode,
        ]
        if mode == "fusion":
            args.extend(("--preprocessed", str(prepared), "--compare-screening"))
        assert af_latency.main(args) == 0
        result = json.loads((destination / "report.json").read_text())
        assert result["screening"] == mode
        assert result["rr_profile_sha256"]
        assert result["window_metrics"]["input_window_count"] == 17
        assert (result["model_runtime"] is None) == (mode == "rr")
        trace = [json.loads(line) for line in (destination / "timing.jsonl").read_text().splitlines()]
        decisions = [row for row in trace if row["type"] == "screening_decision"]
        assert len(decisions) == 17
        assert all(row["producer"] == result["producer"] for row in decisions)
        assert any(row["type"] == "rhythm_observation" for row in trace) == (mode == "fusion")
        if mode == "fusion":
            paired = result["paired_screening_comparison"]
            capture_path = destination / "screening-comparison-capture.json"
            committed = json.loads(capture_path.read_text(encoding="utf-8"))
            assert paired["capture_sha256"] == sha256(capture_path)
            assert len(committed["windows"]) == result["committed_windows"]
            assert set(paired["conditions"]) == {"rr", "ecgfounder", "fusion"}
            assert all(condition["window_metrics"]["input_window_count"] == 17
                       for condition in paired["conditions"].values())
            assert paired["conditions"]["fusion"]["window_metrics"] == result["window_metrics"]
            assert all(item["branches"]["rr"]["producer_version"] == result["rr_profile_sha256"]
                       for item in committed["windows"])

    audit = tmp_path / "guard-audit.json"
    assert guard_audit.main([
        "--metadata", str(metadata), "--records", str(tmp_path), "--split-manifest", str(split),
        "--model-manifest", str(output / "model_manifest.json"), "--frozen", str(frozen),
        "--output", str(audit), "--record", record_id, "--guard", "0,0", "--guard", "400,400",
        "--windows-per-record", "8", "--seed", "42", "--device", "cpu",
    ]) == 0
    check = json.loads(audit.read_text(encoding="utf-8"))
    assert check["reference_temporal_mode"] == "retrospective"
    assert len(check["profiles"]) == 3 and len(check["windows"]) == 24
    assert {tuple(row["reference_run"]) for row in check["windows"]} == {(6000, 24000)}
    assert len({row["window_start_sample"] for row in check["windows"]}) == 8
    assert all(row["metrics"]["edge_rmse"]["p95"] >= 0 for row in check["profiles"])
    for row in check["windows"]:
        assert row["abs_score_delta"] == abs(row["guarded_score"] - row["reference_score"])


def test_guard_reference_does_not_cross_invalid_samples_and_preserves_phase():
    signal = np.zeros(6000)
    signal[2999:3001] = [np.nan, 101]
    assert list(guard_audit.reference_runs(signal, 1, 1.0)) == [(2, 3000), (3002, 6001)]
