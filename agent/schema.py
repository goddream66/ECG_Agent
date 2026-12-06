from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from math import isfinite

import numpy as np


def now() -> str:
    return timestamp(datetime.now(timezone.utc))


def timestamp(value: str | datetime) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a UTC offset")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def shift(value: str, seconds: float) -> str:
    return timestamp(datetime.fromisoformat(value) + timedelta(seconds=seconds))


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def stable_id(*parts) -> str:
    return hashlib.sha256(encode(parts).encode()).hexdigest()


@dataclass(frozen=True)
class MonitoringProfile:
    window_seconds: int = 10
    short_seconds: int | None = None
    medium_seconds: int = 3600
    baseline_seconds: int = 7 * 86400
    baseline_min_windows: int = 6
    confirm_windows: int = 2
    recover_windows: int = 2
    experimental_hr_min: float | None = None
    experimental_hr_max: float | None = None
    stride_seconds: int | None = None
    specialty: dict | None = None
    memory_model: str = "vitalagent"

    def __post_init__(self):
        if self.memory_model not in ("vitalagent", "legacy"):
            raise ValueError("unknown physiological memory model")
        if self.short_seconds is None and type(self.medium_seconds) is int:
            limit = 300 if self.memory_model == "vitalagent" else 60
            object.__setattr__(self, "short_seconds", min(limit, self.medium_seconds))
        if self.specialty is not None:
            from agent.processing.specialty_profile import SpecialtyProfile

            if not isinstance(self.specialty, dict):
                raise ValueError("specialty must be a monitoring profile object")
            SpecialtyProfile(**self.specialty)
        for field in (
            "window_seconds", "short_seconds", "medium_seconds", "baseline_seconds",
            "baseline_min_windows", "confirm_windows", "recover_windows",
        ):
            value = getattr(self, field)
            if type(value) is not int or value < 1:
                raise ValueError(f"{field} must be a positive integer")
        if not 5 <= self.window_seconds <= 60:
            raise ValueError("window_seconds must be between 5 and 60")
        if self.stride_seconds is not None and (
            type(self.stride_seconds) is not int or not 1 <= self.stride_seconds <= self.window_seconds
        ):
            raise ValueError("stride_seconds must be an integer between 1 and window_seconds")
        if not self.window_seconds <= self.short_seconds <= self.medium_seconds <= self.baseline_seconds:
            raise ValueError("expected window <= short <= medium <= baseline")
        lower, upper = self.experimental_hr_min, self.experimental_hr_max
        for value in (lower, upper):
            if value is not None and (
                type(value) not in (int, float) or not isfinite(value) or value <= 0
            ):
                raise ValueError("experimental HR bounds must be positive finite numbers")
        if lower is not None and upper is not None and lower >= upper:
            raise ValueError("experimental HR minimum must be below maximum")

    def grid(self, fs):
        width = round(self.window_seconds * fs)
        step = width if self.stride_seconds is None else round(self.stride_seconds * fs)
        return width, step

    @classmethod
    def from_stream(cls, settings):
        options = {key: value for key, value in settings.items() if key not in ("version", "analyzer")}
        options.setdefault("memory_model", "legacy")
        return cls(**options)


@dataclass(frozen=True)
class SignalWindow:
    patient_id: str
    stream_id: str
    record_id: str
    record_start: str
    time_basis: str
    sample_start: int
    fs: float
    lead: str
    unit: str
    source_ref: str
    samples: np.ndarray
    identity: dict | None = None
    source_spans: tuple[dict, ...] = ()
    grid_anchor: int = 0
    preceding_gap: tuple[int, int] | None = None
    preceding_gap_basis: str | None = None
    source_asset_ids: tuple[str, ...] = ()

    def __post_init__(self):
        for field in ("patient_id", "stream_id", "record_id", "lead", "unit", "source_ref"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a nonempty string")
        if type(self.sample_start) is not int or self.sample_start < 0:
            raise ValueError("sample_start must be a nonnegative integer")
        if type(self.fs) not in (int, float) or not isfinite(self.fs) or not 80 <= self.fs <= 4000:
            raise ValueError("sampling rate must be between 80 and 4000 Hz")
        object.__setattr__(self, "fs", float(self.fs))
        if self.time_basis not in ("acquisition", "replay", "shifted"):
            raise ValueError("unsupported time basis")
        samples = np.array(self.samples, dtype="<f8", copy=True)
        if samples.ndim != 1 or not 1 <= len(samples) <= 240000:
            raise ValueError("expected one lead and at most 240000 samples per window")
        samples.setflags(write=False)
        object.__setattr__(self, "samples", samples)
        object.__setattr__(self, "record_start", timestamp(self.record_start))

    @property
    def sample_end(self) -> int:
        return self.sample_start + len(self.samples)

    @property
    def start(self) -> str:
        return shift(self.record_start, self.sample_start / self.fs)

    @property
    def end(self) -> str:
        return shift(self.record_start, self.sample_end / self.fs)

    @property
    def window_id(self) -> str:
        if self.identity is not None:
            return hashlib.sha256(encode(self.identity).encode()).hexdigest()
        return stable_id(self.patient_id, self.stream_id, self.record_id, self.sample_start)

    @property
    def fingerprint(self) -> str:
        return stable_id(
            self.record_start, self.time_basis, self.fs, self.lead, self.unit,
            hashlib.sha256(self.samples.tobytes()).hexdigest(),
        )
