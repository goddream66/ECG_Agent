"""Freeze an IRIDIA-AF patient-grouped experimental split."""

import argparse
from collections import defaultdict
import csv
from fractions import Fraction
from pathlib import Path

from agent.data.adapters.iridia_af import NAMESPACE, VERSION
from agent.data.assets import sha256
from agent.schema import encode, stable_id


SPLITS = ("train", "validation", "test")
SPLIT_ALGORITHM = "seeded_grouped_event_count_v1"
FIELDS = (
    "schema_version", "dataset_version", "split_version", "split_id", "split", "patient_id", "record_id",
    "patient_records", "patient_reference_events", "record_reference_events", "metadata_sha256", "annotation_sha256",
)


def patient_groups(metadata, records):
    """Audit identity and annotation counts using evaluation files only."""
    groups = defaultdict(list)
    seen = set()
    with metadata.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            patient, record = row.get("patient_id"), row.get("record_id")
            if not patient or not record or Path(record).name != record or "/" in record or "\\" in record or record in seen:
                raise ValueError("metadata requires nonempty patient IDs and unique local record IDs")
            seen.add(record)
            label = records / record / f"{record}_ecg_labels.csv"
            annotation_hash = sha256(label)
            with label.open(encoding="utf-8-sig", newline="") as annotations:
                reader = csv.DictReader(annotations)
                if not {"start_file_index", "start_qrs_index", "end_file_index", "end_qrs_index"} <= set(reader.fieldnames or ()):
                    raise ValueError(f"record {record} has no recognized ECG annotation header")
                events = sum(1 for _ in reader)
            patient_id = stable_id(NAMESPACE, VERSION, patient)
            groups[patient_id].append((record, events, annotation_hash))
    return groups


def quotas(size, fractions):
    exact = [size * part for part in fractions]
    counts = [int(value) for value in exact]
    order = sorted(range(len(SPLITS)), key=lambda i: (counts[i] - exact[i], i))
    for i in order[:size - sum(counts)]:
        counts[i] += 1
    if min(counts) < 1:
        raise ValueError("the requested fractions must allocate at least one patient to each split")
    return counts


def make_split(metadata, records, *, fractions, seed, version):
    if type(seed) is not int or not isinstance(version, str) or not version.strip():
        raise ValueError("split requires an integer seed and a nonempty version")
    fractions = tuple(Fraction(str(item)) for item in fractions)
    if len(fractions) != len(SPLITS) or min(fractions) <= 0 or sum(fractions) != 1:
        raise ValueError("train, validation and test fractions must be positive and sum to one")
    metadata, records = Path(metadata), Path(records)
    metadata_hash = sha256(metadata)
    groups = patient_groups(metadata, records)
    total = len(groups)
    counts = quotas(total, fractions)
    patient_events = {patient: sum(entry[1] for entry in rows) for patient, rows in groups.items()}
    patients = sorted(groups, key=lambda patient: (-patient_events[patient], stable_id(seed, patient)))
    used = [0] * len(SPLITS)
    assignments = {}
    for position, patient in enumerate(patients, 1):
        available = (i for i in range(len(SPLITS)) if used[i] < counts[i])
        chosen = max(available, key=lambda i: (position * counts[i] - used[i] * total, -i))
        used[chosen] += 1
        assignments[patient] = SPLITS[chosen]

    split_id = stable_id(
        SPLIT_ALGORITHM, VERSION, version, seed, [str(value) for value in fractions], metadata_hash,
        [(patient, assignments[patient], sorted(groups[patient])) for patient in sorted(groups)],
    )
    rows = [
        dict(schema_version="1.0", dataset_version=VERSION, split_version=version, split_id=split_id,
             split=assignments[patient], patient_id=patient, record_id=record, patient_records=len(groups[patient]),
             patient_reference_events=patient_events[patient], record_reference_events=events,
             metadata_sha256=metadata_hash, annotation_sha256=annotation_hash)
        for patient in sorted(groups)
        for record, events, annotation_hash in sorted(groups[patient])
    ]
    summary = {
        "split_id": split_id, "split_version": version, "algorithm": SPLIT_ALGORITHM, "seed": seed,
        "fractions": dict(zip(SPLITS, (str(value) for value in fractions))),
        "patient_counts": dict(zip(SPLITS, counts)),
        "record_counts": {part: sum(row["split"] == part for row in rows) for part in SPLITS},
        "reference_event_counts": {
            part: sum(row["record_reference_events"] for row in rows if row["split"] == part) for part in SPLITS
        },
        "patients_with_multiple_records": sum(len(group) > 1 for group in groups.values()),
    }
    return rows, summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", required=True)
    parser.add_argument("--records", required=True, help="directory with official IRIDIA-AF record directories")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--seed", required=True, type=int)
    parser.add_argument("--fractions", required=True, nargs=3, metavar="FRACTION")
    args = parser.parse_args(argv)
    try:
        rows, summary = make_split(args.metadata, args.records, fractions=args.fractions, seed=args.seed,
                                   version=args.version)
        with args.output.open("x", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        summary["manifest_sha256"] = sha256(args.output)
    except (OSError, ValueError, ZeroDivisionError) as exc:
        parser.exit(1, f"{exc}\n")
    print(encode(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
