"""Capture model scores and independent IRIDIA masks for offline replay."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from multiprocessing import get_context
from pathlib import Path
import sqlite3

import numpy as np

from agent.data.adapters import iridia_af as iridia
from agent.data.assets import sha256
from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
from agent.processing.ecgfounder_preprocessing import prepare_input
from agent.processing.quality import qualify
from agent.schema import encode
from agent.training.iridia_examples import load_assignments
from .af_benchmark import EXPERIMENT_FIELDS, load_frozen
from .capture_checkpoint import CaptureCheckpoint
from .annotations.iridia_af_annotations import reference_episodes
from .event_metrics import duration, intersection, normalize


def capture_policy(visible_seconds, annotation_tolerance_seconds, since_seconds=0):
    if type(since_seconds) is not int or since_seconds < 0:
        raise ValueError("capture start must be a nonnegative whole second")
    if visible_seconds is not None and (
        type(visible_seconds) is not int or visible_seconds - max(since_seconds, 30) < 10
    ):
        raise ValueError("capture requires at least ten seconds after its start and initial calibration")
    if not np.isfinite(annotation_tolerance_seconds) or annotation_tolerance_seconds < 0:
        raise ValueError("annotation tolerance must be finite and nonnegative")
    return {
        "since_seconds": since_seconds, "visible_seconds": visible_seconds,
        "annotation_tolerance_seconds": annotation_tolerance_seconds,
        "independent_mask": "released_finite_lead_i_excluding_initial_calibration",
        "annotation_outside_tolerance": "exclude_from_pairing_keep_observable_time",
        "left_guard_unavailable": "abstain", "right_guard_unavailable": "abstain",
    }


def benchmark_mask(record, datasets, visible, *, since=0):
    spans = record.spans(max(since, iridia.CALIBRATION_SAMPLES), visible)
    intervals = []
    for span in spans:
        signal = datasets[span["source_file_index"]]
        left = span["source_file_sample_start"]
        right = span["source_file_sample_end"]
        offset = span["stream_sample_start"] - left
        for start in range(left, right, 131072):
            values = signal[start:min(right, start + 131072), 0]
            edges = np.flatnonzero(np.diff(np.r_[False, np.isfinite(values), False]))
            intervals.extend(((offset + start + int(a)) / iridia.FS, (offset + start + int(b)) / iridia.FS)
                             for a, b in zip(edges[::2], edges[1::2]))
    return normalize(intervals)


def reference_support(record, annotation, mask, tolerance):
    references = []
    for item in reference_episodes(record, annotation, duration_tolerance_seconds=tolerance):
        interval = [
            item["stream_sample_start"] / iridia.FS, item["stream_sample_end"] / iridia.FS,
        ]
        projected = list(intersection([interval], mask))
        if projected:
            references.append({
                "id": item["reference_episode_id"],
                "intervals": projected,
                "censored": (item["duration_audit_status"] != "within_tolerance"
                             or duration(projected) + 1e-6 < duration([interval])),
                "duration_audit_status": item["duration_audit_status"],
                "boundary_points_seconds": {"onset": interval[0], "termination": interval[1]},
            })
    return references


def window_scores(record, datasets, runner, visible, unit, batch_size, *, since=0):
    rows, pending, tensors = [], [], []
    prep = runner.manifest.preprocessing

    def flush_batch():
        if tensors:
            inputs = np.stack(tensors)
            for row, score in zip(pending, runner.infer_batch(inputs), strict=True):
                row["score"] = score
            tensors.clear()
            pending.clear()

    for segment_start, segment_end in record.segments:
        context_start = max(segment_start, iridia.CALIBRATION_SAMPLES, since)
        first = iridia.align(context_start)
        limit = min(visible, segment_end)
        starts = range(first, limit - iridia.WINDOW_SAMPLES + 1, iridia.STRIDE_SAMPLES)
        for offset in range(0, len(starts), 256):
            block = starts[offset:offset + 256]
            # Read overlapping windows and their guards from one bounded source block.
            block_start = max(context_start, prep.input_range(block[0])[0])
            block_end = min(limit, prep.input_range(block[-1])[1])
            values = iridia.read_spans(datasets, record.spans(block_start, block_end), "I")
            for start in block:
                end = start + iridia.WINDOW_SAMPLES
                left, right = prep.input_range(start)
                ready = left >= context_start and right <= limit
                core = values[start - block_start:end - block_start]
                _, issue = qualify(core, unit)
                row = {"sample_start": start, "segment": segment_start, "score": None,
                       "required_input_end_sample": right, "raw_quality": "usable" if issue is None else "unusable"}
                rows.append(row)
                if issue is not None or not ready:
                    row["abstention_reason"] = issue or "unavailable_guard"
                    continue
                calibrated, reason = qualify(values[left - block_start:right - block_start], unit)
                if reason is not None:
                    row["abstention_reason"] = reason
                    continue
                tensors.append(prepare_input(calibrated, prep)[0])
                pending.append(row)
                if len(tensors) == batch_size:
                    flush_batch()
    flush_batch()
    return rows


def capture_record(args, record, annotation, runner):
    edge = record.parts[-1].end
    visible = min(edge, args.visible_seconds * iridia.FS) if args.visible_seconds else edge
    since = args.since_seconds * iridia.FS
    with iridia.open_waveforms(record) as datasets:
        mask = benchmark_mask(record, datasets, visible, since=since)
        windows = window_scores(record, datasets, runner, visible, runner.manifest.source_waveform_unit,
                                args.batch_size, since=since)
    if not mask:
        raise ValueError(f"independent mask is empty for {record.record_id}")
    return {
        "split": args.split, "patient_id": record.patient_id, "record_id": record.record_id,
        "record_manifest_sha256": record.checksum, "visible_until_sample": visible,
        "benchmark_mask": mask, "windows": windows,
        "references": reference_support(record, annotation, mask, args.annotation_tolerance_seconds),
    }


def sources(args, assignment):
    directory = args.records / assignment.record_id
    record = iridia.manifest(directory, args.metadata, assignment.record_id)
    if record.patient_id != assignment.patient_id:
        raise ValueError(f"patient mismatch for {assignment.record_id}")
    annotation = directory / f"{assignment.record_id}_ecg_labels.csv"
    if sha256(annotation) != assignment.annotation_sha256:
        raise ValueError(f"annotation hash changed for {assignment.record_id}")
    return record, annotation


def collect_record(args, record, annotation, runner, assignment):
    row = capture_record(args, record, annotation, runner)
    if sha256(annotation) != assignment.annotation_sha256:
        raise ValueError(f"annotation changed during capture for {assignment.record_id}")
    return row


def start_runner(model, device, threads):
    runner = ECGFounderRunner(model, device)
    if threads is not None:
        runner.torch.set_num_threads(threads)
    return runner


def init_worker(model, device, threads, devices, producer_version):
    global worker_runner
    if devices is not None:
        import torch
        torch.cuda.set_device(devices.get(timeout=30))
    worker_runner = start_runner(model, device, threads)
    if worker_runner.producer_version != producer_version:
        raise ValueError("parallel capture workers require the same model and compute runtime")


def capture_in_worker(args, record, annotation, assignment):
    return collect_record(args, record, annotation, worker_runner, assignment)


def collect_cohort(args, assignments, runner, checkpoint):
    if args.workers == 1:
        for assignment in assignments:
            record, annotation = sources(args, assignment)
            if not checkpoint.contains(record.record_id, record.checksum):
                checkpoint.save(collect_record(args, record, annotation, runner, assignment))
        return
    context = get_context("spawn")
    devices = None
    if args.device == "cuda":
        if args.workers > runner.torch.cuda.device_count():
            raise ValueError("parallel CUDA capture requires one visible GPU per worker")
        devices = context.Queue()
        for index in range(args.workers):
            devices.put(index)
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=context, initializer=init_worker,
                             initargs=(runner.manifest, args.device, args.inference_threads, devices,
                                       runner.producer_version)) as pool:
        # Inspect inputs before reusing a stored result, including after an interruption.
        futures = set()
        for assignment in assignments:
            record, annotation = sources(args, assignment)
            if not checkpoint.contains(record.record_id, record.checksum):
                futures.add(pool.submit(capture_in_worker, args, record, annotation, assignment))
            # Commit ready records while inspecting the remaining input files.
            for task in tuple(futures):
                if task.done():
                    checkpoint.save(task.result())
                    futures.remove(task)
        for task in as_completed(futures):
            checkpoint.save(task.result())
            futures.remove(task)


def capture(args):
    if type(args.batch_size) is not int or not 1 <= args.batch_size <= 256:
        raise ValueError("batch size must be between 1 and 256")
    if args.workers < 1 or (args.inference_threads is not None and args.inference_threads < 1):
        raise ValueError("workers and inference threads must be positive")
    if args.workers > 1 and args.inference_threads is None:
        raise ValueError("parallel capture requires explicit --inference-threads")
    model = ECGFounderModelManifest.load(args.model_manifest)
    if model.source_waveform_unit is None or model.score_semantics != "af_logit":
        raise ValueError("benchmark capture requires trained AF logits with a declared source waveform unit")
    split_hash, metadata_hash = sha256(args.split_manifest), sha256(args.metadata)
    split_id, groups = load_assignments(args.split_manifest, args.metadata)
    policy = capture_policy(args.visible_seconds, args.annotation_tolerance_seconds, args.since_seconds)
    runner = start_runner(model, args.device, args.inference_threads)
    policy["inference"] = {"producer_version": runner.producer_version, "batch_size": args.batch_size}
    if args.inference_threads is not None:
        policy["inference"]["threads"] = args.inference_threads
    meta = {
        "schema_version": "1.0", "dataset_version": iridia.VERSION, "split": args.split,
        "split_id": split_id, "split_sha256": split_hash,
        "model_sha256": model.artifact_sha256, "capture_policy": policy,
    }
    if args.split == "test":
        if not args.frozen:
            raise ValueError("test capture requires an existing validation freeze")
        frozen = load_frozen(args.frozen)
        if {key: meta[key] for key in EXPERIMENT_FIELDS} != frozen["experiment"]:
            raise ValueError("test capture policy differs from the validation freeze")
        meta["protocol_sha256"] = frozen["protocol_sha256"]
    meta["capture_model_runtime"] = runner.provenance
    assignments = groups[args.split]
    records = [item.record_id for item in assignments]
    with closing(CaptureCheckpoint(args.output, meta, records)) as checkpoint:
        collect_cohort(args, assignments, runner, checkpoint)
        if sha256(args.split_manifest) != split_hash or sha256(args.metadata) != metadata_hash:
            raise ValueError("split or source metadata changed during capture")
        totals = checkpoint.finish()
    return {"capture": str(args.output), **totals}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("records", "metadata", "split-manifest", "model-manifest", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--split", choices=("validation", "test"), required=True)
    parser.add_argument("--frozen", type=Path)
    parser.add_argument("--since-seconds", type=int, default=0, help="inclusive record-relative capture start")
    parser.add_argument("--visible-seconds", type=int, help="exclusive record-relative capture end")
    parser.add_argument("--annotation-tolerance-seconds", required=True, type=float)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--workers", type=int, default=1, help="parallel record workers (one visible GPU per CUDA worker)")
    parser.add_argument("--inference-threads", type=int, help="PyTorch CPU threads per worker")
    args = parser.parse_args(argv)
    try:
        result = capture(args)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(encode(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
