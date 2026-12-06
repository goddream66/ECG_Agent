"""Build bounded, reproducible training examples from frozen IRIDIA groups."""

from collections import defaultdict
import csv
from dataclasses import dataclass
from pathlib import Path
from random import Random

from agent.data.adapters import iridia_af as iridia
from agent.data.assets import sha256
from agent.evaluation.annotations.iridia_af_annotations import reference_episodes
from agent.evaluation.event_metrics import normalize
from agent.evaluation.patient_split import FIELDS, SPLITS
from agent.processing.ecgfounder_preprocessing import prepare_input
from agent.processing.quality import qualify
from agent.schema import stable_id


@dataclass(frozen=True)
class RecordAssignment:
    record_id: str
    patient_id: str
    annotation_sha256: str


def load_assignments(path, metadata):
    metadata_hash = sha256(metadata)
    with Path(path).open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not set(FIELDS) <= set(reader.fieldnames or ()):
            raise ValueError("the split manifest is missing required fields")
        rows = list(reader)
    ids = {row["split_id"] for row in rows}
    if len(ids) != 1 or not next(iter(ids)):
        raise ValueError("the split manifest must represent a single frozen split")
    patients = {}
    seen = set()
    groups = defaultdict(list)
    for row in rows:
        patient, record, split = row["patient_id"], row["record_id"], row["split"]
        if (not patient or not record or "/" in record or "\\" in record or record in (".", "..") or record in seen
            or split not in SPLITS or row["metadata_sha256"] != metadata_hash
            or row["dataset_version"] != iridia.VERSION or row["schema_version"] != "1.0"
            or patients.setdefault(patient, split) != split):
            raise ValueError("split metadata, identities or patient partition are inconsistent")
        patients[patient] = split
        seen.add(record)
        groups[split].append(RecordAssignment(record, patient, row["annotation_sha256"]))
    if set(groups) != set(SPLITS):
        raise ValueError("the split manifest must have train, validation and test records")
    return next(iter(ids)), {name: sorted(values, key=lambda row: row.record_id) for name, values in groups.items()}


def aligned_starts(intervals, segments, preprocessing):
    """Return an indexable population of 10-second core starts."""
    result = []
    for left, right in segments:
        for start, end in intervals:
            first = iridia.align(max(start, max(left, iridia.CALIBRATION_SAMPLES) + preprocessing.left_guard_samples))
            last = min(end, right - preprocessing.right_guard_samples) - iridia.WINDOW_SAMPLES
            if first <= last:
                result.extend(range(first, last + 1, iridia.STRIDE_SAMPLES))
    return result


def candidate_starts(record, references, preprocessing, margin_samples):
    confirmed = normalize(
        (max(0, item["stream_sample_start"] + margin_samples), item["stream_sample_end"] - margin_samples)
        for item in references
        if item["duration_audit_status"] == "within_tolerance"
        and not item["spans_unobservable_gap"]
        and item["stream_sample_end"] - item["stream_sample_start"] > 2 * margin_samples
    )
    uncertain = normalize(
        (max(0, item["stream_sample_start"] - margin_samples), item["stream_sample_end"] + margin_samples)
        for item in references
        if item["duration_audit_status"] != "within_tolerance" or item["spans_unobservable_gap"]
    )
    definite = subtract(confirmed, uncertain)
    excluded = normalize(
        (max(0, item["stream_sample_start"] - margin_samples), item["stream_sample_end"] + margin_samples)
        for item in references
    )
    negative = subtract([(0, record.parts[-1].end)], excluded)
    return {1: aligned_starts(definite, record.segments, preprocessing),
            0: aligned_starts(negative, record.segments, preprocessing)}


def subtract(intervals, excluded):
    result = []
    for start, end in intervals:
        for left, right in excluded:
            if right <= start:
                continue
            if left >= end:
                break
            if start < left:
                result.append((start, left))
            start = max(start, right)
        if start < end:
            result.append((start, end))
    return result


def examples(root, metadata, assignment, preprocessing, *, seed, per_class, duration_tolerance, margin_samples, unit):
    directory = Path(root) / assignment.record_id
    annotation = directory / f"{assignment.record_id}_ecg_labels.csv"
    if sha256(annotation) != assignment.annotation_sha256:
        raise ValueError(f"annotation hash changed for {assignment.record_id}")
    record = iridia.manifest(directory, metadata, assignment.record_id)
    if record.patient_id != assignment.patient_id:
        raise ValueError(f"patient mismatch for {assignment.record_id}")
    references = list(reference_episodes(record, annotation, duration_tolerance_seconds=duration_tolerance))
    population = candidate_starts(record, references, preprocessing, margin_samples)
    rng = Random(stable_id(seed, assignment.record_id))
    chosen = sorted((start, label) for label, starts in population.items()
                    for start in rng.sample(starts, min(per_class, len(starts))))
    record_hash = record.checksum
    with iridia.open_waveforms(record) as datasets:
        for start, label in chosen:
            left, right = preprocessing.input_range(start)
            spans = record.spans(left, right)
            raw = iridia.read_spans(datasets, spans, "I")
            calibrated, reason = qualify(raw, unit)
            if reason is None:
                yield prepare_input(calibrated, preprocessing)[0], label, start, record_hash
