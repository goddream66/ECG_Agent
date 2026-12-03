"""Train a frozen-backbone ECGFounder AF linear probe on IRIDIA-AF."""

import argparse
from dataclasses import asdict
from pathlib import Path
import platform

import numpy as np

from agent.data.assets import sha256
from agent.processing.ecgfounder_model import ECGFounderModelManifest
from agent.processing.ecgfounder_preprocessing import ECGFounderInputProfile, MODEL_SAMPLES, UPSTREAM_COMMIT
from agent.schema import encode
from .ecgfounder_backbone import load_backbone
from .iridia_examples import examples, load_assignments
from .linear_probe import fit_probe, select_threshold


def extract_features(torch, backbone, device, assignments, preprocessing, args, split, journal):
    vectors, labels = [], []
    for row in assignments:
        pending = []
        for waveform, label, start, manifest in examples(
            args.records, args.metadata, row, preprocessing, seed=args.seed, per_class=args.per_class,
            duration_tolerance=args.annotation_tolerance_seconds, margin_samples=args.label_margin_samples, unit=args.unit,
        ):
            pending.append(waveform)
            labels.append(label)
            journal.write(encode({
                "split": split, "patient_id": row.patient_id, "record_id": row.record_id,
                "sample_start": start, "label": label, "source_manifest_sha256": manifest,
                "annotation_sha256": row.annotation_sha256,
            }) + "\n")
            if len(pending) == args.batch_size:
                vectors.append(encode_batch(torch, backbone, device, pending))
                pending.clear()
        if pending:
            vectors.append(encode_batch(torch, backbone, device, pending))
    if not vectors:
        raise ValueError(f"no usable labeled {split} windows")
    return np.concatenate(vectors), np.asarray(labels, dtype=np.int64)


def encode_batch(torch, backbone, device, waveforms):
    with torch.inference_mode():
        return backbone(torch.from_numpy(np.stack(waveforms)).to(device)).float().cpu().numpy()


def export_head(torch, backbone, coefficients, bias, artifact):
    linear = torch.nn.Linear(len(coefficients), 1).eval()
    with torch.no_grad():
        linear.weight.copy_(torch.from_numpy(coefficients.reshape(1, -1)).float())
        linear.bias.fill_(bias)
    model = torch.nn.Sequential(backbone.to("cpu"), linear).eval()
    with torch.inference_mode():
        example = torch.zeros(1, 1, MODEL_SAMPLES)
        traced = torch.jit.trace(model, example)
        traced.save(str(artifact))
        loaded = torch.jit.load(str(artifact), map_location="cpu")
        torch.testing.assert_close(loaded(example), model(example))


def train(args):
    try:
        import torch
    except ImportError as exc:
        raise ValueError("training requires the optional model dependencies") from exc
    if args.device == "cuda" and not torch.cuda.is_available():
        raise ValueError("the selected CUDA device is unavailable")
    if (min(args.per_class, args.batch_size, args.threads) < 1 or args.label_margin_samples < 0
        or not np.isfinite(args.annotation_tolerance_seconds) or args.annotation_tolerance_seconds < 0):
        raise ValueError("invalid training sample, batch, thread or label policy")
    torch.set_num_threads(args.threads)
    torch.use_deterministic_algorithms(True)
    device = torch.device(args.device)
    preprocessing = ECGFounderInputProfile(args.left_guard_samples, args.right_guard_samples)
    split_hash, metadata_hash = sha256(args.split_manifest), sha256(args.metadata)
    split_id, groups = load_assignments(args.split_manifest, args.metadata)
    backbone, feature_count, upstream = load_backbone(torch, args.upstream_source, args.backbone, device)
    args.output.mkdir(parents=True, exist_ok=False)
    journal_path = args.output / "training_examples.jsonl"
    with journal_path.open("x", encoding="utf-8", newline="\n") as journal:
        x, y = extract_features(torch, backbone, device, groups["train"], preprocessing, args, "train", journal)
        val, labels = extract_features(torch, backbone, device, groups["validation"], preprocessing, args,
                                       "validation", journal)
    if sha256(args.split_manifest) != split_hash or sha256(args.metadata) != metadata_hash:
        raise ValueError("split or source metadata changed during feature extraction")
    if x.shape[1] != feature_count or val.shape[1] != feature_count:
        raise ValueError("ECGFounder feature shape differs from the pinned architecture")
    coefficient, bias = fit_probe(x, y, args.l2)
    identity = args.output / "af_head.pt"
    export_head(torch, backbone, coefficient, bias, identity)
    # Select using the float32 head contract used by inference. Keep the test split unread.
    val_scores = val.astype(np.float32) @ coefficient.astype(np.float32) + np.float32(bias)
    selected = select_threshold(val_scores, labels)
    training_path = args.output / "training_manifest.json"
    training_path.write_text(encode({
        "schema_version": "1.0", "split_id": split_id, "split_manifest_sha256": split_hash,
        "metadata_sha256": metadata_hash,
        "training_examples_sha256": sha256(journal_path), "preprocessing": preprocessing.provenance(),
        "source_waveform_unit": args.unit, "algorithm": "frozen_ecgfounder_linear_probe",
        "loss": "class_balanced_binary_cross_entropy_with_logits_l2_on_standardized_features",
        "l2": args.l2, "seed": args.seed, "batch_size": args.batch_size,
        "window_sampling": {"per_class_per_record": args.per_class, "sampling": "seeded_without_replacement",
                            "reference_margin_samples": args.label_margin_samples,
                            "annotation_tolerance_seconds": args.annotation_tolerance_seconds},
        "windows": {"train": np.bincount(y, minlength=2).tolist(),
                    "validation": np.bincount(labels, minlength=2).tolist()},
        "fit_runtime": {"device": args.device, "threads": args.threads, "python": platform.python_version(),
                        "torch": str(torch.__version__), "numpy": np.__version__},
        "upstream": upstream, "validation_threshold": selected, "score_semantics": "af_logit",
    }) + "\n", encoding="utf-8")
    manifest_path = args.output / "model_manifest.json"
    manifest_path.write_text(encode({
        "architecture_commit": UPSTREAM_COMMIT, "format": "torchscript",
        "artifact": identity.name, "artifact_sha256": sha256(identity), "backbone_sha256": upstream["weights_sha256"],
        "training_manifest": training_path.name, "training_manifest_sha256": sha256(training_path),
        "class_mapping": ["AF"], "output_semantics": "binary_logit", "preprocessing": asdict(preprocessing),
    }) + "\n", encoding="utf-8")
    ECGFounderModelManifest.load(manifest_path)
    return {"model_manifest": str(manifest_path), "train_windows": len(y), "validation": selected}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("records", "metadata", "split-manifest", "upstream-source", "backbone", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--unit", choices=("mV", "uV", "V"), required=True)
    parser.add_argument("--left-guard-samples", type=int, required=True)
    parser.add_argument("--right-guard-samples", type=int, required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--per-class", type=int, required=True)
    parser.add_argument("--annotation-tolerance-seconds", type=float, required=True)
    parser.add_argument("--label-margin-samples", type=int, required=True)
    parser.add_argument("--l2", type=float, required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--batch-size", type=int, default=16)
    args = parser.parse_args(argv)
    try:
        report = train(args)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(encode(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
