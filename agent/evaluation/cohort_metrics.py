"""Record-local matching and patient-clustered cohort statistics."""

from collections import defaultdict
from math import isfinite

import numpy as np

from .event_metrics import UNMATCHED_PREDICTION_REASONS, score_episodes, summarize_boundaries


COUNT_KEYS = (
    "tp", "fp", "fn", "benchmark_scored_seconds", "predicted_supported_seconds", "reference_af_seconds",
    "matched_duration_seconds", "system_analysis_eligible_seconds",
)


def rates(totals):
    tp, fp, fn = (totals[key] for key in ("tp", "fp", "fn"))
    time = totals["benchmark_scored_seconds"]
    predicted, reference, shared = (totals[key] for key in (
        "predicted_supported_seconds", "reference_af_seconds", "matched_duration_seconds",
    ))
    return {
        "event_f1": ratio(2 * tp, 2 * tp + fp + fn),
        "event_sensitivity": ratio(tp, tp + fn),
        "event_ppv": ratio(tp, tp + fp),
        "false_events_per_hour": ratio(fp * 3600, time),
        "duration_sensitivity": ratio(shared, reference),
        "duration_ppv": ratio(shared, predicted),
        "predicted_benchmark_af_burden": ratio(predicted, time),
        "reference_benchmark_af_burden": ratio(reference, time),
        "benchmark_af_burden_absolute_error": ratio(abs(predicted - reference), time),
        "system_coverage": ratio(totals["system_analysis_eligible_seconds"], time),
    }


def ratio(numerator, denominator):
    return float(numerator / denominator) if denominator else None


def score_records(records, iou_threshold, *, bootstrap_iterations=0, seed=0):
    if type(bootstrap_iterations) is not int or not 0 <= bootstrap_iterations <= 10000:
        raise ValueError("bootstrap iterations must be between 0 and 10000")
    if type(seed) is not int or seed < 0:
        raise ValueError("bootstrap seed must be a nonnegative integer")
    patients = defaultdict(lambda: np.zeros(len(COUNT_KEYS), dtype=float))
    details = []
    identities = set()
    for record in records:
        patient, identity = record["patient_id"], record["record_id"]
        if not patient or not identity or identity in identities:
            raise ValueError("cohort requires unique records with patient IDs")
        identities.add(identity)
        metrics = score_episodes(record["predictions"], record["references"], record["benchmark_mask"], iou_threshold,
                                 system_eligible=record["system_analysis_eligible"])
        patients[patient] += [metrics[key] for key in COUNT_KEYS]
        details.append({"patient_id": patient, "record_id": identity, **metrics})
    if not patients:
        raise ValueError("evaluation requires at least one scored patient")

    matrix = np.stack([patients[key] for key in sorted(patients)])
    totals = dict(zip(COUNT_KEYS, matrix.sum(axis=0).tolist()))
    summary = rates(totals)
    intervals = {}
    if bootstrap_iterations:
        rng = np.random.default_rng(seed)
        samples = defaultdict(list)
        for draw in rng.integers(0, len(matrix), size=(bootstrap_iterations, len(matrix))):
            values = rates(dict(zip(COUNT_KEYS, matrix[draw].sum(axis=0))))
            for name, value in values.items():
                if value is not None and isfinite(value):
                    samples[name].append(value)
        intervals = {
            name: {"percentile_95": np.percentile(values, [2.5, 97.5]).tolist(), "defined_draws": len(values)}
            for name, values in samples.items()
        }
    boundaries = {}
    for boundary in ("onset", "termination"):
        name = f"{boundary}_support_error_seconds"
        boundaries[boundary] = summarize_boundaries([
            match[name] for row in details for match in row["matches"] if name in match
        ])
    for key in ("tp", "fp", "fn"):
        totals[key] = int(totals[key])
    reasons = {
        reason: sum(row["unmatched_prediction_reasons"][reason] for row in details)
        for reason in UNMATCHED_PREDICTION_REASONS
    }
    predicted = totals["tp"] + totals["fp"]
    return {
        "patients": len(patients), "records": len(details), **totals, **summary, "iou_threshold": iou_threshold,
        "predicted_episode_count": predicted, "reference_episode_count": totals["tp"] + totals["fn"],
        "matched_episode_count": totals["tp"], "unmatched_prediction_reasons": reasons,
        "duplicate_event_rate": ratio(reasons["competing_eligible_match"], predicted),
        "boundary_support_errors": boundaries,
        "system_abstained_seconds": totals["benchmark_scored_seconds"] - totals["system_analysis_eligible_seconds"],
        "reference_events_with_multiple_prediction_overlaps": sum(
            row["reference_events_with_multiple_prediction_overlaps"] for row in details
        ),
        "prediction_events_with_multiple_reference_overlaps": sum(
            row["prediction_events_with_multiple_reference_overlaps"] for row in details
        ),
        "censored_references": sum(len(row["censored_reference_ids"]) for row in details),
        "censored_predictions": sum(len(row["censored_prediction_ids"]) for row in details),
        "bootstrap": {"unit": "patient", "iterations": bootstrap_iterations, "seed": seed, "intervals": intervals},
        "record_metrics": details,
    }
