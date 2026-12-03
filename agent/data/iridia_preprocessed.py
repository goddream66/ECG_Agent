"""Read and write lossless, per-record ECGFounder inputs for IRIDIA replay."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import h5py
import numpy as np

from agent.data.adapters import iridia_af as iridia
from agent.processing.ecgfounder_preprocessing import MODEL_SAMPLES
from agent.processing.iridia_inputs import window_inputs
from agent.schema import encode


CHUNK_WINDOWS = 128
WINDOW_DTYPE = np.dtype([
    ("start", "<i8"), ("segment", "<i8"), ("input", "<i8"), ("raw_usable", "u1"), ("reason", "S32"),
])


def input_contract(model):
    if model.source_waveform_unit is None:
        raise ValueError("preprocessing requires a declared waveform unit")
    return {
        "schema_version": "1.0", "dataset_version": iridia.VERSION, "lead": "I",
        "source_unit": model.source_waveform_unit, "preprocessing": model.preprocessing.provenance(),
        "numpy": np.__version__, "window_samples": iridia.WINDOW_SAMPLES, "stride_samples": iridia.STRIDE_SAMPLES,
        "calibration_samples": iridia.CALIBRATION_SAMPLES, "encoding": "hdf5_f32_lossless",
    }


def cache_path(directory, record):
    return Path(directory) / f"{record.record_id}.h5"


def cache_header(record, model):
    return input_contract(model) | {"record_id": record.record_id, "source_manifest_sha256": record.checksum,
                                    "input_end_sample": record.parts[-1].end}


class PreparedRecord:
    def __init__(self, file, record, model):
        if file.attrs.get("contract") != encode(cache_header(record, model)):
            raise ValueError(f"preprocessed input has different waveform or preprocessing provenance for {record.record_id}")
        self.preprocessing = model.preprocessing
        self.rows = file["windows"]
        self.inputs = file["inputs"]
        self.starts = self.rows.fields("start")[:]
        if (self.rows.dtype != WINDOW_DTYPE or self.inputs.shape != (file.attrs["prepared_inputs"], MODEL_SAMPLES)
                or self.rows.shape != (file.attrs["windows"],)
                or np.any(np.diff(self.starts) <= 0)):
            raise ValueError(f"preprocessed input geometry is invalid for {record.record_id}")

    def item(self, index, *, visible, since=0):
        entry = self.rows[index]
        start = int(entry["start"])
        if start < since or start + iridia.WINDOW_SAMPLES > visible:
            raise ValueError("preprocessed window is outside the released sample range")
        left, right = self.preprocessing.input_range(start)
        raw_usable = bool(entry["raw_usable"])
        reason = bytes(entry["reason"]).decode("ascii")
        slot = int(entry["input"])
        guard_ready = left >= since and right <= visible
        row = {
            "sample_start": start, "segment": int(entry["segment"]), "score": None,
            "required_input_end_sample": right, "raw_quality": "usable" if raw_usable else "unusable",
        }
        if raw_usable and not guard_ready:
            reason = "unavailable_guard"
        if reason:
            row["abstention_reason"] = reason
            return row, None
        if not raw_usable or not 0 <= slot < len(self.inputs):
            raise ValueError("preprocessed window has an invalid tensor index")
        return row, self.inputs[slot].reshape(1, MODEL_SAMPLES)

    def window(self, start, *, visible, since=0):
        index = self.starts.searchsorted(start)
        if index == len(self.starts) or self.starts[index] != start:
            raise ValueError("committed window is missing from the preprocessed record")
        return self.item(index, visible=visible, since=since)

    def windows(self, *, visible, since=0):
        first = self.starts.searchsorted(since)
        last = self.starts.searchsorted(visible - iridia.WINDOW_SAMPLES, side="right")
        for index in range(first, last):
            yield self.item(index, visible=visible, since=since)


@contextmanager
def open_preprocessed(directory, record, model):
    with h5py.File(cache_path(directory, record), "r") as file:
        yield PreparedRecord(file, record, model)


def append(dataset, values):
    if len(values):
        first = dataset.shape[0]
        dataset.resize(first + len(values), axis=0)
        dataset[first:] = values


def write_preprocessed(file, record, model):
    rows = file.create_dataset("windows", shape=(0,), maxshape=(None,), dtype=WINDOW_DTYPE,
                               chunks=(CHUNK_WINDOWS,), fletcher32=True)
    inputs = file.create_dataset("inputs", shape=(0, MODEL_SAMPLES), maxshape=(None, MODEL_SAMPLES),
                                 dtype="<f4", chunks=(16, MODEL_SAMPLES), shuffle=True,
                                 compression="lzf", fletcher32=True)
    pending, tensors = [], []
    with iridia.open_waveforms(record) as datasets:
        for row, value in window_inputs(record, datasets, model.preprocessing, record.parts[-1].end,
                                        model.source_waveform_unit):
            index = -1
            if value is not None:
                index = len(inputs) + len(tensors)
                tensors.append(value[0])
            pending.append((row["sample_start"], row["segment"], index, row["raw_quality"] == "usable",
                            row.get("abstention_reason", "").encode("ascii")))
            if len(pending) == CHUNK_WINDOWS:
                append(rows, np.array(pending, dtype=WINDOW_DTYPE))
                append(inputs, tensors)
                pending.clear()
                tensors.clear()
        append(rows, np.array(pending, dtype=WINDOW_DTYPE))
        append(inputs, tensors)
    file.attrs["contract"] = encode(cache_header(record, model))
    file.attrs["windows"] = len(rows)
    file.attrs["prepared_inputs"] = len(inputs)


def prepare_record(directory, record, model):
    destination = cache_path(directory, record)
    existing = destination.exists()
    if not existing:
        with NamedTemporaryFile(dir=destination.parent, prefix=f".{destination.name}.", delete=False) as placeholder:
            temporary = Path(placeholder.name)
        try:
            with h5py.File(temporary, "w") as file:
                write_preprocessed(file, record, model)
            with temporary.open("r+b") as file:
                os.fsync(file.fileno())
            try:
                # Windows rename fails if the destination already exists. POSIX rename replaces it.
                if os.name == "nt":
                    os.rename(temporary, destination)
                else:
                    os.link(temporary, destination)
            except FileExistsError:
                existing = True
        finally:
            temporary.unlink(missing_ok=True)
    with open_preprocessed(directory, record, model) as prepared:
        return {"record_id": record.record_id, "windows": len(prepared.rows), "prepared_inputs": len(prepared.inputs),
                "reused": existing, "bytes": destination.stat().st_size}
