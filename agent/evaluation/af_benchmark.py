"""Offline AF cohort threshold selection and held-out scoring."""

import argparse
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from agent.data.adapters.iridia_af import FS, STRIDE_SAMPLES, WINDOW_SAMPLES
from agent.proactive.event_aggregator import build_drafts, scan_drafts
from agent.proactive.event_detector import AFProfile, assess
from agent.proactive.event_lifecycle import evaluate_drafts
from agent.proactive.temporal_cells import aggregation_row, fuse_cell
from agent.processing.observations import RhythmObservation
from agent.schema import encode, shift, stable_id
from agent.state.temporal_aggregation import seconds
from .cohort_metrics import score_records
from .event_metrics import normalize
from .window_metrics import count_windows, summarize_windows


ORIGIN = "2000-01-01T00:00:00+00:00"
CONFIG_FIELDS = {
    "score_threshold", "activation_cells", "activation_seconds", "termination_cells", "termination_seconds",
    "known_negative_bridge_seconds",
}
OPTIONAL_CONFIG_FIELDS = {"activation_coverage", "indeterminate_bridge_seconds", "minimum_episode_duration_seconds"}
EXPERIMENT_FIELDS = {"dataset_version", "split_id", "split_sha256", "model_sha256", "capture_policy"}


class CaptureFile:
    def __init__(self, path, expected_split):
        self.path = Path(path)
        self.split = expected_split
        receipt = self.path.with_suffix(self.path.suffix + ".complete.json")
        self.receipt = json.loads(receipt.read_text(encoding="utf-8"))
        self.checksum = self.receipt["sha256"]
        with self.path.open("rb") as file:
            self.header_line = file.readline()
            self.header = json.loads(self.header_line)
        if (self.header.get("schema_version") != "1.0" or self.header.get("split") != self.split
                or not EXPERIMENT_FIELDS <= self.header.keys()):
            raise ValueError(f"expected a {self.split} cohort capture")

    def records(self):
        """Check the receipt against the same bytes being scored, one record at a time."""
        count = windows = 0
        with self.path.open("rb") as file:
            line = file.readline()
            if line != self.header_line:
                raise ValueError("benchmark capture header changed")
            digest = sha256(line)
            for line in file:
                digest.update(line)
                if not line.strip():
                    continue
                record = json.loads(line)
                if record.get("split") != self.split:
                    raise ValueError(f"expected a {self.split} cohort capture")
                count += 1
                windows += len(record["windows"])
                yield record
        if digest.hexdigest() != self.checksum:
            raise ValueError("benchmark capture is incomplete or its checksum has changed")
        counts = self.receipt["counts"]
        if not count or counts["records"] != count or ("windows" in counts and counts["windows"] != windows):
            raise ValueError("capture record or window count differs from the receipt")


def make_profile(config, *, label_mode=False):
    if not CONFIG_FIELDS <= config.keys() <= CONFIG_FIELDS | OPTIONAL_CONFIG_FIELDS:
        raise ValueError("invalid temporal policy fields")
    return AFProfile(
        "offline-af-benchmark", "1", config["activation_cells"], config["activation_seconds"],
        config["termination_cells"], config["termination_seconds"], 0,
        mode="label" if label_mode else "score", producer="captured-model", producer_version="1",
        score_semantics=None if label_mode else "af_logit",
        score_threshold=None if label_mode else config["score_threshold"],
        activation_coverage=config.get("activation_coverage", 1.0),
        minimum_episode_duration_seconds=config.get("minimum_episode_duration_seconds", 0),
        temporal_cells={
            "max_bridge_known_negative_seconds": config["known_negative_bridge_seconds"],
            "max_bridge_indeterminate_seconds": config.get("indeterminate_bridge_seconds", 0),
        },
    )


