"""Raw waveform qualification independent of rhythm and QRS results."""

import numpy as np

from agent.schema import stable_id


UNIT_TO_MV = {"mv": 1.0, "uv": 0.001, "\u00b5v": 0.001, "\u03bcv": 0.001, "v": 1000.0}
MAX_ABSOLUTE_MV = 100
INPUT_DIAGNOSTICS_VERSION = "ecgfounder-input-quality-1"
RAW_DIAGNOSTICS_VERSION = "raw-waveform-diagnostics-1"


def qualify(signal, unit_name):
    unit = UNIT_TO_MV.get(unit_name.lower())
    if unit is None:
        return None, "unsupported_unit"
    if not np.isfinite(signal).all() or np.max(np.abs(signal)) > MAX_ABSOLUTE_MV / unit:
        return None, "non_finite_or_out_of_range"
    signal = signal * unit
    if np.ptp(signal) < 0.02:
        return None, "flat_signal"
    return signal, None



def spectral_metrics(signal, fs):
    # Windowing limits spectral leakage. The PSD ratios use the same total non-DC power.
    taper = np.hanning(len(signal))
    if not np.any(taper):
        return {}
    frequencies = np.fft.rfftfreq(len(signal), d=1 / fs)
    power = np.abs(np.fft.rfft((signal - signal.mean()) * taper)) ** 2
    total = power[1:].sum()
    if not total:
        return {}
    masks = {
        "baseline_wander_power_fraction": (frequencies > 0) & (frequencies < 0.5),
        "high_frequency_power_fraction": frequencies >= 40,
    }
    for frequency in (50, 60):
        if fs / 2 >= frequency + 1:
            masks[f"powerline_{frequency}_hz_fraction"] = abs(frequencies - frequency) <= 1
    return {key: float(power[indices].sum() / total) for key, indices in masks.items()}


def extrema_plateaus(signal, fs):
    if np.ptp(signal) == 0 or len(signal) < 2:
        return {"extrema_plateau_fraction": 0.0, "longest_extrema_plateau_seconds": 0.0}
    edges = np.flatnonzero(np.r_[True, np.diff(signal) != 0, True])
    widths = np.diff(edges)
    extrema = (signal[edges[:-1]] == signal.min()) | (signal[edges[:-1]] == signal.max())
    plateaus = widths[extrema & (widths > 1)]
    return {
        "extrema_plateau_fraction": float(plateaus.sum() / len(signal)),
        "longest_extrema_plateau_seconds": float(plateaus.max(initial=0) / fs),
    }


def assess_raw_window(window):
    signal, reason = qualify(window.samples, window.unit)
    finite = np.isfinite(window.samples)
    metrics = {"finite_sample_fraction": float(finite.mean())}
    if signal is not None:
        metrics.update(spectral_metrics(signal, window.fs))
        metrics.update(extrema_plateaus(signal, window.fs))
    allowed = reason is None
    assessment = {
        "quality_assessment_id": stable_id(window.window_id, RAW_DIAGNOSTICS_VERSION),
        "target_type": "signal_window", "target_id": window.window_id, "assessment_stage": "raw_signal",
        "quality_status": "usable" if allowed else "unusable", "analysis_allowed": allowed,
        "quality_score": None, "score_definition_version": None, "issues": [] if allowed else [reason],
        "metrics": metrics, "lead_name": window.lead, "sampling_rate_hz": window.fs,
        "usable_intervals": [{"sample_start": window.sample_start, "sample_end": window.sample_end}] if allowed else [],
        "tool_name": "raw_waveform_qualification", "tool_version": RAW_DIAGNOSTICS_VERSION,
        "provenance": {"source_begin_sample": window.sample_start, "source_end_sample": window.sample_end},
    }
    return signal, reason, assessment

def assess_model_input(tensor, *, window_id, producer, lead, fs, expected_shape, source_interval):
    finite = np.isfinite(tensor)
    issue = None
    if tensor.shape != expected_shape or tensor.dtype != np.float32:
        issue = "unexpected_model_input_shape_or_dtype"
    elif not finite.all():
        issue = "nonfinite_model_input"
    accepted = issue is None
    metrics = {"finite_sample_fraction": float(finite.mean()) if finite.size else None, "shape": list(tensor.shape)}
    if accepted:
        metrics.update(normalized_mean=float(np.mean(tensor, dtype=np.float64)),
                       normalized_std=float(np.std(tensor, dtype=np.float64)))
    return {
        "quality_assessment_id": stable_id(window_id, producer, INPUT_DIAGNOSTICS_VERSION),
        "target_type": "model_input", "target_id": window_id, "assessment_stage": "model_input",
        "quality_status": "usable" if accepted else "unusable", "analysis_allowed": accepted,
        "quality_score": None, "score_definition_version": None,
        "issues": [issue] if issue else [], "metrics": metrics, "lead_name": lead, "sampling_rate_hz": fs,
        "usable_intervals": [{"sample_start": source_interval[0], "sample_end": source_interval[1]}] if accepted else [],
        "tool_name": "model_input_qualification", "tool_version": INPUT_DIAGNOSTICS_VERSION,
        "provenance": {"interval_time_basis": "source_sample_index"},
    }
