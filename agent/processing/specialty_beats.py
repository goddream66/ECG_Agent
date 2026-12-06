"""Versioned research heuristics for single-lead beat and RR evidence."""

import numpy as np
from wfdb.processing import xqrs_detect


GUARD_SECONDS = 0.24
TEMPLATE_LIMIT = 8


def waveform_shape(signal, fs, peak):
    radius = 0.12 * fs
    sample = np.linspace(peak - radius, peak + radius, 25)
    left = max(0, int(sample[0]))
    right = min(len(signal), int(np.ceil(sample[-1])) + 1)
    shape = np.interp(sample - left, np.arange(right - left), signal[left:right])
    shape -= np.median(shape[[0, 1, -2, -1]])
    scale = np.linalg.norm(shape)
    return (shape / scale).tolist() if scale > 1e-6 else None


def classify_beat(state, shape, interval):
    """Use a rolling dominant template and RR baseline as a research screen."""
    templates, intervals = state["templates"], state["intervals"]
    if shape is None:
        return "unassessable", {"reason": "qrs_shape_unavailable"}
    if len(templates) < 4 or len(intervals) < 3 or interval is None:
        label, details = "unassessable", {"reason": "template_warmup"}
    else:
        template = np.median(templates, axis=0)
        scale = np.linalg.norm(template)
        if scale < 1e-6:
            return "unassessable", {"reason": "inconsistent_template"}
        distance = 1 - np.clip(np.dot(template / scale, shape), -1.0, 1.0)
        ratio = interval / np.median(intervals)
        details = {"shape_distance": float(distance), "relative_rr": float(ratio)}
        if distance >= 0.20 and ratio <= 0.85:
            return "PVC_suspected", details
        if distance >= 0.20:
            return "unassessable", details | {"reason": "atypical_without_prematurity"}
        label = "non_pvc"
    templates.append(shape)
    del templates[:-TEMPLATE_LIMIT]
    if interval is not None and (not intervals or 0.75 <= interval / np.median(intervals) <= 1.35):
        intervals.append(interval)
        del intervals[:-TEMPLATE_LIMIT]
    return label, details


def check_pause(signal, fs, raw_start, left, right):
    """Require independent agreement on both endpoints and no intermediate beat."""
    first, last = left - raw_start, right - raw_start
    tolerance = max(1, round(0.10 * fs))
    if first < tolerance or last + tolerance >= len(signal):
        return "unassessable", "independent_detector_input_incomplete"
    try:
        peaks = xqrs_detect(signal, fs=fs, verbose=False)
    except (ValueError, RuntimeError, IndexError):
        return "unassessable", "independent_detector_unavailable"
    if (not np.any(np.abs(peaks - first) <= tolerance) or not np.any(np.abs(peaks - last) <= tolerance)
            or np.any((peaks > first + tolerance) & (peaks < last - tolerance))):
        return "unassessable", "peak_detectors_disagree"
    return "suspected", None
