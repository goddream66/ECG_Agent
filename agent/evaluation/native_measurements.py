"""Benchmark the production ECG measurements against local WFDB beat annotations."""

import argparse
from collections import Counter
from math import isfinite
from pathlib import Path

import numpy as np
import wfdb

from agent.data.adapters.wfdb import normalize_record_path, read_header, replay_wfdb, wfdb_manifest
from agent.data.assets import sha256
from agent.processing.measurements import EDGE_EXCLUSION_SECONDS, match_beats
from agent.processing.pipeline_orchestrator import ANALYZER_VERSION, analyze
from agent.schema import encode
from .cohort_metrics import ratio
from .event_metrics import summarize_boundaries
from .peak_comparison import PeakComparison, add_detector_argument


ORIGIN = "2000-01-01T00:00:00+00:00"
WINDOW_SECONDS = 10
STRIDE_SECONDS = 5


def measurement_report(windows, references, fs, tolerance_samples, *, measure=analyze):
    counts, choices = Counter(), Counter()
    agreements, detector_windows = [], []
    predicted, expected, rr_errors, median_rr_errors, hr_errors = [], [], [], [], []
    width, step = round(WINDOW_SECONDS * fs), round(STRIDE_SECONDS * fs)
    offset = (width - step) // 2
    scope_start = scope_end = None
    last_sample = None
    for window in windows:
        if window.fs != fs or (last_sample is not None and window.sample_start != last_sample + step):
            raise ValueError("native benchmark requires a fixed, contiguous window grid")
        last_sample = window.sample_start
        left = window.sample_start + offset
        right = left + step
        scope_start = left if scope_start is None else scope_start
        scope_end = right
        core = references[np.searchsorted(references, left):np.searchsorted(references, right)]
        expected.extend(core.tolist())
        measured = measure(window)
        comparison = measured.get("peak_comparison")
        if comparison:
            choices[comparison["selected_method"] or "withheld"] += 1
            detector_windows.append({"sample_start": window.sample_start, "sample_end": window.sample_end,
                                     "reason": measured["reason"], **comparison})
            if comparison["peak_agreement"] is not None:
                agreements.append(comparison["peak_agreement"])
        counts["windows"] += 1
        qualified = measured["quality"] == "usable"
        peaks = np.asarray(measured.get("stream_rpeak_sample_indices", ()), dtype=np.int64)
        if qualified:
            counts["windows_with_measurements"] += 1
            predicted.extend(peaks[(left <= peaks) & (peaks < right)].tolist())
        else:
            counts["reference_beats_in_abstained_windows"] += len(core)
            counts["abstentions_" + measured["reason"]] += 1

        edge = EDGE_EXCLUSION_SECONDS * fs
        first = window.sample_start + edge
        last = window.sample_start + width - edge
        inside = references[np.searchsorted(references, first):np.searchsorted(references, last)]
        if len(inside) < 3:
            continue
        counts["windows_with_reference_rate"] += 1
        if not qualified:
            continue
        median_rr_ms = float(np.median(np.diff(inside))) * 1000 / fs
        median_rr_errors.append(measured["median_rr_ms"] - median_rr_ms)
        hr_errors.append(measured["heart_rate_bpm"] - 60000 / median_rr_ms)

        previous = None
        for p, r in match_beats(peaks, inside, tolerance_samples):
            if previous == (p - 1, r - 1) and 2 * left <= inside[r - 1] + inside[r] < 2 * right:
                delta = (peaks[p] - peaks[p - 1]) - (inside[r] - inside[r - 1])
                rr_errors.append(float(delta) * 1000 / fs)
            previous = (p, r)
    if not counts["windows"]:
        raise ValueError("a complete native measurement window is required")
    errors = [(predicted[p] - expected[r]) * 1000 / fs for p, r in match_beats(predicted, expected, tolerance_samples)]
    tp = len(errors)
    return {
        "scored_sample_span": [scope_start, scope_end], **dict(counts),
        "detector_choices": dict(choices), "matched_peak_agreement": summarize_boundaries(agreements),
        "detector_windows": detector_windows,
        "measurement_window_coverage": ratio(counts["windows_with_measurements"], counts["windows"]),
        "reference_beats": len(expected), "published_beats": len(predicted),
        "tp": tp, "fp": len(predicted) - tp, "fn": len(expected) - tp,
        "rpeak_sensitivity": ratio(tp, len(expected)), "rpeak_ppv": ratio(tp, len(predicted)),
        "rpeak_timing_error_ms": summarize_boundaries(errors),
        "matched_adjacent_rr_error_ms": summarize_boundaries(rr_errors),
        "window_median_rr_error_ms": summarize_boundaries(median_rr_errors),
        "window_heart_rate_error_bpm": summarize_boundaries(hr_errors),
    }


