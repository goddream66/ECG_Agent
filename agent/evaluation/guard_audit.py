"""Compare guarded ECGFounder windows with offline continuous-interval filtering."""

import argparse
from pathlib import Path
from random import Random

import numpy as np

from agent.data.adapters import iridia_af as iridia
from agent.data.assets import sha256
from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
from agent.processing.ecgfounder_preprocessing import (
    ECGFounderInputProfile, MODEL_HZ, MODEL_SAMPLES, filter_waveform, normalize_core, prepare_input,
)
from agent.processing.quality import MAX_ABSOLUTE_MV, UNIT_TO_MV, qualify
from agent.schema import encode
from agent.training.iridia_examples import load_assignments
from .af_benchmark import load_frozen


def reference_runs(signal, offset, scale):
    """Retain resampling phase on the original 200 Hz grid (5:2 conversion)."""
    usable = np.isfinite(signal) & (np.abs(signal) <= MAX_ABSOLUTE_MV / scale)
    edges = np.flatnonzero(np.diff(np.r_[False, usable, False]))
    for left, right in zip(edges[::2], edges[1::2]):
        start = offset + int(left)
        stop = offset + int(right)
        start += start % 2
        if stop - start >= iridia.WINDOW_SAMPLES:
            yield start, stop


def window_sources(record, datasets, biggest, scale):
    candidates = []
    for left, right in record.segments:
        left = max(left, iridia.CALIBRATION_SAMPLES)
        if right <= left:
            continue
        signal = iridia.read_spans(datasets, record.spans(left, right), "I")
        for first, last in reference_runs(signal, left, scale):
            start = iridia.align(first + biggest.left_guard_samples)
            stop = last - iridia.WINDOW_SAMPLES - biggest.right_guard_samples
            candidates.extend((core, first, last) for core in range(start, stop + 1, iridia.STRIDE_SAMPLES))
    return candidates


def window_audit(record, profiles, runner, threshold, *, limit, seed, unit):
    # Use the same windows for every guard length, including asymmetric profiles.
    biggest = ECGFounderInputProfile(max(p.left_guard_samples for p in profiles),
                                     max(p.right_guard_samples for p in profiles))
    scale = UNIT_TO_MV[unit.lower()]
    manifest_sha = record.checksum
    with iridia.open_waveforms(record) as datasets:
        candidates = window_sources(record, datasets, biggest, scale)
        Random(f"{seed}:{record.record_id}").shuffle(candidates)
        selected = {}
        selected_count = 0
        for start, first, last in candidates:
            left, right = biggest.input_range(start)
            signal = iridia.read_spans(datasets, record.spans(left, right), "I")
            core = signal[biggest.left_guard_samples:biggest.left_guard_samples + iridia.WINDOW_SAMPLES]
            if qualify(core, unit)[1] is None:
                selected.setdefault((first, last), []).append((start, signal * scale))
                selected_count += 1
                if selected_count == limit:
                    break
        rows = []
        for (first, last), windows in sorted(selected.items()):
            entire = iridia.read_spans(datasets, record.spans(first, last), "I")
            continuous = filter_waveform(entire * scale)
            for start, signal in sorted(windows, key=lambda pair: pair[0]):
                index = (start - first) * 5 // 2
                reference = normalize_core(continuous[index:index + MODEL_SAMPLES])
                prepared = []
                for profile in profiles:
                    left = biggest.left_guard_samples - profile.left_guard_samples
                    width = iridia.WINDOW_SAMPLES + profile.left_guard_samples + profile.right_guard_samples
                    prepared.append(prepare_input(signal[left:left + width], profile))
                scores = (runner.infer_batch(np.concatenate([reference, *prepared], axis=0))
                          if runner is not None else [None] * (len(profiles) + 1))
                for profile, actual, score in zip(profiles, prepared, scores[1:], strict=True):
                    error = np.abs(reference.astype(np.float64).ravel() - actual.ravel())
                    edge = np.r_[error[:MODEL_HZ], error[-MODEL_HZ:]]
                    rows.append({
                        "record_id": record.record_id, "source_manifest_sha256": manifest_sha,
                        "window_start_sample": start, "reference_run": [first, last],
                        "left_guard_samples": profile.left_guard_samples, "right_guard_samples": profile.right_guard_samples,
                        "rmse": float(np.sqrt(np.mean(error ** 2))), "edge_rmse": float(np.sqrt(np.mean(edge ** 2))),
                        "max_abs_error": float(error.max()),
                        **({"abs_score_delta": abs(score - scores[0]), "reference_score": scores[0],
                            "guarded_score": score, "decision_changed": (score >= threshold) != (scores[0] >= threshold)}
                           if runner is not None else {}),
                    })
    if not rows:
        raise ValueError(f"no comparable quality-qualified windows for {record.record_id}")
    return rows


