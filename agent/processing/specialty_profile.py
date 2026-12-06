"""Opt-in research configuration for beat and prolonged RR screening."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class SpecialtyProfile:
    pvc_screening: bool = False
    pause_seconds: float | None = None
    interval_history_seconds: float = 12
    ventricular_run_min_bpm: float | None = None
    ventricular_run_min_beats: int = 3
    sustained_seconds: float | None = None
    alerts: bool = False

    def __post_init__(self):
        for field in ("pvc_screening", "alerts"):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be boolean")
        for field in ("pause_seconds", "interval_history_seconds", "ventricular_run_min_bpm", "sustained_seconds"):
            value = getattr(self, field)
            if value is not None and (type(value) not in (int, float) or not isfinite(value) or value <= 0):
                raise ValueError(f"{field} must be a positive finite number")
        if self.interval_history_seconds is None or not 3 <= self.interval_history_seconds <= 60:
            raise ValueError("interval history must be between 3 and 60 seconds")
        if self.pause_seconds is not None and self.pause_seconds + 1 >= self.interval_history_seconds:
            raise ValueError("interval history must leave room for pause verification")
        if type(self.ventricular_run_min_beats) is not int or self.ventricular_run_min_beats < 3:
            raise ValueError("a ventricular run requires at least three beats")
        if (self.ventricular_run_min_bpm is None) != (self.sustained_seconds is None):
            raise ValueError("ventricular runs require both a rate and a sustained duration")
        if self.ventricular_run_min_bpm is not None and not self.pvc_screening:
            raise ValueError("ventricular run screening requires a beat classifier")
        if not self.pvc_screening and self.pause_seconds is None:
            raise ValueError("enable PVC screening or provide a pause duration")
