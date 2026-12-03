"""Evaluation-only normalization and duration audit for IRIDIA ECG annotations."""

import csv
from math import isfinite
from pathlib import Path

from agent.data.adapters.iridia_af import FS
from agent.data.assets import sha256
from agent.schema import stable_id


def reference_episodes(record, labels_path, *, file_index_base=0, qrs_index_base=0,
                       duration_tolerance_seconds=None):
    """Preserve raw annotation fields while mapping audited sample positions."""
    if any(type(base) is not int or base not in (0, 1) for base in (file_index_base, qrs_index_base)):
        raise ValueError("annotation index bases must be zero or one")
    if duration_tolerance_seconds is not None and (
        type(duration_tolerance_seconds) not in (int, float)
        or not isfinite(duration_tolerance_seconds) or duration_tolerance_seconds < 0
    ):
        raise ValueError("annotation duration tolerance must be finite and nonnegative")

    path = Path(labels_path)
    asset_hash = sha256(path)
    parts = {part.index: part for part in record.parts}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for ordinal, row in enumerate(csv.DictReader(file), 1):
            first_index, last_index = int(row["start_file_index"]), int(row["end_file_index"])
            source_start, source_end = int(row["start_qrs_index"]), int(row["end_qrs_index"])
            first = parts.get(first_index - file_index_base)
            last = parts.get(last_index - file_index_base)
            local_start, local_end = source_start - qrs_index_base, source_end - qrs_index_base
            if first is None or last is None or first.index > last.index or not (
                0 <= local_start < first.samples and 0 <= local_end < last.samples
            ):
                raise ValueError(f"annotation row {ordinal} index outside a manifest waveform part")
            start, end = first.start + local_start, last.start + local_end
            if start >= end:
                raise ValueError(f"annotation row {ordinal} termination must follow onset")
            spans = record.spans(start, end)
            observed = sum(span["stream_sample_end"] - span["stream_sample_start"] for span in spans)
            crosses_gap = observed < end - start
            duration = row.get("af_duration")
            source_duration = float(duration) if duration not in (None, "") else None
            if source_duration is not None and (not isfinite(source_duration) or source_duration < 0):
                raise ValueError(f"invalid AF duration in annotation row {ordinal}")
            computed = (end - start) / FS
            delta = round(computed - source_duration, 6) if source_duration is not None else None
            if delta is None:
                audit = "source_duration_missing"
            elif duration_tolerance_seconds is None:
                audit = "tolerance_not_set"
            elif abs(delta) <= duration_tolerance_seconds:
                audit = "within_tolerance"
            else:
                audit = "outside_tolerance"
            yield {
                "schema_version": "1.0",
                "reference_episode_id": stable_id("iridia-af-reference", record.record_id, asset_hash, ordinal),
                "patient_id": record.patient_id, "source_record_id": record.record_id,
                "source_start_file_index": first_index, "source_end_file_index": last_index,
                "source_start_qrs_index": source_start, "source_end_qrs_index": source_end,
                "source_start_datetime": row.get("start_datetime"), "source_end_datetime": row.get("end_datetime"),
                "source_file_index_base": file_index_base, "source_qrs_index_base": qrs_index_base,
                "source_qrs_index_semantics": "sample_position",
                "stream_sample_start": start, "stream_sample_end": end,
                "interval_semantics": "left_closed_right_open",
                "source_af_duration_seconds": source_duration, "computed_af_duration_seconds": computed,
                "observed_seconds": observed / FS, "duration_error_seconds": delta,
                "duration_tolerance_seconds": duration_tolerance_seconds, "duration_audit_status": audit,
                "source_spans": spans, "spans_unobservable_gap": crosses_gap,
                "continuity_status": "unknown_or_discontinuous" if crosses_gap else "continuous_on_manifest",
                "annotation_provenance": {"asset_sha256": asset_hash, "file": path.name,
                                          "record_manifest_sha256": record.checksum, "row": ordinal},
            }
