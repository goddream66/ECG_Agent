"""Replay a separately checkpointed rhythm path from committed IRIDIA windows."""

from bisect import bisect_right
from contextlib import nullcontext
from dataclasses import replace
import json
from time import perf_counter_ns

from agent.data.adapters import iridia_af as iridia
from agent.data.iridia_preprocessed import input_contract, open_preprocessed
from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
from agent.processing.ecgfounder_preprocessing import MODEL_HZ, MODEL_SAMPLES, prepare_input
from agent.processing.observations import RhythmObservation
from agent.processing.quality import INPUT_DIAGNOSTICS_VERSION, assess_model_input, qualify
from agent.processing.run_trace import processing_run
from agent.repositories.af_repository import import_observation
from agent.schema import now, shift, stable_id


def replay_iridia_rhythm(store, record, scope, args, visible_until):
    if args.lead != "I":
        raise ValueError("the IRIDIA ECGFounder profile requires Lead I")
    manifest = ECGFounderModelManifest.load(args.rhythm_model_manifest)
    if manifest.source_waveform_unit is not None and manifest.source_waveform_unit != args.unit:
        raise ValueError("the replay waveform unit must match the model training manifest")
    runner = ECGFounderRunner(manifest, args.rhythm_device)
    preprocessed = getattr(args, "rhythm_preprocessed", None)
    cache = open_preprocessed(preprocessed, record, manifest) if preprocessed else nullcontext()
    with iridia.open_waveforms(record) as datasets, cache as prepared:
        return advance_iridia_rhythm(store, record, scope, args, visible_until, runner, datasets, prepared=prepared)


def advance_iridia_rhythm(store, record, scope, args, visible_until, runner, datasets, *,
                          start_sample=0, final_sample=None, on_commit=None, prepared=None):
    """Drain ready committed windows using an already-open, bounded replay source."""
    manifest = runner.manifest
    segments = record.segments
    starts = [start for start, _ in segments]
    producer, version = runner.producer, runner.producer_version
    model_provenance = runner.provenance
    checksum = record.checksum
    input_identity = []
    if prepared is not None:
        input_identity = [stable_id(input_contract(manifest))]
        producer = f"{producer}:prepared:{input_identity[0]}"
    source = stable_id("iridia-rhythm-checkpoint", scope, checksum, producer, version)
    cursor = store.checkpoint(scope, source)
    report = {"producer": producer, "producer_version": version, "score_semantics": manifest.score_semantics,
              "published": 0, "scored": 0, "failed": 0, "unavailable": 0, "awaiting_guard": False}
    while True:
        first_end = shift(args.start, (cursor + iridia.WINDOW_SAMPLES) / iridia.FS)
        last_end = shift(args.start, visible_until / iridia.FS)
        rows = store.record_windows(scope, record.record_id, first_end, last_end, limit=128)
        if not rows:
            return report
        for row in rows:
            window = json.loads(row["body"])
            first = window["sample_start"]
            end = window["sample_end"]
            start_guard, end_guard = manifest.preprocessing.input_range(first)
            segment_start, segment_end = segments[bisect_right(starts, first) - 1]
            left_limit = max(iridia.CALIBRATION_SAMPLES, segment_start, start_sample)
            right_limit = segment_end if final_sample is None else min(segment_end, final_sample)
            span_allowed = left_limit <= start_guard and end_guard <= right_limit
            if span_allowed and end_guard > visible_until:
                report["awaiting_guard"] = True
                return report
            fields = {
                "observation_id": stable_id("ecgfounder-af-rhythm", window["window_id"], producer, version),
                "window_id": window["window_id"], "producer": producer, "producer_version": version,
            }
            provenance = {
                "model": model_provenance, "window_sample_interval": [first, end],
                "requested_sample_interval": [start_guard, end_guard],
                "source_manifest_sha256": checksum,
                **({"preprocessed_input_sha256": input_identity[0]} if input_identity else {}),
            }
            started_at = now()
            started = perf_counter_ns() if on_commit else None
            if span_allowed and prepared is not None:
                provenance = provenance | {"source_spans": record.spans(start_guard, end_guard),
                                           "required_input_end_sample": end_guard}
                observation = score_prepared_window(prepared, runner, fields, provenance, first, visible_until, start_sample)
            elif span_allowed:
                observation = score_window(record, datasets, runner, window, fields, provenance, start_guard, end_guard)
            else:
                observation = RhythmObservation(
                    **fields, quality="unknown", label="analysis_unavailable",
                    provenance=provenance | {"reason": "guard_crosses_segment_or_calibration_boundary"},
                )
            completed = perf_counter_ns() if on_commit else None
            observation = with_run_trace(observation, window, started_at, now())
            cursor = first + iridia.STRIDE_SAMPLES
            with store.transaction(write=True):
                if store.checkpoint(scope, source) >= cursor:
                    continue
                committed = import_observation(store, scope, observation)
                report["published"] += committed
                store.advance(scope, source, cursor)
                if observation.score is not None:
                    report["scored"] += 1
                elif observation.status == "failed":
                    report["failed"] += 1
                else:
                    report["unavailable"] += 1
            if committed and on_commit:
                on_commit(observation, end, started, completed, perf_counter_ns())


