import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from agent.data.assets import sha256
from agent.evaluation import capture_af
from agent.evaluation.patient_split import main as split_main
from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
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
    import csv
    with split.open(newline="", encoding="utf-8") as file:
        held_out, = [row["record_id"] for row in csv.DictReader(file) if row["split"] == "test"]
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

    def unexpected_capture(*_):
        pytest.fail("resume recalculated a complete record")

    monkeypatch.setattr(capture_af, "capture_record", unexpected_capture)
    assert capture_af.main(command) == 0
    assert sha256(capture) == digest
