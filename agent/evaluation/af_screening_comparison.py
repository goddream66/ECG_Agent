"""Compare committed screening producers over an identical IRIDIA window grid."""

import json

from agent.processing.rr_rhythm import UNAVAILABLE
from agent.repositories.af_repository import AFRepository
from agent.streaming.rr_screening import model_branch
from .af_benchmark import prediction_record
from .event_metrics import score_episodes
from .window_metrics import count_windows, summarize_windows


CONDITIONS = ("rr", "ecgfounder", "fusion")
_OBSERVATION_FIELDS = (
    "observation_id", "producer", "producer_version", "label", "score", "score_semantics",
    "quality", "status", "available_at", "required_input_end_sample",
)


def committed_windows(store, scope, record_id, until, available_by, producers):
    repository = AFRepository(store)
    after = ""
    while rows := store.screening_windows(scope, after=after, until=until, available_by=available_by):
        after = rows[-1]["end"]
        for row in rows:
            if row["record"] != record_id:
                continue
            window = json.loads(row["body"])
            observations = {(item["producer"], item["producer_version"]): item
                            for item in repository.rhythm_versions(row["id"], until, available_by)}
            branches = {}
            for condition in CONDITIONS:
                observation = observations.get(producers[condition])
                branches[condition] = ({key: observation.get(key) for key in _OBSERVATION_FIELDS}
                                       if observation is not None else None)
            yield {
                "window_id": row["id"], "sample_start": window["sample_start"], "sample_end": window["sample_end"],
                "event_start": window["start"], "event_end": window["end"], "available_at": row["processed"],
                "segment": window["stream_segment_id"],
                "raw_quality": window["measurement"].get("raw_quality_status", window["measurement"]["quality"]),
                "branches": branches,
            }


def _observed_label(condition, branch, threshold):
    if condition == "ecgfounder":
        return model_branch(branch, threshold)
    if branch and branch["status"] == "success" and branch["quality"] == "usable":
        return branch["label"] or UNAVAILABLE
    return UNAVAILABLE


def compare_screening(record, config, iou_threshold):
    """Evaluate three published outputs with identical Cell aggregation and reference masks."""
    results = {}
    for condition in CONDITIONS:
        windows = []
        for row in record["windows"]:
            branch = row["branches"][condition]
            guard = branch.get("required_input_end_sample") if branch else None
            windows.append({
                "sample_start": row["sample_start"], "segment": row["segment"], "raw_quality": row["raw_quality"],
                "label": _observed_label(condition, branch, config["score_threshold"]),
                "required_input_end_sample": max(guard or 0, row["sample_end"]),
            })
        candidate = record | {"windows": windows}
        prediction = prediction_record(candidate, config, label_mode=True)
        results[condition] = {
            "window_metrics": summarize_windows(count_windows(candidate, config["score_threshold"], label_mode=True)),
            "event_metrics": score_episodes(prediction["predictions"], prediction["references"],
                                            prediction["benchmark_mask"], iou_threshold,
                                            system_eligible=prediction["system_analysis_eligible"]),
        }
    return {"schema_version": "af-screening-comparison-1", "conditions": results,
            "latency_status": "not_measured_in_paired_offline_scoring"}
