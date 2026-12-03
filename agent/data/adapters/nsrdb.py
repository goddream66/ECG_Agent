"""Digitally decoded, single-channel NSRDB 1.0.0 source samples."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
import re

import numpy as np
import wfdb

from agent.data.adapters.wfdb import read_header
from agent.processing.quality import UNIT_TO_MV


SAMPLING_HZ = 128
CHANNELS = ("ECG1", "ECG2")
MISSING_212_SAMPLE = -2048
WFDB_DEFAULT_GAIN = 200
READ_BLOCK_SAMPLES = 2 ** 17


def read_roster(contents):
    names = contents.decode("utf-8-sig").split()
    if (not names or len(set(names)) != len(names)
            or any(re.fullmatch(r"[0-9]+", name) is None for name in names)):
        raise ValueError("NSRDB RECORDS must list unique numeric recording IDs")
    return names


def declared_adc_gain(path, index):
    # WFDB's Python reader silently substitutes 200 for a declared zero gain.
    lines = path.with_suffix(".hea").read_text(encoding="ascii").splitlines()
    specs = [line.partition("#")[0].split() for line in lines]
    fields = [row for row in specs if row][index + 1]
    if len(fields) < 3:
        return None
    gain = re.split(r"[(/]", fields[2], maxsplit=1)[0]
    return float(gain) if gain else None


@dataclass(frozen=True)
class NSRDBChannel:
    path: Path
    channel: str
    index: int
    sample_count: int
    declared_gain: float | None
    adc_gain: float
    adc_baseline: int
    waveform_unit: str
    use_assumed_gain: bool

    @classmethod
    def open(cls, path, channel, *, allow_default_gain):
        header = read_header(path)
        if channel not in CHANNELS or header.sig_name.count(channel) != 1:
            raise ValueError(f"{path.name}: the requested NSRDB channel is unavailable")
        index = header.sig_name.index(channel)
        if (header.fs != SAMPLING_HZ or header.sig_len <= 0 or header.fmt[index] != "212"
                or header.samps_per_frame[index] not in (None, 1) or header.skew[index] not in (None, 0)):
            raise ValueError(f"{path.name}: expected an unskewed NSRDB 128 Hz format 212 signal")
        declared_gain = declared_adc_gain(path, index)
        assumed = declared_gain in (None, 0)
        if assumed and not allow_default_gain:
            raise ValueError(f"{path.name}: uncalibrated NSRDB channel requires --allow-wfdb-default-gain")
        gain = WFDB_DEFAULT_GAIN if assumed else declared_gain
        unit = header.units[index] or "mV"
        if not isfinite(gain) or gain <= 0 or unit.lower() not in UNIT_TO_MV:
            raise ValueError(f"{path.name}: unsupported WFDB gain or waveform unit")
        baseline = header.baseline[index]
        if baseline is None:
            baseline = header.adc_zero[index] or 0
        return cls(path, channel, index, header.sig_len, declared_gain, gain, baseline, unit, assumed)

    def read_digital(self, start, stop):
        record = wfdb.rdrecord(str(self.path), sampfrom=start, sampto=stop,
                               channels=[self.index], physical=False)
        if record.d_signal.shape != (stop - start, 1):
            raise ValueError(f"{self.path.name}: truncated NSRDB waveform")
        return record.d_signal[:, 0]

    def observable_spans(self, stop):
        """The source mask is fixed by decoded samples before quality gating."""
        spans = []
        for start in range(0, stop, READ_BLOCK_SAMPLES):
            digital = self.read_digital(start, min(start + READ_BLOCK_SAMPLES, stop))
            observed = digital != MISSING_212_SAMPLE
            edges = np.flatnonzero(np.diff(np.r_[False, observed, False])).tolist()
            for left, right in zip(edges[::2], edges[1::2]):
                left, right = start + left, start + right
                if spans and spans[-1][1] == left:
                    spans[-1][1] = right
                else:
                    spans.append([left, right])
        return spans

    def read_waveform(self, start, stop):
        digital = self.read_digital(start, stop)
        if np.any(digital == MISSING_212_SAMPLE):
            raise ValueError(f"{self.path.name}: an observed NSRDB span contains missing samples")
        return (digital.astype(np.float64) - self.adc_baseline) / self.adc_gain

    def scaling(self):
        return {
            "adc_baseline": self.adc_baseline, "adc_gain_declared": self.declared_gain,
            "adc_gain_used": self.adc_gain, "waveform_unit": self.waveform_unit,
            "amplitude_scale_source": "wfdb_default_uncalibrated" if self.use_assumed_gain else "wfdb_header",
        }
