"""Evaluate frozen AF episode activation on the independent NSRDB negative cohort."""

import argparse
import json
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import scipy
from scipy.signal import resample_poly

from agent.data.adapters.nsrdb import CHANNELS, NSRDBChannel, SAMPLING_HZ, read_roster
from agent.data.adapters.wfdb import wfdb_manifest
from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
from agent.processing.ecgfounder_preprocessing import MODEL_HZ, MODEL_SAMPLES, SOURCE_HZ, filter_model_waveform, normalize_core
from agent.processing.quality import qualify
from agent.processing.pipeline_orchestrator import ANALYZER_VERSION, analyze
from agent.processing.rr_rhythm import RRProfile, classify
from agent.schema import SignalWindow, encode
from .af_benchmark import ORIGIN, load_frozen, prediction_record
from .capture_af import infer_inputs
from .cohort_metrics import ratio
from .event_metrics import duration, intersection, normalize


RESAMPLE_UP = 125
RESAMPLE_DOWN = 32
WINDOW_SECONDS = 10
STRIDE_SECONDS = 5
WIDTH = WINDOW_SECONDS * SAMPLING_HZ
STRIDE = STRIDE_SECONDS * SAMPLING_HZ
BATCH_READ_WINDOWS = 256


def guard_samples(training_samples):
    # Round outwards to the native lattice on which the 500 Hz crop is exact.
    numerator = training_samples * SAMPLING_HZ
    denominator = SOURCE_HZ * RESAMPLE_DOWN
    return ((numerator + denominator - 1) // denominator) * RESAMPLE_DOWN


def window_inputs(source, spans, left_guard, right_guard, *, rr_profile=None):
    crop_start = left_guard * RESAMPLE_UP // RESAMPLE_DOWN
    for left, right in spans:
        first = ((left + STRIDE - 1) // STRIDE) * STRIDE
        starts = range(first, right - WIDTH + 1, STRIDE)
        for offset in range(0, len(starts), BATCH_READ_WINDOWS):
            batch = starts[offset:offset + BATCH_READ_WINDOWS]
            block_start = max(left, batch[0] - left_guard)
            block_end = min(right, batch[-1] + WIDTH + right_guard)
            signal = source.read_waveform(block_start, block_end)
            for start in batch:
                end = start + WIDTH
                core = signal[start - block_start:end - block_start]
                _, issue = qualify(core, source.waveform_unit)
                row = {
                    "sample_start": start * SOURCE_HZ // SAMPLING_HZ, "score": None, "segment": left,
                    "raw_quality": "usable" if issue is None else "unusable",
                    "required_input_end_sample": (end + right_guard) * SOURCE_HZ // SAMPLING_HZ,
                    "abstention_reason": None,
                }
                if rr_profile:
                    window = SignalWindow(
                        f"nsrdb:{source.path.name}", f"nsrdb:{source.channel}", source.path.name, ORIGIN, "replay",
                        start, SAMPLING_HZ, source.channel, source.waveform_unit, str(source.path), core,
                    )
                    measurement = analyze(window)
                    label, reason, _, _, _ = classify(
                        {"sample_start": start, "sample_end": end, "sampling_rate_hz": SAMPLING_HZ},
                        measurement, rr_profile,
                    )
                    row.update(label=label, abstention_reason=reason, raw_quality=measurement["raw_quality_status"])
                    yield row, None
                    continue
                tensor = None
                if issue:
                    row["abstention_reason"] = f"core_{issue}"
                elif start - left_guard < left or end + right_guard > right:
                    row["abstention_reason"] = "guard_unavailable"
                else:
                    guarded = signal[start - left_guard - block_start:end + right_guard - block_start]
                    calibrated, issue = qualify(guarded, source.waveform_unit)
                    if issue:
                        row["abstention_reason"] = f"guard_{issue}"
                    else:
                        model = resample_poly(calibrated, RESAMPLE_UP, RESAMPLE_DOWN,
                                              window=("kaiser", 5.0), padtype="constant")
                        model = filter_model_waveform(model)
                        tensor = normalize_core(model[crop_start:crop_start + MODEL_SAMPLES])[0]
                yield row, tensor


def assessed(window, label_mode):
    return (window["label"] in ("AF_suspected", "non_AF_or_other") if label_mode else window["score"] is not None)


def negative_counts(prediction, windows, count_on_grid, score_threshold, *, label_mode=False):
    mask = prediction["benchmark_mask"]
    eligible = list(intersection(mask, prediction["system_analysis_eligible"]))
    activations = []
    for episode in prediction["predictions"]:
        support = list(intersection(normalize(episode["intervals"]), mask))
        if support:
            activations.append(episode | {"observable_support_intervals": support})
    observable_seconds = duration(mask)
    eligible_seconds = duration(eligible)
    scored = sum(assessed(row, label_mode) for row in windows)
    candidates = sum(row["label"] == "AF_suspected" if label_mode else
                     row["score"] is not None and row["score"] >= score_threshold for row in windows)
    counts = {
        "observable_seconds": observable_seconds,
        "system_analysis_eligible_seconds": eligible_seconds,
        "abstained_observable_seconds": observable_seconds - eligible_seconds,
        "false_af_activations": len(activations),
        "censored_false_af_activations": sum(row["censored"] for row in activations),
        "false_af_supported_seconds": duration(normalize(
            interval for row in activations for interval in row["observable_support_intervals"])),
        "grid_windows": count_on_grid, "observable_windows": len(windows),
        "scored_windows": scored, "abstained_windows": len(windows) - scored, "af_candidate_windows": candidates,
    }
    return counts, activations


def rates(counts):
    return {
        "false_af_activations_per_observable_hour": ratio(
            counts["false_af_activations"] * 3600, counts["observable_seconds"]),
        "system_coverage": ratio(counts["system_analysis_eligible_seconds"], counts["observable_seconds"]),
    }


def evaluate_record(path, args, runner, config, left_guard, right_guard, rr_profile):
    if not path.with_suffix(".hea").resolve().is_relative_to(path.parent):
        raise ValueError("NSRDB headers must be local to the recording directory")
    manifest, assets = wfdb_manifest(path)
    source = NSRDBChannel.open(path, args.channel, allow_default_gain=args.allow_wfdb_default_gain)
    horizon = source.sample_count if args.visible_seconds is None else min(
        source.sample_count, args.visible_seconds * SAMPLING_HZ)
    spans = source.observable_spans(horizon)
    inputs = window_inputs(source, spans, left_guard, right_guard, rr_profile=rr_profile)
    windows = [row for row, _ in inputs] if rr_profile else infer_inputs(inputs, runner, args.batch_size)
    mask = [[left / SAMPLING_HZ, right / SAMPLING_HZ] for left, right in spans]
    record = {
        "record_id": path.name, "patient_id": f"nsrdb:{path.name}", "lead": source.channel,
        "benchmark_mask": mask, "references": [],
        "windows": windows, "visible_until_sample": horizon * SOURCE_HZ // SAMPLING_HZ,
    }
    prediction = prediction_record(record, config, label_mode=rr_profile is not None)
    count_on_grid = len(range(0, horizon - WIDTH + 1, STRIDE))
    counts, activations = negative_counts(
        prediction, windows, count_on_grid, config["score_threshold"], label_mode=rr_profile is not None,
    )
    if wfdb_manifest(path)[0] != manifest:
        raise ValueError(f"{path.name}: NSRDB waveform changed during evaluation")
    return {
        "record_id": path.name, "patient_id": record["patient_id"], "channel": source.channel,
        "source_manifest_sha256": manifest, "source_assets": assets["assets"],
        "source_samples": source.sample_count, "released_samples": horizon,
        "observable_spans_samples": spans, "missing_seconds": horizon / SAMPLING_HZ - counts["observable_seconds"],
        "scaling": source.scaling(), "nonobservable_windows": counts["grid_windows"] - counts["observable_windows"],
        "abstention_reasons": dict(Counter(row["abstention_reason"] for row in windows if not assessed(row, rr_profile is not None))),
        **counts, **rates(counts), "activations": activations,
    }


def evaluate(args):
    if args.batch_size < 1 or (args.visible_seconds is not None and args.visible_seconds < WINDOW_SECONDS):
        raise ValueError("a positive batch size and at least ten released seconds are required")
    frozen = load_frozen(args.frozen)
    model = ECGFounderModelManifest.load(args.model_manifest)
    if frozen["experiment"]["model_sha256"] != model.artifact_sha256 or model.score_semantics != "af_logit":
        raise ValueError("NSRDB requires the frozen ECGFounder AF-logit model")
    root = args.records.resolve(strict=True)
    roster_path = root / "RECORDS"
    raw_roster = roster_path.read_bytes()
    roster = read_roster(raw_roster)
    selected = args.record or roster
    if len(set(selected)) != len(selected) or any(record not in roster for record in selected):
        raise ValueError("select unique NSRDB recording IDs from the local RECORDS roster")
    if args.rr_profile and args.screening != "rr":
        raise ValueError("--rr-profile requires RR screening")
    rr_profile = None
    if args.screening == "rr":
        rr_profile = RRProfile(**json.loads(args.rr_profile.read_text(encoding="utf-8-sig"))) if args.rr_profile else RRProfile()
    runner = None if rr_profile else ECGFounderRunner(model, "cuda")
    left = 0 if rr_profile else guard_samples(model.preprocessing.left_guard_samples)
    right = 0 if rr_profile else guard_samples(model.preprocessing.right_guard_samples)
    config = frozen["selected"]["config"]
    records = [evaluate_record(root / record, args, runner, config, left, right, rr_profile) for record in selected]
    if roster_path.read_bytes() != raw_roster:
        raise ValueError("the NSRDB roster changed during evaluation")

    totals = Counter()
    reasons = Counter()
    total_fields = (
        "observable_seconds", "system_analysis_eligible_seconds", "abstained_observable_seconds",
        "false_af_activations", "censored_false_af_activations", "false_af_supported_seconds",
        "grid_windows", "observable_windows", "scored_windows", "abstained_windows", "nonobservable_windows",
        "af_candidate_windows", "missing_seconds",
    )
    for record in records:
        totals.update({key: record[key] for key in total_fields})
        reasons.update(record["abstention_reasons"])
    return {
        "schema_version": "1.0", "dataset": "nsrdb", "dataset_version": "1.0.0", "doi": "10.13026/C2NK5R",
        "reference_scope": "negative_control_cohort_without_significant_arrhythmia",
        "outcome": "activated_af_episode_including_boundary_censored_support",
        "coverage": "temporal_cells_with_analysis_including_indeterminate",
        "protocol_sha256": frozen["protocol_sha256"], "frozen_temporal_policy": config,
        "model": runner.provenance if runner else None, "inference_batch_size": args.batch_size if runner else None,
        "screening": args.screening, "rr_profile_sha256": rr_profile.version if rr_profile else None,
        "rr_profile": asdict(rr_profile) if rr_profile else None,
        "input_profile": {
            "name": "nsrdb_native_rr" if rr_profile else "nsrdb_native_channel_to_ecgfounder",
            "analyzer_version": ANALYZER_VERSION if rr_profile else None,
            "version": "1.0", "channel": args.channel,
            "native_hz": SAMPLING_HZ, "model_hz": MODEL_HZ if runner else None, "scipy_version": scipy.__version__,
            "resample_ratio": [RESAMPLE_UP, RESAMPLE_DOWN] if runner else None, "left_guard_native_samples": left,
            "right_guard_native_samples": right, "window_seconds": WINDOW_SECONDS, "stride_seconds": STRIDE_SECONDS,
            "allow_wfdb_default_gain": args.allow_wfdb_default_gain,
        },
        "roster_sha256": sha256(raw_roster).hexdigest(), "roster_count": len(roster), "record_count": len(records),
        "full_local_roster": set(selected) == set(roster), "visible_seconds_limit": args.visible_seconds,
        "cohort": {**totals, **rates(totals), "abstention_reasons": dict(reasons)}, "records": records,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", required=True, type=Path, help="directory containing WFDB recordings and RECORDS")
    parser.add_argument("--record", action="append", help="repeat to evaluate a subset of listed recordings")
    parser.add_argument("--channel", choices=CHANNELS, required=True)
    parser.add_argument("--allow-wfdb-default-gain", action="store_true")
    parser.add_argument("--visible-seconds", type=int, help="prefix of each record for an engineering check")
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--screening", choices=("ecgfounder", "rr"), default="ecgfounder")
    parser.add_argument("--rr-profile", type=Path)
    parser.add_argument("--model-manifest", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.output.exists():
            raise ValueError("choose a new NSRDB report path")
        report = evaluate(args)
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(encode(report) + "\n")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
