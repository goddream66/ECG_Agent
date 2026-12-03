"""Offline AF cohort threshold selection and held-out scoring."""

import argparse
import json
from pathlib import Path

from agent.data.adapters.iridia_af import FS, STRIDE_SAMPLES, WINDOW_SAMPLES
from agent.data.assets import sha256
from agent.proactive.event_aggregator import scan_drafts
from agent.proactive.event_detector import AFProfile, assess
from agent.proactive.event_lifecycle import evaluate_drafts
from agent.proactive.temporal_cells import aggregation_row, fuse_cell
from agent.processing.observations import RhythmObservation
from agent.schema import encode, shift, stable_id
from agent.state.temporal_aggregation import seconds
from .cohort_metrics import score_records
from .event_metrics import normalize


ORIGIN = "2000-01-01T00:00:00+00:00"
CONFIG_FIELDS = {
    "score_threshold", "activation_cells", "activation_seconds", "termination_cells", "termination_seconds",
    "known_negative_bridge_seconds",
}
EXPERIMENT_FIELDS = {"dataset_version", "split_id", "split_sha256", "model_sha256", "capture_policy"}


def load_capture(path, expected_split):
    path = Path(path)
    receipt = json.loads(path.with_suffix(path.suffix + ".complete.json").read_text(encoding="utf-8"))
    if receipt.get("sha256") != sha256(path):
        raise ValueError("benchmark capture is incomplete or its checksum has changed")
    with path.open(encoding="utf-8") as file:
        header = json.loads(file.readline())
        records = [json.loads(line) for line in file if line.strip()]
    if (header.get("schema_version") != "1.0" or header.get("split") != expected_split
        or not EXPERIMENT_FIELDS <= header.keys() or not records
        or receipt.get("counts", {}).get("records") != len(records)
        or any(record.get("split") != expected_split for record in records)):
        raise ValueError(f"expected a nonempty {expected_split} cohort capture")
    return header, records


def make_profile(config):
    if config.keys() != CONFIG_FIELDS:
        raise ValueError("invalid temporal policy fields")
    return AFProfile(
        "offline-af-benchmark", "1", config["activation_cells"], config["activation_seconds"],
        config["termination_cells"], config["termination_seconds"], 0,
        mode="score", producer="captured-model", producer_version="1", score_semantics="af_logit",
        score_threshold=config["score_threshold"],
        temporal_cells={"max_bridge_known_negative_seconds": config["known_negative_bridge_seconds"]},
    )


def prediction_record(record, config):
    profile = make_profile(config)
    scope = record["patient_id"], record["record_id"]
    cells = {}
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
        if item["score"] is not None:
            if not end <= item["required_input_end_sample"] <= visible:
                raise ValueError("capture contains evidence beyond the replay watermark")
            scores.append(RhythmObservation(
                stable_id(name, "model"), name, "captured-model", "1", quality, score=item["score"],
                score_semantics="af_logit", required_input_end_sample=item["required_input_end_sample"],
            ))
        window = {
            "window_id": name, "record_id": scope[1], "start": shift(ORIGIN, start / FS),
            "end": shift(ORIGIN, end / FS), "sample_start": start, "sampling_rate_hz": float(FS),
            "time_basis": "shifted", "lead": "I", "stream_segment_id": item["segment"],
            "gap_since": None, "measurement": {"quality": quality},
        }
        assessment = assess(window, scores, profile)
        for cell_end in (start + STRIDE_SAMPLES, end):
            cells.setdefault(cell_end, []).append(assessment)
    return summarize_cells(record, config, profile, scope, cells)


def summarize_cells(record, config, profile, scope, cells):
    watermark = shift(ORIGIN, record["visible_until_sample"] / FS)
    fused = [fuse_cell(scope, profile, shift(ORIGIN, end / FS), cells[end]) | {"cell_version": 1}
             for end in sorted(cells)]
    predicted = []
    if fused:
        drafts, _, _, _ = scan_drafts(
            ((aggregation_row(row), row["stride_samples"]) for row in fused),
            first_window_id=fused[0]["cell_id"], watermark=watermark, complete=True,
            known_negative_bridge=config["known_negative_bridge_seconds"],
        )
        for episode in evaluate_drafts(drafts, profile, watermark=watermark, complete=True):
            if episode["activation_assessment"]["satisfied"]:
                points = {"onset": seconds(ORIGIN, episode["start"])}
                if episode["status"] == "closed":
                    points["termination"] = seconds(ORIGIN, episode["end"])
                predicted.append({
                    "id": episode["member_cell_ids"][0],
                    "intervals": seconds_intervals(episode["support_intervals"]),
                    "censored": episode["left_censored"] or episode["right_censored"],
                    "boundary_semantics": "temporal_cell_support", "boundary_points_seconds": points,
                })
    observed = seconds_intervals((row["start"], row["end"]) for row in fused if row["state"] != "unobservable")
    return {
        "patient_id": scope[0], "record_id": scope[1], "predictions": predicted,
        "references": record["references"], "benchmark_mask": record["benchmark_mask"],
        "system_analysis_eligible": normalize(observed),
    }