def run(path, extension, lead, tolerance_ms, beat_symbols, *, detector=None):
    detector = detector or PeakComparison("native")
    provenance = detector.provenance()
    if not isfinite(tolerance_ms) or tolerance_ms <= 0:
        raise ValueError("beat tolerance must be positive and finite")
    path = normalize_record_path(path)
    header = read_header(path)
    if lead not in header.sig_name:
        raise ValueError("the requested lead is unavailable")
    lead_index = header.sig_name.index(lead)
    fs = float(header.fs)
    manifest, assets = wfdb_manifest(path)
    ann_path = path.with_name(f"{path.name}.{extension}")
    annotation_hash = sha256(ann_path)
    annotation = wfdb.rdann(str(path), extension)
    if annotation.fs is not None and annotation.fs != fs:
        raise ValueError("beat annotation sampling rate differs from the signal")
    beats = np.asarray(annotation.sample[np.isin(annotation.symbol, beat_symbols)], dtype=np.int64)
    if not len(beats) or beats[0] < 0 or beats[-1] >= header.sig_len or np.any(np.diff(beats) <= 0):
        raise ValueError("reference beats must be strictly ordered unique samples in the source signal")
    windows = replay_wfdb(path, patient=path.name, stream="native-measurement-benchmark", record=path.name,
                          start=ORIGIN, time_basis="replay", lead=lead, seconds=WINDOW_SECONDS, stride=STRIDE_SECONDS)
    result = measurement_report(windows, beats, fs, tolerance_ms * fs / 1000, measure=detector.measure)
    if wfdb_manifest(path)[0] != manifest or sha256(ann_path) != annotation_hash:
        raise ValueError("signal or beat annotation changed during evaluation")
    return {
        "schema_version": "1.0", "record_id": path.name, "lead": lead, "sampling_rate_hz": fs,
        "waveform_unit": header.units[lead_index], "wfdb_adc_gain": header.adc_gain[lead_index],
        "waveform_manifest_sha256": manifest, "waveform_assets": assets["assets"],
        "reference_extension": extension, "reference_sha256": annotation_hash, "beat_symbols": beat_symbols,
        "analyzer_version": ANALYZER_VERSION, "detector": provenance, "window_seconds": WINDOW_SECONDS, "stride_seconds": STRIDE_SECONDS,
        "beat_match_tolerance_ms": tolerance_ms, "beat_window_ownership": "center_stride",
        "hr_rr_reference_excludes_window_edges_seconds": EDGE_EXCLUSION_SECONDS,
    } | result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", type=Path, required=True, help="local WFDB record basename")
    parser.add_argument("--lead", required=True)
    parser.add_argument("--annotation", required=True, choices=("qrs", "qrsc", "atr"))
    parser.add_argument("--beat-symbol", action="append", required=True)
    parser.add_argument("--tolerance-ms", type=float, required=True)
    parser.add_argument("--output", type=Path, required=True)
    add_detector_argument(parser)
    args = parser.parse_args(argv)
    try:
        detector = PeakComparison(args.detector, args.peak_agreement_ms, args.minimum_peak_agreement)
        report = run(args.record, args.annotation, args.lead, args.tolerance_ms, sorted(set(args.beat_symbol)),
                     detector=detector)
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(encode(report) + "\n")
    except (ValueError, OSError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
