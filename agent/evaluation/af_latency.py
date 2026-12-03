"""Measure detection availability with chronological, guarded IRIDIA replay."""

import argparse
from contextlib import nullcontext
from dataclasses import replace
import json
from math import isfinite
from pathlib import Path
import sqlite3
from time import perf_counter_ns, sleep
from types import SimpleNamespace

import numpy as np

from agent.data.adapters import iridia_af as iridia
from agent.data.assets import sha256
from agent.data.iridia_preprocessed import input_contract, open_preprocessed
from agent.processing.ecgfounder_model import ECGFounderModelManifest
from agent.proactive.event_pipeline import replay_af
from agent.proactive.pipeline import ProactiveEngine
from agent.repositories.af_repository import AFRepository, latest_episodes
from agent.repositories.sqlite_state_repository import StateStore
from agent.schema import MonitoringProfile, encode, now, shift, stable_id, timestamp
from agent.streaming.replay_engine import bind_iridia_source
from agent.streaming.rhythm_replay import advance_iridia_rhythm
from agent.streaming.window_processor import iridia_windows
from agent.training.iridia_examples import load_assignments
from .af_benchmark import ORIGIN, load_frozen, make_profile, seconds_intervals
from .capture_af import benchmark_mask, reference_support, sources, start_runner
from .event_metrics import observable_boundary, score_episodes


class ReplayClock:
    def __init__(self, origin_sample, speed, paced):
        if not isfinite(speed) or speed <= 0:
            raise ValueError("replay speed must be finite and positive")
        self.origin_sample = origin_sample
        self.speed = speed
        self.paced = paced
        self.start_ns = perf_counter_ns()
        self.end_seconds = 0.0

    def arrival(self, sample):
        return (sample - self.origin_sample) / iridia.FS / self.speed

    def begin(self, sample):
        arrival = self.arrival(sample)
        if self.paced:
            wait = arrival - (perf_counter_ns() - self.start_ns) / 1e9
            while wait > 0:
                sleep(wait)
                wait = arrival - (perf_counter_ns() - self.start_ns) / 1e9
        self.step_ns = perf_counter_ns()
        self.step_seconds = ((self.step_ns - self.start_ns) / 1e9 if self.paced
                             else max(arrival, self.end_seconds))

    def elapsed(self, stamp_ns):
        return self.step_seconds + (stamp_ns - self.step_ns) / 1e9

    def event_seconds(self, replay_seconds):
        return self.origin_sample / iridia.FS + replay_seconds * self.speed

    def finish(self, stamp_ns):
        self.end_seconds = self.elapsed(stamp_ns)
        return self.end_seconds


def replay_schedule(record, preprocessing, since, final):
    last_sample = None
    for segment_start, segment_end in record.segments:
        left_limit = max(segment_start, since, iridia.CALIBRATION_SAMPLES)
        right_limit = min(segment_end, final)
        pending = []
        first = iridia.align(left_limit)
        for start in range(first, right_limit - iridia.WINDOW_SAMPLES + 1, iridia.STRIDE_SAMPLES):
            end = start + iridia.WINDOW_SAMPLES
            # The declared right guard can be as long as two stride intervals.
            while pending and pending[0] < end:
                yield pending.pop(0), None
            left, right = preprocessing.input_range(start)
            if pending and pending[0] == end:
                pending.pop(0)
            last_sample = end
            yield end, start
            if left >= left_limit and end < right <= right_limit:
                pending.append(right)
        for sample in pending:
            last_sample = sample
            yield sample, None
    if final != last_sample:
        yield final, None


def distribution(values):
    if not values:
        return {"count": 0, "median": None, "p90": None, "p95": None}
    median, p90, p95 = np.percentile(values, [50, 90, 95]).tolist()
    return {"count": len(values), "median": median, "p90": p90, "p95": p95}


def matched_latency(episodes, timings, references, mask, iou_threshold):
    predictions = [
        {"id": item["event_id"], "intervals": seconds_intervals(item["support_intervals"]),
         "censored": item["left_censored"] or item["right_censored"]}
        for item in episodes if item["activation_assessment"]["satisfied"]
    ]
    matches = score_episodes(predictions, references, mask, iou_threshold)["matches"]
    ref = {item["id"]: item for item in references}
    results = []
    for match in matches:
        onset = observable_boundary(ref[match["reference_id"]], "onset", mask)
        timing = timings.get(match["prediction_id"], {})
        result = dict(match, reference_onset_event_seconds=onset)
        for outcome in ("first_detection", "episode_confirmation", "termination_decision"):
            if outcome in timing:
                result[outcome] = timing[outcome]
            if onset is not None and outcome in timing and outcome != "termination_decision":
                result[outcome + "_latency_seconds"] = timing[outcome]["event_equivalent_seconds"] - onset
        results.append(result)
    return {
        "matches": results, "matched_events": len(matches), "reference_episodes": len(references),
        **{outcome + "_latency_seconds": distribution([
            row[outcome + "_latency_seconds"] for row in results if outcome + "_latency_seconds" in row
        ]) for outcome in ("first_detection", "episode_confirmation")},
    }


