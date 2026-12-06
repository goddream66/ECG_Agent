import json

import numpy as np
import pytest
import wfdb

from agent.data.adapters import nsrdb
from agent.data.assets import sha256
from agent.evaluation import nsrdb_control
from agent.processing.ecgfounder_preprocessing import UPSTREAM_COMMIT
from agent.schema import encode, stable_id


def make_waveform(root, name, *, uncalibrated):
    time = np.arange(70 * 128) / 128
    ecg = np.rint(140 * np.sin(2 * np.pi * 1.2 * time)).astype(np.int64)
    ecg[30 * 128 + 17:35 * 128 - 3] = -2048
    wfdb.wrsamp(name, fs=128, units=["mV", "mV"], sig_name=["ECG1", "ECG2"],
                d_signal=np.column_stack((ecg, np.zeros_like(ecg))), fmt=["212", "212"],
                adc_gain=[200, 200], baseline=[0, 0], write_dir=str(root))
    if uncalibrated:
        header = root / f"{name}.hea"
        lines = header.read_text(encoding="ascii").splitlines()
        fields = lines[1].split()
        fields[2] = "0"
        lines[1] = " ".join(fields)
        header.write_text("\n".join(lines) + "\n", encoding="ascii")


def frozen_model_files(root):
    artifact = root / "model.pt"
    artifact.write_bytes(b"synthetic model checksum only")
    training = root / "training.json"
    training.write_text(encode({"source_waveform_unit": "mV"}), encoding="utf-8")
    manifest = root / "model.json"
    manifest.write_text(encode({
        "architecture_commit": UPSTREAM_COMMIT, "format": "torchscript", "artifact": artifact.name,
        "artifact_sha256": sha256(artifact), "training_manifest": training.name,
        "training_manifest_sha256": sha256(training), "backbone_sha256": "b" * 64,
        "class_mapping": ["AF"], "output_semantics": "binary_logit",
        "preprocessing": {"left_guard_samples": 200, "right_guard_samples": 200},
    }), encoding="utf-8")
    freeze = root / "freeze.json"
    body = {"schema_version": "1.0", "experiment": {"model_sha256": sha256(artifact)}, "selected": {"config": {
        "activation_cells": 2, "activation_seconds": 10, "termination_cells": 2, "termination_seconds": 10,
        "known_negative_bridge_seconds": 0, "score_threshold": 0,
    }}}
    freeze.write_text(encode(body | {"protocol_sha256": stable_id(body)}), encoding="utf-8")
    return freeze, manifest, body


class PositiveTestRunner:
    def __init__(self, manifest, device):
        assert device == "cuda"
        self.provenance = manifest.identity({"device": device})

    def infer_batch(self, inputs):
        assert inputs.shape[1:] == (1, 5000)
        assert inputs.dtype == np.float32
        np.testing.assert_allclose(inputs.mean(axis=2), 0, atol=1e-6)
        return [2.0] * len(inputs)


def test_nsrdb_control_report_keeps_missing_and_abstained_time_distinct(tmp_path, monkeypatch):
    monkeypatch.setattr(nsrdb_control, "ECGFounderRunner", PositiveTestRunner)
    monkeypatch.setattr(nsrdb, "READ_BLOCK_SAMPLES", 1024)
    make_waveform(tmp_path, "16265", uncalibrated=True)
    make_waveform(tmp_path, "16272", uncalibrated=False)
    (tmp_path / "RECORDS").write_text("16265\n16272\n", encoding="utf-8")
    freeze, manifest, _ = frozen_model_files(tmp_path)
    output = tmp_path / "report.json"
    arguments = ["--records", str(tmp_path), "--channel", "ECG1", "--visible-seconds", "65",
                 "--model-manifest", str(manifest), "--frozen", str(freeze), "--output", str(output)]
    with pytest.raises(SystemExit, match="1"):
        nsrdb_control.main(arguments)
    assert not output.exists()
    assert nsrdb_control.main(arguments + ["--allow-wfdb-default-gain"]) == 0

    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["full_local_roster"] and report["record_count"] == 2
    assert [item["scaling"]["amplitude_scale_source"] for item in report["records"]] == [
        "wfdb_default_uncalibrated", "wfdb_header",
    ]
    record = report["records"][0]
    assert record["scaling"]["adc_gain_declared"] == 0
    assert record["scaling"]["adc_gain_used"] == 200
    assert record["observable_spans_samples"] == [[0, 3857], [4477, 8320]]
    assert record["nonobservable_windows"] == 2
    assert record["abstention_reasons"] == {"guard_unavailable": 4}
    assert record["scored_windows"] == record["af_candidate_windows"] == 6
    assert record["observable_seconds"] == (8320 - 620) / 128
    assert record["system_analysis_eligible_seconds"] == 40
    assert record["abstained_observable_seconds"] == record["observable_seconds"] - 40
    assert record["false_af_activations"] == 2
    assert record["censored_false_af_activations"] == 1
    assert record["false_af_supported_seconds"] == 40
    assert report["cohort"]["false_af_activations_per_observable_hour"] == pytest.approx(
        4 * 3600 / (2 * record["observable_seconds"]))

    single = tmp_path / "single.json"
    arguments[arguments.index("ECG1")] = "ECG2"
    arguments[-1] = str(single)
    assert nsrdb_control.main(arguments + ["--record", "16272"]) == 0
    flat = json.loads(single.read_text(encoding="utf-8"))
    assert not flat["full_local_roster"]
    assert flat["records"][0]["channel"] == "ECG2"
    assert flat["cohort"]["observable_seconds"] == flat["cohort"]["abstained_observable_seconds"] == 65
    assert flat["cohort"]["abstention_reasons"] == {"core_flat_signal": 12}
    assert flat["cohort"]["system_coverage"] == flat["cohort"]["false_af_activations_per_observable_hour"] == 0


def test_nsrdb_rr_control_runs_without_the_model(tmp_path, monkeypatch):
    def no_inference(*args):
        pytest.fail("RR control must run without loading ECGFounder")

    monkeypatch.setattr(nsrdb_control, "ECGFounderRunner", no_inference)
    make_waveform(tmp_path, "16265", uncalibrated=False)
    (tmp_path / "RECORDS").write_text("16265\n", encoding="utf-8")
    freeze, manifest, _ = frozen_model_files(tmp_path)
    output = tmp_path / "rr.json"
    assert nsrdb_control.main(["--records", str(tmp_path), "--channel", "ECG1", "--frozen", str(freeze),
                               "--model-manifest", str(manifest), "--output", str(output), "--screening", "rr"]) == 0
    report = json.loads(output.read_text())
    assert report["model"] is None and report["rr_profile_sha256"]
    assert report["cohort"]["false_af_activations"] == 0
    assert report["cohort"]["observable_seconds"] < 70


def test_nsrdb_control_refuses_a_different_model_before_inference(tmp_path, monkeypatch, capsys):
    freeze, manifest, body = frozen_model_files(tmp_path)
    body["experiment"]["model_sha256"] = "f" * 64
    freeze.write_text(encode(body | {"protocol_sha256": stable_id(body)}), encoding="utf-8")
    monkeypatch.setattr(nsrdb_control, "ECGFounderRunner", lambda *_: pytest.fail("inference must not start"))
    with pytest.raises(SystemExit, match="1"):
        nsrdb_control.main(["--records", str(tmp_path), "--channel", "ECG2", "--model-manifest", str(manifest),
                            "--frozen", str(freeze), "--output", str(tmp_path / "report.json")])
    assert "requires the frozen ECGFounder" in capsys.readouterr().err
