"""Validated, sample-major source blocks for the waveform journal."""

from dataclasses import dataclass
import hashlib

import numpy as np

from agent.schema import shift, stable_id


MAX_CHUNK_SAMPLES = 240_000
ADAPTER_VERSION = "waveform-journal-v1"
PAYLOAD_DTYPE = np.dtype("<f8")


def sample_offset(value):
    if type(value) is not int or not 0 <= value < 2**53:
        raise ValueError("sample offset must be a nonnegative integer below 2**53")
    return value


@dataclass(frozen=True)
class SignalChunk:
    chunk_id: str
    stream_sample_start: int
    stream_sample_end: int
    source_asset_id: str
    source_file_name: str
    source_sample_start: int
    source_sample_end: int
    checksum: str
    samples: np.ndarray

    @classmethod
    def parse(cls, payload, *, context, start_time, fs, channels):
        start = sample_offset(payload.get("stream_sample_start"))
        source_start = sample_offset(payload.get("source_sample_start"))
        asset = payload.get("source_asset_id")
        name = payload.get("source_file_name")
        if not all(isinstance(value, str) and value.strip() for value in (asset, name)):
            raise ValueError("source_asset_id and source_file_name must be nonempty strings")
        samples = np.asarray(payload.get("samples"))
        if samples.ndim == 1:
            samples = samples.reshape(-1, 1)
        if (samples.ndim != 2 or not 1 <= samples.shape[0] <= MAX_CHUNK_SAMPLES
                or samples.shape[1] != channels or samples.dtype.kind not in "iuf"):
            raise ValueError("expected a numeric sample-major block matching the registered leads")
        samples = np.ascontiguousarray(samples, dtype=PAYLOAD_DTYPE)
        samples.setflags(write=False)
        end = sample_offset(start + len(samples))
        source_end = sample_offset(source_start + len(samples))
        shift(start_time, end / fs)
        for key, expected in (("stream_sample_end", end), ("source_sample_end", source_end)):
            if key in payload and sample_offset(payload[key]) != expected:
                raise ValueError(f"{key} disagrees with waveform payload length")
        checksum = hashlib.sha256(samples).hexdigest()
        if "checksum" in payload and payload["checksum"] != checksum:
            raise ValueError("waveform checksum does not match the payload")
        return cls(
            stable_id(context, asset, source_start, source_end, ADAPTER_VERSION),
            start, end, asset, name, source_start, source_end,
            checksum, samples,
        )
