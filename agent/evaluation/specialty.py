"""Dataset-independent specialty summaries and reference-beat scoring."""

from agent.processing.measurements import match_beats
from agent.repositories.specialty_repository import SpecialtyRepository
from agent.state.temporal_aggregation import seconds


def _observations(store, scope, record, producer, source_kind, since, until, available_by, *, kind=None):
    if since is not None and since >= until:
        raise ValueError("specialty since must precede until")
    return SpecialtyRepository(store).observations(
        scope, record, producer, source_kind, until, available_by, since=since, kind=kind,
    )


def summarize_specialty(store, scope, record, producer, source_kind, since, until, available_by):
    if since is not None and since >= until:
        raise ValueError("specialty since must precede until")
    coverage, accepted, suspected, unknown = 0.0, 0, 0, 0
    resumes, longest, observed = 0, None, False
    with store.transaction():
        progress = store.db.execute(
            "SELECT json_extract(metadata,'$.fs') FROM records WHERE patient=? AND stream=? AND record=?",
            (*scope, record),
        ).fetchone()
        if not progress:
            raise ValueError("specialty record not registered")
        fs = progress[0]
        rows = _observations(store, scope, record, producer, source_kind, None, until, available_by)
        for row in rows:
            if since is None or row["event_time"] >= since:
                observed = True
            if row["kind"] == "coverage" and row["status"] == "usable":
                offset = max(0.0, seconds(row["event_time"], since)) if since is not None else 0.0
                contribution = max(0.0, (row["end_sample"] - row["start_sample"]) / fs - offset)
                coverage += contribution
                observed |= contribution > 0
            if since is not None and row["event_time"] < since:
                continue
            if row["kind"] == "beat":
                accepted += row["label"] != "unassessable"
                suspected += row["label"] == "PVC_suspected"
                unknown += row["label"] == "unassessable"
            elif row["kind"] == "pause" and row["status"] == "suspected":
                resumes += 1
                longest = max(longest or 0.0, row["rr_seconds"])
    return {
        "record": record, "producer": producer, "source_kind": source_kind,
        "status": "available" if observed else "evidence_unavailable",
        "since": since, "until": until, "available_by": available_by,
        "pvc_count": suspected, "classifiable_beats": accepted, "unassessable_beats": unknown,
        "pvc_fraction": suspected / accepted if accepted else None, "usable_waveform_seconds": round(coverage, 6),
        "suspected_long_rr_count": resumes, "longest_verified_candidate_rr_seconds": longest,
    }


def score_pvc(store, scope, record, detector, reference, since, until, available_by, tolerance_ms):
    if since is None:
        raise ValueError("PVC scoring requires an explicit reference interval")
    if not 0 < tolerance_ms <= 200:
        raise ValueError("beat matching tolerance must be within (0, 200] ms")
    with store.transaction():
        row = store.db.execute(
            "SELECT json_extract(metadata,'$.fs') FROM records WHERE patient=? AND stream=? AND record=?", (*scope, record),
        ).fetchone()
        if row is None:
            raise ValueError("specialty record not registered")
        predictions = list(_observations(store, scope, record, detector, "detector", since, until, available_by, kind="beat"))
        truth = list(_observations(store, scope, record, reference, "reference", since, until, available_by, kind="beat"))
        if not predictions and not SpecialtyRepository(store).has_usable_coverage(
            scope, record, detector, since, until, available_by,
        ):
            raise ValueError("PVC score has no detector observations or usable coverage in this interval")
    if not truth:
        raise ValueError("PVC scoring requires reference beat observations")
    predicted_samples = [beat["start_sample"] for beat in predictions]
    truth_samples = [beat["start_sample"] for beat in truth]
    tolerance = int(tolerance_ms * row[0] / 1000)
    pairs = list(match_beats(predicted_samples, truth_samples, tolerance))
    label = "PVC_suspected"
    unknown_predictions = {p for p, t in pairs if truth[t]["label"] == "unassessable"}
    tp = sum(predictions[p]["label"] == truth[t]["label"] == label for p, t in pairs)
    predicted_positive = sum(beat["label"] == label for i, beat in enumerate(predictions) if i not in unknown_predictions)
    reference_positive = sum(beat["label"] == label for beat in truth)
    fp, fn = predicted_positive - tp, reference_positive - tp
    errors = [abs(predicted_samples[p] - truth_samples[t]) * 1000 / row[0] for p, t in pairs]
    return {
        "tolerance_ms": tolerance_ms, "tolerance_samples": tolerance,
        "matched_beats": len(pairs), "detector_beats": len(predictions), "reference_beats": len(truth),
        "reference_unassessable_beats": sum(beat["label"] == "unassessable" for beat in truth),
        "detector_unassessable_beats": sum(beat["label"] == "unassessable" for beat in predictions),
        "unmatched_reference_beats": len(truth) - len(pairs),
        "unmatched_detector_beats": len(predictions) - len(pairs),
        "mean_absolute_beat_error_ms": sum(errors) / len(errors) if errors else None,
        "tp": tp, "fp": fp, "fn": fn, "precision": tp / predicted_positive if predicted_positive else None,
        "recall": tp / reference_positive if reference_positive else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if predicted_positive or reference_positive else None,
    }