def replay_record(store, trace, record, runner, profile, *, since, final, speed, paced, prepared=None):
    args = SimpleNamespace(start=timestamp(ORIGIN), stream="latency-replay", lead="I", unit=runner.manifest.source_waveform_unit)
    scope = (record.patient_id, args.stream)
    source = bind_iridia_source(store, record, scope, args)
    engine = ProactiveEngine(store, MonitoringProfile(stride_seconds=5))
    repository = AFRepository(store)
    clock = ReplayClock(since, speed, paced)
    durations = []
    timings = {}
    last_release = cursor = windows = 0

    def log(data):
        trace.write(encode(data) + "\n")

    def observation_commit(observation, window_end, started, completed, committed):
        required = observation.required_input_end_sample or window_end
        if required > sample or clock.elapsed(committed) < clock.arrival(required):
            raise ValueError("rhythm publication preceded the required input")
        processing_ms = (completed - started) / 1e6
        if observation.score is not None:
            durations.append(processing_ms)
        log({
            "type": "rhythm_observation", "observation_id": observation.observation_id, "status": observation.status,
            "scored": observation.score is not None, "processing_temporal_mode": "bounded_lookahead",
            "preprocessing_in_timed_path": prepared is None,
            "window_end_event_seconds": window_end / iridia.FS, "released_until_sample": sample,
            "left_guard_samples": runner.manifest.preprocessing.left_guard_samples,
            "right_guard_samples": runner.manifest.preprocessing.right_guard_samples,
            "required_input_end_sample": required, "guard_context_used": observation.required_input_end_sample is not None,
            "required_input_end_event_seconds": required / iridia.FS,
            "required_input_end_replay_seconds": clock.arrival(required),
            "processing_completed_replay_seconds": clock.elapsed(completed),
            "evidence_available_replay_seconds": clock.elapsed(committed),
            "evidence_available_at": now(),
            "processing_wall_latency_ms": processing_ms,
        })

    with iridia.open_waveforms(record) as datasets:
        for sample, start in replay_schedule(record, runner.manifest.preprocessing, since, final):
            if sample == last_release:
                continue
            # Stop at the latest real sample when the requested boundary is inside an unknown gap.
            released = max((min(right, sample) for left, right in record.segments if left < sample), default=0)
            if released <= last_release or (not windows and start is None):
                continue
            sample = released
            clock.begin(sample)
            if start is not None:
                window, next_start = next(iridia_windows(record, stream=args.stream, start=args.start, lead=args.lead,
                                                          unit=args.unit, cursor=start, visible_until=sample,
                                                          datasets=datasets))
                if window.sample_start != start or not engine.ingest(window, source=source, cursor=next_start):
                    raise ValueError("latency replay did not commit the next source window")
                windows += 1
            watermark = shift(args.start, sample / iridia.FS)
            with store.transaction(write=True):
                store.record_release(scope, record.record_id, watermark, now())
            advance_iridia_rhythm(store, record, scope, args, sample, runner, datasets,
                                 start_sample=since, final_sample=final, on_commit=observation_commit, prepared=prepared)
            replay_af(store, scope, profile, until=watermark)
            committed = perf_counter_ns()
            committed_at = now()
            replay_seconds = clock.elapsed(committed)
            for row in repository.episode_versions_after(scope, profile.key, cursor):
                cursor = row["sequence"]
                event = json.loads(row["body"])
                version = {
                    "available_at": committed_at, "event_version": event["event_version"],
                    "decision_watermark": watermark, "replay_seconds": replay_seconds,
                    "event_equivalent_seconds": clock.event_seconds(replay_seconds),
                }
                event_timings = timings.setdefault(event["event_id"], {})
                if event["status"] in ("candidate", "active", "closed"):
                    event_timings.setdefault("first_detection", version)
                if event["status"] in ("active", "closed") and event["activation_assessment"]["satisfied"]:
                    event_timings.setdefault("episode_confirmation", version)
                if event["status"] == "closed":
                    event_timings.setdefault("termination_decision", version)
                log({"type": "episode_version", "event_id": event["event_id"], "status": event["status"],
                     "support_start_event_time": event["start"], "support_end_event_time": event["end"], **version})
            last_release = sample
            clock.finish(perf_counter_ns())
    if not windows:
        raise ValueError("latency replay requires at least one complete ECG window")
    # Tail censoring is an offline end-of-record decision. It does not create a timing observation.
    replay_af(store, scope, profile, complete=True)
    episodes = latest_episodes(store, scope, shift(args.start, last_release / iridia.FS), now(), profile_key=profile.key)
    return episodes, timings, {"committed_windows": windows, "scored_windows": len(durations),
                              "processing_wall_latency_ms": distribution(durations),
                              "last_released_sample": last_release}