def with_run_trace(observation, window, started_at, completed_at):
    provenance = observation.provenance
    assessment = provenance.get("processed_quality_assessment")
    if assessment:
        assessment = assessment | {"created_at": completed_at}
        provenance = provenance | {"processed_quality_assessment": assessment}
    raw = window["measurement"].get("raw_quality_assessment")
    status = "success" if observation.score is not None else ("failed" if observation.status == "failed" else "rejected")
    source_spans = provenance.get("source_spans", window["source_spans"])
    run = processing_run(
        observation.window_id, lead=window["lead"], tool_name=observation.producer,
        tool_version=observation.producer_version, config_version=INPUT_DIAGNOSTICS_VERSION,
        started_at=started_at, completed_at=completed_at, status=status,
        inputs={"record_id": window["record_id"], "stream_id": window["stream_id"],
                "source_sample_interval": provenance["window_sample_interval"],
                "requested_input_interval": provenance["requested_sample_interval"],
                "sampling_rate_hz": window["sampling_rate_hz"], "source_unit": window["unit"],
                "source_asset_ids": list(dict.fromkeys(span["source_asset_id"] for span in source_spans)),
                "source_manifest_sha256": provenance["source_manifest_sha256"]},
        quality_assessments=[value["quality_assessment_id"] for value in (raw, assessment) if value],
        output_observations=[observation.observation_id], error_code=provenance.get("reason"),
    )
    return replace(observation, provenance=provenance | {"processing_run": run})


def score_window(record, datasets, runner, window, fields, provenance, start, stop):
    spans = record.spans(start, stop)
    provenance = provenance | {"source_spans": spans, "required_input_end_sample": stop}
    if sum(span["stream_sample_end"] - span["stream_sample_start"] for span in spans) != stop - start:
        raise ValueError("model input spans do not cover the declared guards")
    samples = iridia.read_spans(datasets, spans, window["lead"])
    calibrated, reason = qualify(samples, window["unit"])
    if reason is not None:
        return RhythmObservation(
            **fields, quality="unusable", label="analysis_unavailable", required_input_end_sample=stop,
            provenance=provenance | {"reason": reason},
        )
    try:
        inputs = prepare_input(calibrated, runner.manifest.preprocessing)
    except (ValueError, RuntimeError, FloatingPointError) as exc:
        return RhythmObservation(
            **fields, quality="unknown", status="failed", required_input_end_sample=stop,
            provenance=provenance | {"reason": "model_processing_failed", "error_type": type(exc).__name__},
        )
    return score_model_input(inputs, runner, fields, provenance, stop)



def score_prepared_window(prepared, runner, fields, provenance, start, visible, since):
    row, inputs = prepared.window(start, visible=visible, since=since)
    stop = row["required_input_end_sample"]
    if inputs is None:
        reason = row["abstention_reason"]
        return RhythmObservation(
            **fields, quality="unusable", label="analysis_unavailable", required_input_end_sample=stop,
            provenance=provenance | {"reason": reason},
        )
    return score_model_input(inputs.reshape(1, *inputs.shape), runner, fields, provenance, stop)


def score_model_input(inputs, runner, fields, provenance, stop):
    assessment = assess_model_input(
        inputs, window_id=fields["window_id"], producer=fields["producer"], lead="I", fs=MODEL_HZ,
        expected_shape=(1, 1, MODEL_SAMPLES), source_interval=provenance["window_sample_interval"],
    )
    provenance = provenance | {"processed_quality_assessment": assessment}
    if not assessment["analysis_allowed"]:
        return RhythmObservation(
            **fields, quality="unusable", label="analysis_unavailable", required_input_end_sample=stop,
            provenance=provenance | {"reason": assessment["issues"][0]},
        )
    try:
        score = runner.infer(inputs)
    except (ValueError, RuntimeError, FloatingPointError) as exc:
        return RhythmObservation(
            **fields, quality="unknown", status="failed", required_input_end_sample=stop,
            provenance=provenance | {"reason": "model_processing_failed", "error_type": type(exc).__name__},
        )
    return RhythmObservation(
        **fields, quality="usable", score=score, score_semantics=runner.manifest.score_semantics,
        required_input_end_sample=stop, provenance=provenance,
    )
