"""Score guarded ECGFounder inputs and retain their processing evidence."""

from dataclasses import replace

from agent.processing.ecgfounder_preprocessing import MODEL_HZ, MODEL_SAMPLES, prepare_input
from agent.processing.observations import RhythmObservation
from agent.processing.quality import INPUT_DIAGNOSTICS_VERSION, assess_model_input, qualify
from agent.processing.run_trace import processing_run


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
                **{key: provenance[key] for key in ("source_manifest_sha256", "source_binding_sha256")
                   if key in provenance}},
        quality_assessments=[value["quality_assessment_id"] for value in (raw, assessment) if value],
        output_observations=[observation.observation_id], error_code=provenance.get("reason"),
    )
    return replace(observation, provenance=provenance | {"processing_run": run})


def score_samples(samples, unit, runner, fields, provenance, stop):
    calibrated, reason = qualify(samples, unit)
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
