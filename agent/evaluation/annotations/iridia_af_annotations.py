"""Evaluation-only conversion of audited IRIDIA ECG annotations."""

import csv
from pathlib import Path


def reference_episodes(record, labels_path):
    """Interpret audited QRS fields as file-local, zero-based waveform offsets."""
    parts = {part.index: part for part in record.parts}
    with Path(labels_path).open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            first = parts.get(int(row["start_file_index"]))
            last = parts.get(int(row["end_file_index"]))
            local_start, local_end = int(row["start_qrs_index"]), int(row["end_qrs_index"])
            if first is None or last is None or not (
                0 <= local_start < first.samples and 0 <= local_end < last.samples
            ):
                raise ValueError("annotation index outside a manifest waveform part")
            start, end = first.start + local_start, last.start + local_end
            if start >= end:
                raise ValueError("annotation termination must follow onset")
            spans = record.spans(start, end)
            observed = sum(span["stream_sample_end"] - span["stream_sample_start"] for span in spans)
            yield {
                "stream_sample_start": start, "stream_sample_end": end,
                "source_spans": spans, "spans_unobservable_gap": observed < end - start,
            }