def prediction_record(record, config, *, label_mode=False, aggregation="temporal_cell"):
    if aggregation not in ("temporal_cell", "window_support"):
        raise ValueError("unknown aggregation condition")
    profile = make_profile(config, label_mode=label_mode)
    scope = record["patient_id"], record["record_id"]
    cells = {}
    windows = []
    then = None
    visible = record["visible_until_sample"]
    for item in record["windows"]:
        start = item["sample_start"]
        end = start + WINDOW_SAMPLES
        if (type(start) is not int or start < 0 or start % STRIDE_SAMPLES or (then is not None and start <= then)
            or end > visible):
            raise ValueError("capture window is outside the fixed grid, order or replay watermark")
        then = start
        name = stable_id(scope, start)
        quality = item["raw_quality"]
        scores = []
        label = item.get("label")
        if label is not None or item.get("score") is not None or item.get("status") == "failed":
            if not end <= item["required_input_end_sample"] <= visible:
                raise ValueError("capture contains evidence beyond the replay watermark")
            scores.append(RhythmObservation(
                stable_id(name, "model"), name, "captured-model", "1", quality, label=label, score=item.get("score"),
                status=item.get("status", "success"), score_semantics=None if label_mode else "af_logit",
                required_input_end_sample=item["required_input_end_sample"],
            ))
        window = {
            "window_id": name, "record_id": scope[1], "start": shift(ORIGIN, start / FS),
            "end": shift(ORIGIN, end / FS), "sample_start": start, "sampling_rate_hz": float(FS),
            "time_basis": "shifted", "lead": record.get("lead", "I"), "stream_segment_id": item["segment"],
            "gap_since": None, "measurement": {"quality": quality},
        }
        assessment = assess(window, scores, profile)
        if aggregation == "window_support":
            windows.append(assessment)
        else:
            for cell_end in (start + STRIDE_SAMPLES, end):
                cells.setdefault(cell_end, []).append(assessment)
    if aggregation == "window_support":
        return summarize_window_support(record, profile, scope, windows)
    return summarize_cells(record, profile, scope, cells)


def window_support_profile(profile):
    # Use the same time and coverage constraints on the union of window
    # intervals. Cells' counts and bridge settings have no window equivalent.
    return replace(profile, temporal_cells=None, activation_windows=1, termination_windows=1, af_burden=None)


def summarize_window_support(record, profile, scope, windows):
    watermark = shift(ORIGIN, record["visible_until_sample"] / FS)
    policy = window_support_profile(profile)
    drafts = build_drafts(windows, step_by_window={row["window_id"]: STRIDE_SAMPLES for row in windows},
                          watermark=watermark, complete=True)
    episodes = evaluate_drafts(drafts, policy, watermark=watermark, complete=True)
    observed = seconds_intervals((row["start"], row["end"]) for row in windows
                                 if row["status"] in {"candidate", "not_candidate"})
    return _prediction_record(record, scope, episodes, observed, "member_windows")


def summarize_cells(record, profile, scope, cells):
    watermark = shift(ORIGIN, record["visible_until_sample"] / FS)
    fused = [fuse_cell(scope, profile, shift(ORIGIN, end / FS), cells[end]) | {"cell_version": 1}
             for end in sorted(cells)]
    episodes = []
    if fused:
        drafts, _, _, _ = scan_drafts(
            ((aggregation_row(row), row["stride_samples"]) for row in fused),
            first_window_id=fused[0]["cell_id"], watermark=watermark, complete=True,
            known_negative_bridge=profile.temporal_cells.max_bridge_known_negative_seconds,
            indeterminate_bridge=profile.temporal_cells.max_bridge_indeterminate_seconds,
        )
        episodes = evaluate_drafts(drafts, profile, watermark=watermark, complete=True)
    observed = seconds_intervals((row["start"], row["end"]) for row in fused if row["state"] != "unobservable")
    return _prediction_record(record, scope, episodes, observed, "member_cell_ids")


def _prediction_record(record, scope, episodes, observed, identifier):
    predicted = []
    for episode in episodes:
        if episode["activation_assessment"]["satisfied"]:
            points = {"onset": seconds(ORIGIN, episode["start"])}
            if episode["status"] == "closed":
                points["termination"] = seconds(ORIGIN, episode["end"])
            predicted.append({
                "id": episode[identifier][0],
                "intervals": seconds_intervals(episode["support_intervals"]),
                "censored": episode["left_censored"] or episode["right_censored"],
                "boundary_semantics": episode["boundary_semantics"], "boundary_points_seconds": points,
            })
    return {
        "patient_id": scope[0], "record_id": scope[1], "predictions": predicted,
        "references": record["references"], "benchmark_mask": record["benchmark_mask"],
        "system_analysis_eligible": normalize(observed),
    }


def seconds_intervals(intervals):
    return [[seconds(ORIGIN, start), seconds(ORIGIN, end)] for start, end in intervals]


