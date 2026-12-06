"""Measure detection availability with chronological, guarded IRIDIA replay."""

import argparse
from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict, replace
import json
from math import isfinite
from pathlib import Path
import sqlite3
from time import perf_counter_ns, sleep
from types import SimpleNamespace

from agent.data.adapters import iridia_af as iridia
from agent.data.assets import sha256
from agent.data.iridia_preprocessed import input_contract, open_preprocessed
from agent.processing.ecgfounder_model import ECGFounderModelManifest
from agent.processing.rr_rhythm import RRProfile
from agent.streaming.rr_screening import FUSION_POLICIES, commit_rr, commit_fusion, fusion_identity
from agent.proactive.event_detector import assess
from agent.proactive.event_pipeline import replay_af
from agent.proactive.pipeline import ProactiveEngine
from agent.repositories.af_repository import AFRepository, latest_episodes
from agent.repositories.sqlite_state_repository import StateStore
from agent.schema import MonitoringProfile, encode, now, shift, stable_id, timestamp
from agent.streaming.replay_engine import bind_iridia_source
from agent.streaming.rhythm_replay import advance_iridia_rhythm
from agent.streaming.window_processor import iridia_windows
from agent.training.iridia_examples import load_assignments
from .af_alert_metrics import PROTOCOL as ALERT_METRICS_PROTOCOL, detection_confusion, iridia_alert_windows, score_alert_windows
from .af_benchmark import ORIGIN, load_frozen, make_profile, seconds_intervals, window_support_profile
from .af_monitoring import commit_outputs, distribution, evaluation_rules, summarize_monitoring
from .af_screening_comparison import committed_windows, compare_screening
from .capture_af import benchmark_mask, reference_support, sources, start_runner
from .event_metrics import observable_boundary, score_episodes
from .window_metrics import count_windows, summarize_windows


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


def screening_event_metrics(episodes, references, mask, iou_threshold):
    predictions = [
        {"id": event["event_id"], "intervals": seconds_intervals(event["support_intervals"]),
         "censored": event["left_censored"] or event["right_censored"]}
        for event in episodes if event["activation_assessment"]["satisfied"]
    ]
    return score_episodes(predictions, references, mask, iou_threshold)