def seconds_intervals(intervals):
    return [[seconds(ORIGIN, start), seconds(ORIGIN, end)] for start, end in intervals]


def select_config(capture, candidates, iou_threshold):
    header, records = load_capture(capture, "validation")
    if not candidates:
        raise ValueError("provide prespecified temporal aggregation candidates")
    identities = set()
    scores = []
    for config in candidates:
        key = stable_id(config)
        if key in identities:
            raise ValueError("duplicate candidate configuration")
        identities.add(key)
        metrics = score_records((prediction_record(item, config) for item in records), iou_threshold)
        if metrics["tp"] + metrics["fn"] == 0:
            raise ValueError("validation requires uncensored, independently observable AF reference episodes")
        compact = {name: metrics[name] for name in ("event_f1", "event_ppv", "event_sensitivity", "false_events_per_hour")}
        scores.append({"config": config, "metrics": compact})
    selected = min(scores, key=lambda row: (
        -row["metrics"]["event_f1"], row["metrics"]["false_events_per_hour"], stable_id(row["config"]),
    ))
    frozen = {
        "schema_version": "1.0", "experiment": {key: header[key] for key in EXPERIMENT_FIELDS},
        "selection_criterion": "validation_event_f1_then_false_events_per_hour",
        "validation_capture_sha256": sha256(capture), "iou_threshold": iou_threshold,
        "selected": selected, "candidates": scores,
        "validation_patients": sorted({row["patient_id"] for row in records}),
    }
    return frozen | {"protocol_sha256": stable_id(frozen)}


def load_frozen(path):
    frozen = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    fingerprint = frozen.pop("protocol_sha256", None)
    if frozen.get("schema_version") != "1.0" or fingerprint != stable_id(frozen):
        raise ValueError("benchmark freeze checksum or version does not match")
    make_profile(frozen["selected"]["config"])
    return frozen | {"protocol_sha256": fingerprint}


def held_out_report(capture, frozen, *, bootstrap_iterations=1000, seed=0):
    header, records = load_capture(capture, "test")
    if {key: header[key] for key in EXPERIMENT_FIELDS} != frozen["experiment"]:
        raise ValueError("test capture does not match the frozen model, cohort split and capture policy")
    if header.get("protocol_sha256") != frozen["protocol_sha256"]:
        raise ValueError("the test capture was not bound to this protocol before score acquisition")
    if set(frozen["validation_patients"]).intersection(row["patient_id"] for row in records):
        raise ValueError("the held-out cohort overlaps validation patients")
    selected = frozen["selected"]["config"]
    report = score_records((prediction_record(item, selected) for item in records), frozen["iou_threshold"],
                           bootstrap_iterations=bootstrap_iterations, seed=seed)
    return report | {
        "selection_protocol_sha256": frozen["protocol_sha256"], "test_capture_sha256": sha256(capture),
        "validation_capture_sha256": frozen["validation_capture_sha256"],
        "latency_status": "not_measured_offline_batch_capture",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--capture", type=Path, required=True)
    freeze.add_argument("--candidates", type=Path, required=True)
    freeze.add_argument("--iou-threshold", type=float, required=True)
    test = commands.add_parser("test")
    test.add_argument("--capture", type=Path, required=True)
    test.add_argument("--frozen", type=Path, required=True)
    test.add_argument("--bootstrap-iterations", type=int, default=1000)
    test.add_argument("--seed", type=int, default=0)
    for command in (freeze, test):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            result = select_config(args.capture, json.loads(args.candidates.read_text(encoding="utf-8-sig")),
                                   args.iou_threshold)
        else:
            result = held_out_report(args.capture, load_frozen(args.frozen),
                                     bootstrap_iterations=args.bootstrap_iterations, seed=args.seed)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(encode(result) + "\n")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
