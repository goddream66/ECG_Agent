"""IRIDIA-AF waveform adapter. Reference annotations live in the evaluation module."""

from contextlib import ExitStack
import csv
from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import re

import h5py
import numpy as np

from .schema import SignalWindow, stable_id


NAMESPACE = "iridia_af"
VERSION = "1.0.1"
FS = 200
PART_SAMPLES = 24 * 3600 * FS
CALIBRATION_SAMPLES = 30 * FS
WINDOW_PROFILE = "iridia_af_10s_5s_singlelead"
WINDOW_SAMPLES = 10 * FS
STRIDE_SAMPLES = 5 * FS


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def waveform_key(file, requested):
    if requested is not None:
        if requested not in file or not isinstance(file[requested], h5py.Dataset):
            raise ValueError(f"waveform key {requested!r} missing in {file.filename}")
        return requested
    candidates = []

    def collect(name, item):
        if isinstance(item, h5py.Dataset) and item.ndim == 2 and item.shape[1] == 2:
            candidates.append(name)

    file.visititems(collect)
    if len(candidates) != 1:
        raise ValueError(f"expected one two-channel waveform in {file.filename}; specify --hdf5-key")
    return candidates[0]


@dataclass(frozen=True)
class Part:
    index: int
    name: str
    samples: int
    key: str
    dtype: str
    sha256: str

    @property
    def start(self):
        return self.index * PART_SAMPLES

    @property
    def end(self):
        return self.start + self.samples


@dataclass(frozen=True)
class Manifest:
    directory: Path
    source_patient_id: str
    record_id: str
    source_record_start_time: str | None
    parts: tuple[Part, ...]

    @property
    def patient_id(self):
        return stable_id(NAMESPACE, VERSION, self.source_patient_id)

    @property
    def checksum(self):
        return stable_id(NAMESPACE, VERSION, self.source_patient_id, self.record_id,
                         self.source_record_start_time, [asdict(part) for part in self.parts])

    @property
    def segments(self):
        segments = []
        for part in self.parts:
            if segments and part.start == segments[-1][1]:
                segments[-1] = (segments[-1][0], part.end)
            else:
                segments.append((part.start, part.end))
        return segments

    @property
    def gaps(self):
        return [(previous[1], following[0]) for previous, following in zip(self.segments, self.segments[1:])]

    def spans(self, start, end):
        spans = []
        for part in self.parts:
            left, right = max(start, part.start), min(end, part.end)
            if left < right:
                spans.append({
                    "source_asset_id": stable_id(NAMESPACE, VERSION, self.record_id, part.name, part.sha256),
                    "source_file_index": part.index, "source_file_name": part.name,
                    "source_file_sample_start": left - part.start,
                    "source_file_sample_end": right - part.start,
                    "stream_sample_start": left, "stream_sample_end": right,
                    "hdf5_key": part.key, "source_sha256": part.sha256,
                })
        return tuple(spans)

    def tails(self):
        result = []
        for start, end in self.segments:
            first = align(max(start, CALIBRATION_SAMPLES))
            if end <= max(start, CALIBRATION_SAMPLES):
                continue
            last_end = (
                end - (end - WINDOW_SAMPLES - first) % STRIDE_SAMPLES
                if first + WINDOW_SAMPLES <= end else max(start, CALIBRATION_SAMPLES)
            )
            if last_end < end:
                result.append({
                    "segment_end_stream_sample": end, "tail_start_stream_sample": last_end,
                    "tail_end_stream_sample": end, "tail_remainder_samples": end - last_end,
                    "tail_disposition": "recorded_not_analyzed",
                })
        return result