def replay_record(store, trace, record, runner, profile, *, since, final, speed, paced, prepared=None,
                  monitoring_rules=None, evidence_file=None, model=None, rr_profile=None, model_threshold=None,
                  fusion_policy="or", memory_model="vitalagent"):
    model = runner.manifest if runner is not None else model
    args = SimpleNamespace(start=timestamp(ORIGIN), stream="latency-replay", lead="I", unit=model.source_waveform_unit)
    scope = (record.patient_id, args.stream)
    source = bind_iridia_source(store, record, scope, args)
    engine = ProactiveEngine(store, MonitoringProfile(stride_seconds=5, memory_model=memory_model))
    repository = AFRepository(store)
    clock = ReplayClock(since, speed, paced)
    durations = []
    timings = {}
    actions = []
    screening_rows = []
    screening_reasons = Counter()
    last_release = cursor = windows = 0

    def log(data):
        trace.write(encode(data) + "\n")

    def record_action(stage, replay_seconds, **fields):
        row = {"stage": stage, "replay_seconds": replay_seconds,
               "event_equivalent_seconds": clock.event_seconds(replay_seconds),
               "released_until_sample": sample, **fields}
        actions.append(row)
        log({"type": "monitoring_action", **row})

    def screening_commit(observation, window_end, committed):
        if observation.producer != profile.producer:
            return
        reason = (observation.provenance or {}).get("reason")
        if reason:
            screening_reasons[reason] += 1
        window = json.loads(store.window(observation.window_id)["body"])
        status = assess(window, (observation,), profile)["status"] if monitoring_rules else None
        screening_rows.append({
            "sample_start": window["sample_start"], "score": observation.score, "label": observation.label,
            "raw_quality": window["measurement"].get("raw_quality_status", window["measurement"]["quality"]),
            "monitoring_positive": {"candidate": True, "not_candidate": False}.get(status),
        })
        positive = (observation.label == "AF_suspected" if profile.mode == "label" else
                    observation.score is not None and observation.score >= profile.score_threshold)
        log({"type": "screening_decision", "window_id": observation.window_id,
             "observation_id": observation.observation_id, "producer": observation.producer,
             "status": observation.status, "label": observation.label, "reason": reason,
             "evidence_available_replay_seconds": clock.elapsed(committed)})
        if monitoring_rules and observation.status == "success" and observation.quality == "usable" and positive:
            record_action("detection", clock.elapsed(committed), observation_id=observation.observation_id,
                          window_end_event_seconds=window_end / iridia.FS)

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
            "left_guard_samples": model.preprocessing.left_guard_samples,
            "right_guard_samples": model.preprocessing.right_guard_samples,
            "required_input_end_sample": required, "guard_context_used": observation.required_input_end_sample is not None,
            "required_input_end_event_seconds": required / iridia.FS,
            "required_input_end_replay_seconds": clock.arrival(required),
            "processing_completed_replay_seconds": clock.elapsed(completed),
            "evidence_available_replay_seconds": clock.elapsed(committed),
            "evidence_available_at": now(),
            "processing_wall_latency_ms": processing_ms,
        })

        screening_commit(observation, window_end, committed)
        if rr_profile:
            window = json.loads(store.window(observation.window_id)["body"])
            branches = {row["producer"]: row for row in repository.rhythm_versions(observation.window_id, watermark)}
            with store.transaction(write=True):
                _, fused = commit_fusion(store, scope, window, branches[rr_profile.producer("native")],
                                         branches[observation.producer], producer=profile.producer,
                                         version=profile.producer_version, threshold=model_threshold,
                                         policy=fusion_policy)
            screening_commit(fused, window_end, perf_counter_ns())

    with iridia.open_waveforms(record) as datasets:
        for sample, start in replay_schedule(record, model.preprocessing, since, final):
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
                if rr_profile:
                    body = json.loads(store.window(window.window_id)["body"])
                    with store.transaction(write=True):
                        _, observation = commit_rr(store, scope, body, rr_profile, "native", now())
                    screening_commit(observation, window.sample_end, perf_counter_ns())
            watermark = shift(args.start, sample / iridia.FS)
            with store.transaction(write=True):
                store.record_release(scope, record.record_id, watermark, now())
            if runner is not None:
                advance_iridia_rhythm(store, record, scope, args, sample, runner, datasets,
                                     start_sample=since, final_sample=final, on_commit=observation_commit, prepared=prepared)
            replay_af(store, scope, profile, until=watermark)
            committed = perf_counter_ns()
            committed_at = now()
            replay_seconds = clock.elapsed(committed)
            versions = repository.episode_versions_after(scope, profile.key, cursor)
            previous_cursor = cursor
            for row in versions:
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
                    if monitoring_rules and "episode_confirmation" not in event_timings:
                        record_action("confirmation", replay_seconds, event_id=event["event_id"],
                                      event_version=event["event_version"])
                    event_timings.setdefault("episode_confirmation", version)
                if event["status"] == "closed":
                    event_timings.setdefault("termination_decision", version)
                log({"type": "episode_version", "event_id": event["event_id"], "status": event["status"],
                     "support_start_event_time": event["start"], "support_end_event_time": event["end"], **version})
            if monitoring_rules and cursor != previous_cursor:
                alerts, alert_stamp, reports = commit_outputs(store, scope, monitoring_rules)
                for alert in alerts:
                    ref, = alert.evidence_refs
                    report = reports.get((ref["event_id"], ref["event_version"]))
                    if report is not None:
                        report["replay_seconds"] = clock.elapsed(report.pop("completed_stamp"))
                        evidence_file.write(encode({
                            "alert_id": alert.alert_id, **ref, "report": report.pop("evidence_report"),
                        }) + "\n")
                        log({"type": "evidence_report", **ref, **report})
                    record_action("alert", clock.elapsed(alert_stamp), alert_id=alert.alert_id,
                                  alert_available_at=alert.available_at, report=report, **ref)
            last_release = sample
            clock.finish(perf_counter_ns())
    if not windows:
        raise ValueError("latency replay requires at least one complete ECG window")
    # Tail censoring is an offline end-of-record decision. It does not create a timing observation.
    replay_af(store, scope, profile, complete=True)
    episodes = latest_episodes(store, scope, shift(args.start, last_release / iridia.FS), now(), profile_key=profile.key)
    return episodes, timings, actions, screening_rows, {"committed_windows": windows, "scored_windows": len(durations),
                                        "screening_reasons": dict(screening_reasons),
                                        "processing_wall_latency_ms": distribution(durations),
                                        "last_released_sample": last_release}