def run(args):
    frozen = load_frozen(args.frozen)
    experiment = frozen["experiment"]
    split_hash, metadata_hash = sha256(args.split_manifest), sha256(args.metadata)
    split_id, groups = load_assignments(args.split_manifest, args.metadata)
    model = ECGFounderModelManifest.load(args.model_manifest)
    if (experiment["split_id"], experiment["split_sha256"], experiment["model_sha256"], experiment["dataset_version"]) != (
            split_id, split_hash, model.artifact_sha256, iridia.VERSION):
        raise ValueError("latency replay requires the model and patient split from the frozen experiment")
    assignment = next((row for row in groups[args.split] if row.record_id == args.record), None)
    if assignment is None:
        raise ValueError(f"record is outside the declared {args.split} cohort")
    if args.split == "test" and assignment.patient_id in frozen["validation_patients"]:
        raise ValueError("test record overlaps validation patients")
    if model.source_waveform_unit is None or model.score_semantics != "af_logit":
        raise ValueError("latency replay requires the trained AF logit model and waveform unit")
    policy = experiment["capture_policy"]
    runner = start_runner(model, args.device, policy["inference"].get("threads"))
    if runner.producer_version != policy["inference"]["producer_version"]:
        raise ValueError("latency replay requires the model runtime from the frozen experiment")
    record, annotation = sources(args, assignment)
    start = policy["since_seconds"] * iridia.FS
    stop = record.parts[-1].end
    if policy["visible_seconds"] is not None:
        stop = min(stop, policy["visible_seconds"] * iridia.FS)
    producer = runner.producer
    input_sha = stable_id(input_contract(model)) if args.preprocessed else None
    if input_sha != policy.get("preprocessed_input_sha256"):
        raise ValueError("latency replay requires the input mode from the frozen experiment")
    if input_sha is not None:
        producer = f"{producer}:prepared:{input_sha}"
    profile = replace(make_profile(frozen["selected"]["config"]), profile_id="bounded-replay-latency",
                      producer=producer, producer_version=runner.producer_version)
    args.output.mkdir()
    cache = open_preprocessed(args.preprocessed, record, model) if args.preprocessed else nullcontext()
    with StateStore(args.output / "replay.sqlite3") as store, cache as prepared, (args.output / "timing.jsonl").open(
            "x", encoding="utf-8", newline="\n") as trace:
        episodes, timings, report = replay_record(store, trace, record, runner, profile, since=start, final=stop,
                                                 speed=args.speed, paced=args.paced, prepared=prepared)
    if (sha256(args.split_manifest), sha256(args.metadata), sha256(annotation)) != (
            split_hash, metadata_hash, assignment.annotation_sha256):
        raise ValueError("the split, metadata or reference annotation changed during latency replay")
    with iridia.open_waveforms(record) as datasets:
        mask = benchmark_mask(record, datasets, stop, since=start)
    references = reference_support(record, annotation, mask, policy["annotation_tolerance_seconds"])
    result = {
        "schema_version": "1.0", "protocol_sha256": frozen["protocol_sha256"],
        "processing_temporal_mode": "bounded_lookahead",
        "replay_clock": "paced_monotonic" if args.paced else "simulated_arrivals_measured_processing",
        "replay_speed": args.speed, "inference_mode": "single_window", "sample_start": start, "sample_end": stop,
        "preprocessing_in_timed_path": args.preprocessed is None, "preprocessed_input_sha256": input_sha,
        "split": args.split, "patient_id": record.patient_id, "record_id": record.record_id,
        "source_manifest_sha256": record.checksum, "model_runtime": runner.provenance,
        "aggregation_profile_key": profile.key, "timing_sha256": sha256(args.output / "timing.jsonl"),
        **report, **matched_latency(episodes, timings, references, mask, frozen["iou_threshold"]),
    }
    with (args.output / "report.json").open("x", encoding="utf-8") as file:
        file.write(encode(result) + "\n")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("records", "metadata", "split-manifest", "model-manifest", "frozen", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--record", required=True)
    parser.add_argument("--preprocessed", type=Path, help="use previously materialized model inputs")
    parser.add_argument("--split", choices=("validation", "test"), required=True)
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--speed", type=float, default=1)
    parser.add_argument("--paced", action="store_true", help="wait in real time for each scheduled sample release")
    try:
        print(encode(run(parser.parse_args(argv))))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
