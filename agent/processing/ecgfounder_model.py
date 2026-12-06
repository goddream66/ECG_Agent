"""Optional inference with a locally supplied, frozen ECGFounder AF head."""

from dataclasses import dataclass
import json
from pathlib import Path
import re

import numpy as np

from agent.data.assets import sha256
from agent.schema import stable_id
from .ecgfounder_preprocessing import ECGFounderInputProfile, UPSTREAM_COMMIT


DIGEST = re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class ECGFounderModelManifest:
    artifact_path: Path
    artifact_sha256: str
    training_manifest_sha256: str
    backbone_sha256: str
    class_mapping: tuple[str, ...]
    output_semantics: str
    preprocessing: ECGFounderInputProfile
    source_waveform_unit: str | None = None

    @classmethod
    def load(cls, path):
        path = Path(path).resolve()
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        required = {"architecture_commit", "format", "artifact", "artifact_sha256", "training_manifest",
                    "training_manifest_sha256", "backbone_sha256", "class_mapping", "output_semantics", "preprocessing"}
        if not isinstance(data, dict) or data.keys() != required:
            raise ValueError("invalid ECGFounder model manifest fields")
        if not all(isinstance(data[key], str) and data[key].strip() for key in ("artifact", "training_manifest")):
            raise ValueError("ECGFounder artifacts require local paths")
        if not isinstance(data["preprocessing"], dict) or set(data["preprocessing"]) != {
            "left_guard_samples", "right_guard_samples",
        }:
            raise ValueError("ECGFounder manifest must freeze both input guards")
        if data["architecture_commit"] != UPSTREAM_COMMIT or data["format"] != "torchscript":
            raise ValueError("the ECGFounder manifest requires the pinned architecture and TorchScript format")
        if not all(isinstance(data[key], str) and DIGEST.fullmatch(data[key])
                   for key in ("artifact_sha256", "training_manifest_sha256", "backbone_sha256")):
            raise ValueError("the AF head, backbone and training manifest require SHA256 values")
        labels = data["class_mapping"]
        semantics = data["output_semantics"]
        if (not isinstance(labels, list) or not all(isinstance(label, str) for label in labels)
                or semantics not in ("binary_logit", "class_logits", "af_probability")):
            raise ValueError("the manifest must declare a supported class mapping and output semantics")
        if semantics == "class_logits":
            if len(labels) != 2 or set(labels) != {"AF", "non_AF"}:
                raise ValueError("class logits require exactly one AF and one non-AF class")
        elif labels != ["AF"]:
            raise ValueError("a single output must identify the AF class")
        artifact = (path.parent / data["artifact"]).resolve()
        if sha256(artifact) != data["artifact_sha256"]:
            raise ValueError("the ECGFounder AF head checksum does not match the manifest")
        training_manifest = (path.parent / data["training_manifest"]).resolve()
        if sha256(training_manifest) != data["training_manifest_sha256"]:
            raise ValueError("the ECGFounder training manifest checksum does not match")
        training = json.loads(training_manifest.read_text(encoding="utf-8-sig"))
        if not isinstance(training, dict):
            raise ValueError("the ECGFounder training manifest must be an object")
        unit = training.get("source_waveform_unit")
        if unit is not None and unit not in ("mV", "uV", "V"):
            raise ValueError("invalid source waveform unit in training manifest")
        return cls(artifact, data["artifact_sha256"], data["training_manifest_sha256"], data["backbone_sha256"],
                   tuple(labels), semantics, ECGFounderInputProfile(**data["preprocessing"]), unit)

    @property
    def score_semantics(self):
        return "af_logit" if self.output_semantics != "af_probability" else "af_probability"

    def identity(self, runtime):
        return {
            "model_name": "ECGFounder", "architecture_commit": UPSTREAM_COMMIT,
            "artifact_sha256": self.artifact_sha256, "training_manifest_sha256": self.training_manifest_sha256,
            "backbone_sha256": self.backbone_sha256, "format": "torchscript", "class_mapping": list(self.class_mapping),
            "output_semantics": self.output_semantics, "score_semantics": self.score_semantics,
            "preprocessing": self.preprocessing.provenance(), "runtime": runtime,
        }

    def score(self, output):
        output = np.asarray(output, dtype=float)
        if output.shape not in ((1, len(self.class_mapping)), (len(self.class_mapping),)) or not np.isfinite(output).all():
            raise ValueError("the AF head output does not match its declared classes")
        logits = output.reshape(-1)
        if self.output_semantics == "class_logits":
            # The binary softmax probability is sigmoid(AF logit minus non-AF logit).
            value = float(logits[self.class_mapping.index("AF")] - logits[self.class_mapping.index("non_AF")])
        else:
            value = float(logits[0])
        if not np.isfinite(value) or (self.output_semantics == "af_probability" and not 0 <= value <= 1):
            raise ValueError("the AF score is outside its declared range")
        return value


class ECGFounderRunner:
    def __init__(self, manifest, device="cpu"):
        try:
            import torch
        except ImportError as exc:
            raise ValueError("ECGFounder inference requires the optional model dependencies") from exc
        self.manifest = manifest
        self.torch = torch
        self.device = torch.device(device)
        if self.device.type == "cuda" and not torch.cuda.is_available():
            raise ValueError("the selected CUDA device is unavailable")
        self.runtime = {"torch": str(torch.__version__), "device": str(self.device),
                        "numpy": np.__version__}
        if self.device.type == "cuda":
            self.runtime.update(
                cuda=torch.version.cuda, cudnn=torch.backends.cudnn.version(),
                gpu_name=torch.cuda.get_device_name(self.device),
                compute_capability=list(torch.cuda.get_device_capability(self.device)),
                cudnn_allow_tf32=torch.backends.cudnn.allow_tf32,
            )
        try:
            self.model = torch.jit.load(str(manifest.artifact_path), map_location=self.device).eval()
        except RuntimeError as exc:
            raise ValueError("could not load the declared ECGFounder AF head") from exc

    @property
    def provenance(self):
        return self.manifest.identity(self.runtime)

    @property
    def producer_version(self):
        return stable_id(self.provenance)

    @property
    def producer(self):
        return f"ecgfounder-af:{self.producer_version}"

    def infer(self, inputs):
        with self.torch.inference_mode():
            output = self.model(self.torch.from_numpy(inputs).to(self.device))
            if not isinstance(output, self.torch.Tensor):
                raise ValueError("the ECGFounder AF head must return a tensor")
            return self.manifest.score(output.detach().cpu().numpy())


    def infer_batch(self, inputs):
        with self.torch.inference_mode():
            output = self.model(self.torch.from_numpy(inputs).to(self.device))
            if not isinstance(output, self.torch.Tensor) or output.shape != (len(inputs), len(self.manifest.class_mapping)):
                raise ValueError("the ECGFounder AF head does not match the declared batch shape")
            return [self.manifest.score(row) for row in output.detach().cpu().numpy()]