def manifest(directory, metadata, record_id, *, hdf5_key=None):
    directory = Path(directory).resolve()
    with Path(metadata).open(encoding="utf-8-sig", newline="") as file:
        rows = [row for row in csv.DictReader(file) if row.get("record_id") == record_id]
    if len(rows) != 1 or not rows[0].get("patient_id"):
        raise ValueError("expected one matching IRIDIA-AF metadata row with patient_id")
    row = rows[0]
    file_count = int(row.get("record_n_files") or row.get("record_files") or 0)
    sample_count = int(row.get("record_n_samples") or row.get("record_samples") or 0)
    if file_count <= 0 or sample_count <= 0:
        raise ValueError("IRIDIA-AF metadata is missing positive file/sample counts")
    parts = []
    pattern = re.compile(rf"{re.escape(record_id)}_ecg_(\d+)\.h5")
    for path in sorted(directory.glob("*.h5")):
        match = pattern.fullmatch(path.name)
        if match is None:
            continue
        before = path.stat()
        with h5py.File(path, "r") as file:
            key = waveform_key(file, hdf5_key)
            data = file[key]
            if data.ndim != 2 or data.shape[1] != 2 or data.dtype.kind not in "fiu":
                raise ValueError(f"invalid ECG waveform shape or dtype: {path.name}")
            count, dtype = data.shape[0], str(data.dtype)
        if not 0 < count <= PART_SAMPLES:
            raise ValueError(f"invalid waveform length: {path.name}")
        digest = sha256(path)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError(f"waveform changed during audit: {path.name}")
        parts.append(Part(int(match[1]), path.name, count, key, dtype, digest))
    parts.sort(key=lambda part: part.index)
    if [part.index for part in parts] != list(range(file_count)):
        raise ValueError("waveform file indices do not match IRIDIA-AF metadata")
    if sum(part.samples for part in parts) != sample_count:
        raise ValueError("waveform sample count does not match IRIDIA-AF metadata")
    return Manifest(directory, row["patient_id"], record_id, row.get("record_start_time"), tuple(parts))


def align(sample):
    return (sample + STRIDE_SAMPLES - 1) // STRIDE_SAMPLES * STRIDE_SAMPLES


def windows(record, *, stream, start, lead, unit, cursor=0, visible_until=None):
    """Read full windows on the fixed record grid, using only released samples."""
    if cursor < 0 or cursor % STRIDE_SAMPLES:
        raise ValueError("IRIDIA-AF checkpoint is off the window grid")
    checksum = record.checksum
    channel = ("I", "II").index(lead)
    with ExitStack() as files:
        datasets = {
            part.index: files.enter_context(h5py.File(record.directory / part.name, "r"))[part.key]
            for part in record.parts
        }
        gap_before = {end: (start, end) for start, end in record.gaps}
        for segment_start, segment_end in record.segments:
            segment = stable_id(checksum, segment_start)
            limit = segment_end if visible_until is None else min(segment_end, visible_until)
            aligned_start = align(max(CALIBRATION_SAMPLES, segment_start))
            first = max(aligned_start, cursor)
            for left in range(first, limit - WINDOW_SAMPLES + 1, STRIDE_SAMPLES):
                right = left + WINDOW_SAMPLES
                spans = record.spans(left, right)
                samples = np.concatenate([
                    datasets[span["source_file_index"]][
                        span["source_file_sample_start"]:span["source_file_sample_end"], channel
                    ] for span in spans
                ])
                identity = {
                    "schema_version": "1.1", "dataset_namespace": NAMESPACE,
                    "dataset_version": VERSION, "source_record_id": record.record_id,
                    "source_manifest_sha256": checksum, "stream_id": stream,
                    "stream_segment_id": segment, "lead_id": lead, "window_profile_id": WINDOW_PROFILE,
                    "window_profile_version": "1.0", "grid_index": left // STRIDE_SAMPLES,
                    "stream_sample_start": left, "stream_sample_end": right,
                }
                yield SignalWindow(
                    record.patient_id, stream, record.record_id, start, "shifted", left, FS, lead, unit,
                    str(record.directory), samples, identity=identity, source_spans=spans,
                    grid_anchor=CALIBRATION_SAMPLES,
                    preceding_gap=gap_before.get(segment_start) if left == aligned_start else None,
                ), left + STRIDE_SAMPLES