def select_config(capture, candidates, iou_threshold):
    validation = CaptureFile(capture, "validation")
    if not candidates:
        raise ValueError("provide prespecified temporal aggregation candidates")
    identities = set()
    scores = []
    patients = set()
    for config in candidates:
        key = make_profile(config).key
        if key in identities:
            raise ValueError("duplicate candidate configuration")
        identities.add(key)
        metrics = score_records((prediction_record(item, config) for item in validation.records()), iou_threshold)
        patients.update(row["patient_id"] for row in metrics["record_metrics"])
        if metrics["tp"] + metrics["fn"] == 0:
            raise ValueError("validation requires uncensored, independently observable AF reference episodes")
        compact = {name: metrics[name] for name in ("event_f1", "event_ppv", "event_sensitivity", "false_events_per_hour")}
        scores.append({"config": config, "metrics": compact})
    selected = min(scores, key=lambda row: (
        -row["metrics"]["event_f1"], row["metrics"]["false_events_per_hour"], stable_id(row["config"]),
    ))
    frozen = {
        "schema_version": "1.0", "experiment": {key: validation.header[key] for key in EXPERIMENT_FIELDS},
        "selection_criterion": "validation_event_f1_then_false_events_per_hour",
        "validation_capture_sha256": validation.checksum, "iou_threshold": iou_threshold,
        "selected": selected, "candidates": scores, "validation_patients": sorted(patients),
    }
    return frozen | {"protocol_sha256": stable_id(frozen)}


def load_frozen(path):
    frozen = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    fingerprint = frozen.pop("protocol_sha256", None)
    if frozen.get("schema_version") != "1.0" or fingerprint != stable_id(frozen):
        raise ValueError("benchmark freeze checksum or version does not match")
    make_profile(frozen["selected"]["config"])
    return frozen | {"protocol_sha256": fingerprint}


def held_out_report(capture, frozen, *, bootstrap_iterations=1000, seed=0, aggregation="temporal_cell"):
    test = CaptureFile(capture, "test")
    header = test.header
    if {key: header[key] for key in EXPERIMENT_FIELDS} != frozen["experiment"]:
        raise ValueError("test capture does not match the frozen model, cohort split and capture policy")
    if header.get("protocol_sha256") != frozen["protocol_sha256"]:
        raise ValueError("the test capture was not bound to this protocol before score acquisition")
    validation_patients = set(frozen["validation_patients"])
    selected = frozen["selected"]["config"]
    window_totals = Counter()
    window_records = {}

    def predictions():
        for item in test.records():
            if item["patient_id"] in validation_patients:
                raise ValueError("the held-out cohort overlaps validation patients")
            prediction = prediction_record(item, selected, aggregation=aggregation)
            counts = count_windows(item, selected["score_threshold"])
            window_records[item["record_id"]] = summarize_windows(counts)
            window_totals.update(counts)
            yield prediction

    report = score_records(predictions(), frozen["iou_threshold"], bootstrap_iterations=bootstrap_iterations,
                           seed=seed)
    for record in report["record_metrics"]:
        record["window_metrics"] = window_records[record["record_id"]]
    window_summary = summarize_windows(dict(window_totals)) | {
        "label_policy": "complete_window_in_independent_mask_and_uncensored_af_or_outside_all_reference_af",
        "score_threshold": selected["score_threshold"],
    }
    return report | {
        "window_metrics": window_summary,
        "selection_protocol_sha256": frozen["protocol_sha256"], "test_capture_sha256": test.checksum,
        "validation_capture_sha256": frozen["validation_capture_sha256"],
        "latency_status": "not_measured_offline_batch_capture",
    }


def compare_aggregation(capture, frozen, *, bootstrap_iterations=1000, seed=0):
    conditions = ("window_support", "temporal_cell")
    reports = {condition: held_out_report(capture, frozen, bootstrap_iterations=bootstrap_iterations,
                                          seed=seed, aggregation=condition) for condition in conditions}
    if reports[conditions[0]]["test_capture_sha256"] != reports[conditions[1]]["test_capture_sha256"]:
        raise ValueError("capture changed between aggregation conditions")
    return {
        "schema_version": "af-aggregation-comparison-1", "conditions": reports,
        "policy": "same_frozen_scores_and_time_thresholds_window_union_vs_temporal_cells",
        "window_support_config": {"minimum_activation_windows": 1, "minimum_termination_windows": 1,
                                  "bridge_seconds": 0},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--capture", type=Path, required=True)
    freeze.add_argument("--candidates", type=Path, required=True)
    freeze.add_argument("--iou-threshold", type=float, required=True)
    freeze.add_argument("--output", type=Path, required=True)
    for name in ("test", "compare-aggregation"):
        test = commands.add_parser(name)
        test.add_argument("--capture", type=Path, required=True)
        test.add_argument("--frozen", type=Path, required=True)
        test.add_argument("--bootstrap-iterations", type=int, default=1000)
        test.add_argument("--seed", type=int, default=0)
        test.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            result = select_config(args.capture, json.loads(args.candidates.read_text(encoding="utf-8-sig")),
                                   args.iou_threshold)
        else:
            evaluate = compare_aggregation if args.command == "compare-aggregation" else held_out_report
            result = evaluate(args.capture, load_frozen(args.frozen),
                              bootstrap_iterations=args.bootstrap_iterations, seed=args.seed)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(encode(result) + "\n")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