def summarize(rows, profiles, modeled):
    result = []
    for profile in profiles:
        values = [row for row in rows if (row["left_guard_samples"], row["right_guard_samples"])
                  == (profile.left_guard_samples, profile.right_guard_samples)]
        fields = ["rmse", "edge_rmse", "max_abs_error"]
        if modeled:
            fields.append("abs_score_delta")
        metrics = {}
        for field in fields:
            samples = [row[field] for row in values]
            metrics[field] = {"median": float(np.median(samples)), "p95": float(np.percentile(samples, 95)),
                              "max": max(samples)}
        result.append(profile.provenance() | {"windows": len(values), "metrics": metrics} | (
            {"changed_decisions": sum(row["decision_changed"] for row in values)} if modeled else {}
        ))
    return result


def guard_pair(value):
    try:
        left, right = map(int, value.split(","))
        return ECGFounderInputProfile(left, right)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("guard must contain valid left,right sample counts") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("records", "metadata", "split-manifest", "model-manifest", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--record", action="append", required=True, help="record in the validation split")
    parser.add_argument("--guard", action="append", type=guard_pair, default=[], help="extra left,right context in samples")
    parser.add_argument("--windows-per-record", type=int, default=64)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--frozen", type=Path, help="also compare model scores using the frozen experiment threshold")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.windows_per_record <= 2000:
            raise ValueError("windows per record must be between 1 and 2000")
        split_sha, metadata_sha = sha256(args.split_manifest), sha256(args.metadata)
        split_id, groups = load_assignments(args.split_manifest, args.metadata)
        eligible = {row.record_id: row.patient_id for row in groups["validation"]}
        if len(set(args.record)) != len(args.record) or set(args.record) - eligible.keys():
            raise ValueError("audit records must be unique and belong to the validation split")
        model = ECGFounderModelManifest.load(args.model_manifest)
        unit = model.source_waveform_unit
        if unit is None:
            raise ValueError("the training manifest must specify the waveform unit")
        profiles = list(dict.fromkeys([model.preprocessing, *args.guard]))
        if len(profiles) > 64:
            raise ValueError("guard audit accepts at most 64 distinct profiles")
        runner = threshold = protocol = None
        if args.frozen:
            frozen = load_frozen(args.frozen)
            experiment = frozen["experiment"]
            if (experiment["split_id"], experiment["split_sha256"], experiment["model_sha256"]) != (
                    split_id, split_sha, model.artifact_sha256):
                raise ValueError("frozen experiment does not match the model and split")
            protocol = frozen["protocol_sha256"]
            threshold = frozen["selected"]["config"]["score_threshold"]
            runner = ECGFounderRunner(model, args.device)
            runtime = experiment["capture_policy"]["inference"]
            if runner.producer_version != runtime["producer_version"]:
                raise ValueError("guard score audit requires the model runtime from the frozen experiment")
            if "threads" in runtime:
                runner.torch.set_num_threads(runtime["threads"])
        rows = []
        for identity in args.record:
            record = iridia.manifest(args.records / identity, args.metadata, identity)
            if record.patient_id != eligible[identity]:
                raise ValueError(f"patient identity mismatch for {identity}")
            rows.extend(window_audit(record, profiles, runner, threshold, limit=args.windows_per_record,
                                     seed=args.seed, unit=unit))
        if (sha256(args.split_manifest), sha256(args.metadata)) != (split_sha, metadata_sha):
            raise ValueError("dataset metadata or split changed during the audit")
        report = {
            "schema_version": "1.0", "reference_temporal_mode": "retrospective",
            "reference_scope": "full_valid_continuous_run_after_calibration",
            "dataset_version": iridia.VERSION, "split_sha256": split_sha, "metadata_sha256": metadata_sha,
            "record_ids": args.record, "sample_seed": args.seed, "windows_per_record_requested": args.windows_per_record,
            "score_threshold": threshold, "protocol_sha256": protocol, "model_sha256": model.artifact_sha256,
            "model_runtime": runner.provenance if runner else None,
            "profiles": summarize(rows, profiles, runner is not None), "windows": rows,
        }
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(encode(report) + "\n")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
