from fractions import Fraction
import json

import numpy as np
import pytest

from agent.data.assets import sha256
from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
from agent.processing.ecgfounder_preprocessing import ECGFounderInputProfile, UPSTREAM_COMMIT, prepare_input


def test_guarded_model_input_is_mapped_to_source_samples():
    profile = ECGFounderInputProfile(100, 200)
    signal = np.sin(2 * np.pi * 3 * np.arange(2300) / 200)
    prepared = prepare_input(signal, profile)
    assert prepared.shape == (1, 1, 5000)
    assert prepared.mean() == pytest.approx(0, abs=1e-6)
    assert prepared.std() == pytest.approx(1, abs=1e-6)
    assert profile.input_range(6000) == (5900, 8200)
    assert profile.model_to_stream_sample(6000, 1) == Fraction(30002, 5)
    assert profile.model_to_stream_sample(6000, 5000) == 8000
    with pytest.raises(ValueError, match="full declared guards"):
        prepare_input(signal[:-1], profile)
    signal[0] = np.nan
    with pytest.raises(ValueError, match="finite input"):
        prepare_input(signal, profile)


def test_traced_torchscript_af_head_and_manifest_checksums(tmp_path):
    torch = pytest.importorskip("torch")

    class FixtureHead(torch.nn.Module):
        def forward(self, value):
            scalar = value.mean((1, 2)) + 1
            return torch.stack((-scalar, scalar), dim=1)

    artifact = tmp_path / "af_fixture.pt"
    torch.jit.trace(FixtureHead(), torch.zeros(1, 1, 5000)).save(str(artifact))
    training = tmp_path / "training.json"
    training.write_text('{"fixture": true}', encoding="utf-8")
    manifest_path = tmp_path / "model.json"
    manifest_path.write_text(json.dumps({
        "format": "torchscript", "architecture_commit": UPSTREAM_COMMIT, "artifact": artifact.name,
        "artifact_sha256": sha256(artifact), "backbone_sha256": "0" * 64,
        "training_manifest": training.name, "training_manifest_sha256": sha256(training),
        "class_mapping": ["non_AF", "AF"], "output_semantics": "class_logits",
        "preprocessing": {"left_guard_samples": 0, "right_guard_samples": 0},
    }), encoding="utf-8")
    manifest = ECGFounderModelManifest.load(manifest_path)
    runner = ECGFounderRunner(manifest)
    assert runner.infer(np.zeros((1, 1, 5000), dtype=np.float32)) == pytest.approx(2.0)
    batch = np.stack((np.zeros((1, 5000), dtype=np.float32), np.ones((1, 5000), dtype=np.float32)))
    assert runner.infer_batch(batch) == pytest.approx([2.0, 4.0])
    assert runner.provenance["runtime"]["torch"] == str(torch.__version__)
    assert runner.provenance["artifact_sha256"] == sha256(artifact)
    training.write_text('{"fixture": false}', encoding="utf-8")
    with pytest.raises(ValueError, match="training manifest checksum"):
        ECGFounderModelManifest.load(manifest_path)
