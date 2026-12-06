"""Audit the native signal quality gate against Noise Holter v1.0.0 strip labels."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
import re

import numpy as np
import wfdb

from agent.data.adapters.wfdb import read_header, wfdb_manifest
from agent.data.assets import sha256
from agent.processing.pipeline_orchestrator import ANALYZER_VERSION, analyze
from agent.processing.quality import RAW_DIAGNOSTICS_VERSION, UNIT_TO_MV
from agent.schema import SignalWindow, encode
from .cohort_metrics import ratio
from .peak_comparison import PeakComparison, add_detector_argument


CLASSES = ("Clean", "N1", "N2")
FS = 200
ORIGIN = "2000-01-01T00:00:00+00:00"
SEGMENT_ID = re.compile(r"([0-9]+)-[0-9]+")
LABEL_FIELDS = re.compile(r"^\s*CLASS:\s*(Clean|N1|N2)\s*\|\s*NOISE:\s*([^|]+?)\s*(?:\||$)")


def reference_label(comments):
    rows = [line.lstrip() for line in comments if line.lstrip().startswith("CLASS:")]
    match = LABEL_FIELDS.match(rows[0]) if len(rows) == 1 else None
    if match is None:
        raise ValueError("a Noise Holter segment requires a unique CLASS and NOISE header comment")
    return match.groups()


def record_paths(data, records, checksums=None):
    identities = [Path(entry.strip()).name for entry in records.read_text(encoding="utf-8-sig").splitlines()
                  if entry.strip()]
    if not identities or len(identities) != len(set(identities)) or any(
            not SEGMENT_ID.fullmatch(identity) for identity in identities):
        raise ValueError("RECORDS must provide unique Noise Holter segment identifiers")
    wanted = set(identities)
    paths = {}
    for header in data.rglob("*.hea"):
        if header.stem not in wanted:
            continue
        if header.stem in paths or not header.resolve().is_relative_to(data.resolve()):
            raise ValueError(f"ambiguous or out-of-directory Noise Holter segment {header.stem}")
        paths[header.stem] = header.with_suffix("")
    missing = wanted - paths.keys()
    if missing:
        if checksums is None:
            raise ValueError(f"{len(missing)} Noise Holter headers are missing, e.g. {min(missing)}")
        published = set()
        for line in checksums.read_text(encoding="utf-8-sig").splitlines():
            digest, path = line.split(maxsplit=1)
            if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise ValueError("invalid Noise Holter checksum manifest")
            published.add(Path(path.lstrip("*")).name)
        incomplete = {identity for identity in missing if {identity + ".hea", identity + ".dat"} & published}
        if incomplete:
            raise ValueError(f"{len(incomplete)} checksummed Noise Holter records are missing, e.g. {min(incomplete)}")
    return [paths[identity] for identity in identities if identity in paths], sorted(missing)


def score_strip(path, window_seconds, stride_seconds, lead, diagnostics, *, measure=analyze, measurement_metrics=None):
    header = read_header(path)
    reference, noise_type = reference_label(header.comments)
    fs = float(header.fs)
    channels = [i for i, name in enumerate(header.sig_name) if lead is None or name == lead]
    supported = [i for i in channels if header.units[i].lower() in UNIT_TO_MV]
    result = {
        "segment": path.name, "segment_id_prefix": SEGMENT_ID.fullmatch(path.name)[1], "reference_quality": reference,
        "noise_type": noise_type, "samples": header.sig_len, "sampling_rate_hz": fs,
        "published_leads": header.sig_name, "lead_metrics": [],
    }
    if fs != FS:
        return result | {"exclusion": "different_sampling_rate"}
    if not channels:
        return result | {"exclusion": "lead_not_published"}
    if not supported:
        return result | {"exclusion": "unsupported_units"}
    width, stride = FS * window_seconds, FS * stride_seconds
    if header.sig_len < width:
        return result | {"exclusion": "shorter_than_window"}
    source, assets = wfdb_manifest(path)
    waveform = wfdb.rdrecord(str(path), channels=supported)
    for column, channel in enumerate(supported):
        lead_name, unit = header.sig_name[channel], header.units[channel]
        counts, detector_windows = Counter(), []
        for start in range(0, header.sig_len - width + 1, stride):
            window = SignalWindow(
                result["segment_id_prefix"], f"{path.name}:{lead_name}", path.name, ORIGIN, "replay",
                start, fs, lead_name, unit, str(path), waveform.p_signal[start:start + width, column],
            )
            measurement = measure(window)
            comparison = measurement.get("peak_comparison")
            if comparison:
                counts["selected:" + (comparison["selected_method"] or "withheld")] += 1
                detector_windows.append({"sample_start": start, "sample_end": start + width,
                                         "reason": measurement["reason"], **comparison})
            if measurement_metrics is not None:
                features = measurement.get("measurement_quality", {}) | (comparison or {})
                for name in ("valid_rr_ratio", "median_absolute_rr_deviation_ms", "peak_agreement"):
                    if features.get(name) is not None:
                        measurement_metrics[reference][name].append(features[name])
            for name, value in measurement["raw_quality_assessment"]["metrics"].items():
                diagnostics[reference][name].append(value)
            counts["windows"] += 1
            if measurement["raw_quality_status"] == "usable":
                counts["raw_accepted"] += 1
            if measurement["quality"] == "usable":
                counts["measurement_accepted"] += 1
            else:
                counts["reason:" + measurement["reason"]] += 1
        result["lead_metrics"].append({"lead": lead_name, "unit": unit, "counts": dict(counts),
                                       **({"detector_windows": detector_windows} if detector_windows else {})})
    return result | {"waveform_manifest_sha256": source, "waveform_assets": assets["assets"]}


def summarize(strips):
    classes = defaultdict(Counter)
    coverage = defaultdict(set)
    excluded = defaultdict(Counter)
    leads = defaultdict(Counter)
    for row in strips:
        label = row["reference_quality"]
        if "exclusion" in row:
            excluded[label][row["exclusion"]] += 1
            continue
        coverage[label].add(row["segment_id_prefix"])
        classes[label]["segments"] += 1
        for channel in row["lead_metrics"]:
            classes[label].update(channel["counts"])
            leads[(label, channel["lead"])].update(channel["counts"])
    by_class = {}
    for label in CLASSES:
        counts = classes[label]
        row = {"evaluated_segments": counts["segments"], "distinct_segment_id_prefixes": len(coverage[label]),
               "lead_windows": counts["windows"], "raw_accepted_windows": counts["raw_accepted"],
               "measurement_accepted_windows": counts["measurement_accepted"], "excluded_segments": dict(excluded[label]),
               "measurement_abstention_reasons": {k[7:]: v for k, v in counts.items() if k.startswith("reason:")},
               "detector_choices": {k[9:]: v for k, v in counts.items() if k.startswith("selected:")}}
        row.update(
            raw_rejection_rate=ratio(counts["windows"] - counts["raw_accepted"], counts["windows"]),
            measurement_rejection_rate=ratio(counts["windows"] - counts["measurement_accepted"], counts["windows"]),
        )
        by_class[label] = row
    return {
        "by_reference_class": by_class,
        "by_reference_class_and_lead": [
            {"class": label, "lead": lead_name, "lead_windows": c["windows"],
             "raw_accepted_windows": c["raw_accepted"], "measurement_accepted_windows": c["measurement_accepted"]}
            for (label, lead_name), c in sorted(leads.items())
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="directory containing the published WFDB files")
    parser.add_argument("--records", type=Path, required=True, help="published Noise Holter RECORDS roster")
    parser.add_argument("--published-checksums", type=Path, help="account for roster entries unpublished in the checksum manifest")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--lead", help="evaluate only this published lead name (otherwise evaluate each lead separately)")
    parser.add_argument("--window-seconds", type=int, choices=(5, 10), default=10)
    add_detector_argument(parser)
    args = parser.parse_args(argv)
    try:
        detector = PeakComparison(args.detector, args.peak_agreement_ms, args.minimum_peak_agreement)
        provenance = detector.provenance()
        records_hash = sha256(args.records)
        checksums_hash = sha256(args.published_checksums) if args.published_checksums else None
        paths, unavailable = record_paths(args.data, args.records, args.published_checksums)
        if not paths:
            raise ValueError("no published Noise Holter segments are available")
        diagnostics = defaultdict(lambda: defaultdict(list))
        measurement_metrics = defaultdict(lambda: defaultdict(list))
        strips = [score_strip(path, args.window_seconds, 5, args.lead, diagnostics, measure=detector.measure,
                              measurement_metrics=measurement_metrics) for path in paths]
        if sha256(args.records) != records_hash or (
            args.published_checksums and sha256(args.published_checksums) != checksums_hash
        ):
            raise ValueError("Noise Holter roster or checksum manifest changed during evaluation")
        report = {
            "schema_version": "1.0", "dataset_version": "1.0.0", "dataset_name": "Noise Holter",
            "records_sha256": records_hash, "published_checksums_sha256": checksums_hash,
            "listed_segments": len(paths) + len(unavailable), "available_segments": len(paths),
            "unpublished_roster_entries": unavailable, "analyzer_version": ANALYZER_VERSION,
            "window_seconds": args.window_seconds, "stride_seconds": 5, "lead_filter": args.lead,
            "reference_scope": "published_expert_strip_quality_per_published_lead",
            "evaluation_unit": "lead_window", "prediction_semantics": "raw_gate_and_native_measurement_eligibility",
            "raw_diagnostics_version": RAW_DIAGNOSTICS_VERSION, "detector": provenance,
            "measurement_diagnostics_by_reference_class": {
                label: {name: {"count": len(values), "median": float(np.median(values)),
                               "p95": float(np.percentile(values, 95))}
                        for name, values in metrics.items()}
                for label, metrics in measurement_metrics.items()
            },
            "raw_diagnostics_by_reference_class": {
                label: {name: {"count": len(values), "median": float(np.median(values)),
                               "p95": float(np.percentile(values, 95))}
                        for name, values in metrics.items()}
                for label, metrics in diagnostics.items()
            },
            **summarize(strips), "segments": strips,
        }
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(encode(report) + "\n")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
