"""Load the checksum-pinned official ECGFounder single-lead backbone."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import numpy as np

try:
    from numpy._core.multiarray import scalar as numpy_scalar
except ImportError:
    from numpy.core.multiarray import scalar as numpy_scalar

from agent.data.assets import sha256
from agent.processing.ecgfounder_preprocessing import UPSTREAM_COMMIT, UPSTREAM_REPOSITORY


WEIGHT_REVISION = "2f7e9737c1612fc36ecd7198a1f74fc34e0c1514"
WEIGHT_SOURCE = "https://huggingface.co/PKUDigitalHealth/ECGFounder"
WEIGHT_SHA256 = "f863a38897fb49a27fec7e44008ea3c7bdbd29c77fa4a02ecbb8c56df4f37603"
SOURCE_SHA256 = {
    "dataset.py": "b113a9c35fdbb94923e2a88ccbaff4b4e04a5ca1fc8c732ee9fa6de5d49b4a31",
    "finetune_model.py": "c995998d5931740bf6324b99804796104ea12043b922d614f686fb96a42cdddb",
    "net1d.py": "832bf90e05e20e62db6f9c7007acf7f0b1f739938ab80fa9b2c1ad438e8da7f7",
    "util.py": "79972b6c8e769f75e1fa766879ce7de50125e621fb0b0dcce1af45e3bfac4184",
}


def load_backbone(torch, source, checkpoint, device):
    source, checkpoint = Path(source), Path(checkpoint)
    hashes = {name: sha256(source / name) for name in SOURCE_SHA256}
    if hashes != SOURCE_SHA256:
        raise ValueError("ECGFounder source files do not match the frozen upstream commit")
    if sha256(checkpoint) != WEIGHT_SHA256:
        raise ValueError("checkpoint does not match the official single-lead ECGFounder artifact")
    checkpoint_size = checkpoint.stat().st_size

    spec = spec_from_file_location("ecg_agent_pinned_net1d", source / "net1d.py")
    upstream = module_from_spec(spec)
    spec.loader.exec_module(upstream)
    backbone = upstream.Net1D(
        in_channels=1, base_filters=64, ratio=1, filter_list=[64, 160, 160, 400, 400, 1024, 1024],
        m_blocks_list=[2, 2, 2, 3, 3, 4, 4], kernel_size=16, stride=2, groups_width=16,
        verbose=False, use_bn=False, use_do=False, n_classes=1,
    )
    feature_count = backbone.dense.in_features
    backbone.dense = torch.nn.Identity()
    # The fixed checkpoint contains NumPy scalar metadata in addition to tensors.
    safe_numpy = [np.dtype, (numpy_scalar, "numpy.core.multiarray.scalar"),
                  (numpy_scalar, "numpy._core.multiarray.scalar")]
    safe_numpy.extend(type(np.dtype(dtype)) for dtype in ("float32", "float64", "int64", "int32", "bool"))
    with torch.serialization.safe_globals(safe_numpy):
        data = torch.load(checkpoint, map_location="cpu", weights_only=True)
    weights = data["state_dict"]
    if all(key.startswith("module.") for key in weights):
        weights = {key.removeprefix("module."): value for key, value in weights.items()}
    weights = {key: value for key, value in weights.items() if not key.startswith("dense.")}
    backbone.load_state_dict(weights, strict=True)
    backbone.requires_grad_(False)
    provenance = {
        "source_repository": UPSTREAM_REPOSITORY, "source_commit": UPSTREAM_COMMIT, "source_file_sha256": hashes,
        "weights_repository": WEIGHT_SOURCE, "weights_revision": WEIGHT_REVISION, "weights_sha256": WEIGHT_SHA256,
        "weights_size_bytes": checkpoint_size, "checkpoint": "1_lead_ECGFounder.pth",
    }
    return backbone.to(device).eval(), feature_count, provenance