def run(args):
    paired = getattr(args, "compare_screening", False)
    fusion_policy = getattr(args, "fusion_policy", "or")
    snapshot_evidence = getattr(args, "snapshot_evidence", "anchors")
    memory_model = getattr(args, "memory_model", "vitalagent")
    if fusion_policy != "or" and args.screening != "fusion":
        raise ValueError("alternative fusion policies require --screening fusion")
    if paired and (args.screening != "fusion" or fusion_policy != "or"):
        raise ValueError("paired screening capture requires --screening fusion with the OR policy")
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
    rr_profile = None
    if args.screening != "ecgfounder":
        rr_profile = RRProfile(**json.loads(args.rr_profile.read_text(encoding="utf-8-sig"))) if args.rr_profile else RRProfile()
    elif args.rr_profile:
        raise ValueError("--rr-profile requires RR or fusion screening")
    if args.screening == "rr" and args.preprocessed:
        raise ValueError("RR-only replay uses native ECG measurements, with no model cache")
    runner = start_runner(model, args.device, policy["inference"].get("threads")) if args.screening != "rr" else None
    if runner is not None and runner.producer_version != policy["inference"]["producer_version"]:
        raise ValueError("latency replay requires the model runtime from the frozen experiment")
    record, annotation = sources(args, assignment)
    start = policy["since_seconds"] * iridia.FS
    stop = record.parts[-1].end
    if policy["visible_seconds"] is not None:
        stop = min(stop, policy["visible_seconds"] * iridia.FS)
    replay_start = getattr(args, "replay_start_seconds", None)
    if replay_start is not None:
        if not start <= replay_start * iridia.FS < stop:
            raise ValueError("replay-start-seconds must be inside the frozen range")
        start = replay_start * iridia.FS
    replay_seconds = getattr(args, "replay_seconds", None)
    if replay_seconds is not None:
        if replay_seconds < ALERT_METRICS_PROTOCOL["window_seconds"]:
            raise ValueError("replay-seconds must be at least 10")
        stop = min(stop, start + replay_seconds * iridia.FS)
    producer = runner.producer if runner is not None else rr_profile.producer("native")
    producer_version = runner.producer_version if runner is not None else rr_profile.version
    input_sha = stable_id(input_contract(model)) if args.preprocessed else None
    if runner is not None and input_sha != policy.get("preprocessed_input_sha256"):
        raise ValueError("latency replay requires the input mode from the frozen experiment")
    if input_sha is not None:
        producer = f"{producer}:prepared:{input_sha}"
    selected = frozen["selected"]["config"]
    model_identity = producer, producer_version
    if args.screening == "fusion":
        producer, producer_version = fusion_identity(rr_profile.producer("native"), producer, producer_version,
                                                     selected["score_threshold"], fusion_policy)
    profile = replace(make_profile(selected, label_mode=rr_profile is not None), profile_id="bounded-replay-latency",
                      producer=producer, producer_version=producer_version)
    aggregation = getattr(args, "aggregation", "temporal_cell")
    if aggregation == "window_support":
        profile = window_support_profile(profile)
    rules = evaluation_rules() if args.monitoring_workflow else None
    args.output.mkdir()
    cache = open_preprocessed(args.preprocessed, record, model) if args.preprocessed else nullcontext()
    evidence_path = args.output / "evidence-reports.jsonl"
    evidence_output = evidence_path.open("x", encoding="utf-8", newline="\n") if rules else nullcontext()
    with evidence_output as evidence_file, StateStore(args.output / "replay.sqlite3",
            snapshot_evidence=snapshot_evidence) as store, cache as prepared, (
            args.output / "timing.jsonl").open("x", encoding="utf-8", newline="\n") as trace:
        episodes, timings, actions, screening_rows, report = replay_record(
            store, trace, record, runner, profile, since=start, final=stop,
            speed=args.speed, paced=args.paced, prepared=prepared, monitoring_rules=rules, evidence_file=evidence_file,
            model=model, rr_profile=rr_profile, model_threshold=selected["score_threshold"],
            fusion_policy=fusion_policy, memory_model=memory_model,
        )
        if paired:
            cutoff = now()
            event_watermark = shift(ORIGIN, report["last_released_sample"] / iridia.FS)
            producers = {"rr": (rr_profile.producer("native"), rr_profile.version), "ecgfounder": model_identity,
                         "fusion": (producer, producer_version)}
            with store.transaction():
                paired_windows = list(committed_windows(store, (record.patient_id, "latency-replay"), record.record_id,
                                                        event_watermark, cutoff, producers))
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
        "replay_speed": args.speed, "inference_mode": "single_window" if runner is not None else None,
        "sample_start": start, "sample_end": stop,
        "preprocessing_in_timed_path": args.preprocessed is None, "preprocessed_input_sha256": input_sha,
        "split": args.split, "patient_id": record.patient_id, "record_id": record.record_id,
        "source_manifest_sha256": record.checksum, "model_runtime": runner.provenance if runner is not None else None,
        "screening": args.screening, "producer": producer, "producer_version": producer_version,
        "fusion_policy": fusion_policy if args.screening == "fusion" else None,
        "snapshot_evidence": snapshot_evidence,
        "memory_model": memory_model,
        "aggregation": aggregation,
        "rr_profile_sha256": rr_profile.version if rr_profile else None,
        "rr_profile": asdict(rr_profile) if rr_profile else None,
        "window_metrics": summarize_windows(count_windows(
            {"windows": screening_rows, "benchmark_mask": mask, "references": references},
            selected["score_threshold"], label_mode=rr_profile is not None,
        )),
        "screening_event_metrics": screening_event_metrics(episodes, references, mask, frozen["iou_threshold"]),
        "aggregation_profile_key": profile.key, "timing_sha256": sha256(args.output / "timing.jsonl"),
        **report,
    }
    if paired:
        capture = {
            "schema_version": "af-committed-screening-1", "protocol_sha256": frozen["protocol_sha256"],
            "patient_id": record.patient_id, "record_id": record.record_id, "visible_until_sample": report["last_released_sample"],
            "benchmark_mask": mask, "references": references, "event_watermark": event_watermark,
            "knowledge_cutoff": cutoff, "producers": producers, "windows": paired_windows,
        }
        comparison = compare_screening(capture, selected, frozen["iou_threshold"])
        capture_path = args.output / "screening-comparison-capture.json"
        with capture_path.open("x", encoding="utf-8") as file:
            file.write(encode(capture) + "\n")
        result["paired_screening_comparison"] = comparison | {"capture_sha256": sha256(capture_path)}
    boundary = matched_latency(episodes, timings, references, mask, frozen["iou_threshold"])
    if rules is None:
        result.update(boundary)
    else:
        alert_windows, outside = iridia_alert_windows(
            screening_rows, actions, references, mask,
            since=max(start, iridia.CALIBRATION_SAMPLES), until=stop,
            scope=(record.patient_id, record.record_id), mode=args.screening,
        )
        alert_log = args.output / "af-alert-windows.jsonl"
        with alert_log.open("x", encoding="utf-8", newline="\n") as file:
            file.write(encode({"record_type": "run_start", "settings": {"dataset": "IRIDIA-AF"}, "llm_enabled": False}) + "\n")
            for window in alert_windows:
                file.write(encode(window) + "\n")
            file.write(encode({"record_type": "run_complete", "windows_written": len(alert_windows)}) + "\n")
        result.update({
            "primary_alert_metrics": {"protocol": ALERT_METRICS_PROTOCOL, **score_alert_windows(alert_windows),
                                      "detection_confusion": detection_confusion(alert_windows),
                                      "reference_grid_sha256": stable_id(
                                          [(item["offset_s"], item["truth_label"]) for item in alert_windows]
                                      ),
                                      "unattributed_actions": outside, "window_log_sha256": sha256(alert_log)},
            "monitoring_workflow": {
                "rule_set_sha256": rules.content_hash, "alert_delivery_mode": "internal_only",
                "evidence_reports_sha256": sha256(evidence_path),
                "attribution": "decision_availability_inside_half_open_observable_reference_intervals",
                **summarize_monitoring(actions, references, mask),
            },
            "episode_boundary_diagnostics": boundary,
        })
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
    parser.add_argument("--screening", choices=("ecgfounder", "rr", "fusion"), default="ecgfounder",
                        help="select the frozen model, independent RR evidence, or fusion")
    parser.add_argument("--fusion-policy", choices=FUSION_POLICIES, default="or")
    parser.add_argument("--snapshot-evidence", choices=("full", "anchors"), default="anchors",
                        help="retain full snapshot evidence links or only links to anchor windows")
    parser.add_argument("--memory-model", choices=("vitalagent", "legacy"), default="vitalagent")
    parser.add_argument("--rr-profile", type=Path)
    parser.add_argument("--replay-start-seconds", type=int, help="start later within the frozen range for a matched pilot")
    parser.add_argument("--replay-seconds", type=int, help="cap replay length for a matched pilot; never extends the frozen range")
    parser.add_argument("--aggregation", choices=("temporal_cell", "window_support"), default="temporal_cell",
                        help="select the event policy for the chronological replay")
    parser.add_argument("--compare-screening", action="store_true",
                        help="freeze committed RR, model and OR outputs and score on the same windows")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--speed", type=float, default=1)
    parser.add_argument("--monitoring-workflow", action="store_true",
                        help="evaluate internal AF alerts and evidence reports during replay")
    parser.add_argument("--paced", action="store_true", help="wait in real time for each scheduled sample release")
    try:
        print(encode(run(parser.parse_args(argv))))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
