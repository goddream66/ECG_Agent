"""Freeze and materialize the first ECG Agent evaluation cohort on Hong."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
import io
import json
from math import isfinite
from pathlib import Path
import re
from statistics import quantiles
import subprocess


SEED = "ecg-agent-v1-2026-12-04"
MANIFEST = "V1_Experiment_Dataset_Manifest.csv"
INPUTS = "V1_Experiment_Dataset_Inputs.csv"
MUSIC_ORIGIN = "https://physionet-open.s3.amazonaws.com/music-sudden-cardiac-death/1.0.1"
MUSIC_INDEX = ("RECORDS", "subject-info.csv", "subject-info_codes.csv", "subject-info_definitions.csv", "SHA256SUMS.txt")
MUSIC_FIELDS = ("Number of ventricular premature beats in 24h", "Number of ventricular premature contractions per hour",
                "Extrasystole couplets", "Ventricular Extrasystole", "minimum RR (ms)", "Average RR (ms)",
                "maximum RR (ms)", "Longest RR pause (ms)", "Holter rhythm", "SDNN (ms)", "RMSSD (ms)")
WAVEFORM_FIELDS = ("dataset", "version", "patient_id", "record_id", "source_files", "sampling_rate_hz",
                   "leads", "duration_seconds", "split")
BEAT_SYMBOLS = frozenset("NLRBAaJSVrFejnE/fQ?")
NOISE_QUOTAS = {
    "clean_no_pvc": (8, 16), "clean_isolated_pvc": (9, 17), "n1_isolated_pvc": (9, 17),
    "n1_couplet": (6, 12), "n2_abstention": (8, 18),
}
QUALITY_LABEL = re.compile(r"^#\s*CLASS:\s*(Clean|N1|N2)\s*\|.*?\bEVENTS:\s*(.*)$", re.MULTILINE)
NOISE_ID = re.compile(r"(\d+)-\d+")
MUSIC_RECORD = re.compile(r"Holter_ECG/(P\d{4})")


def order(*parts):
    return sha256(json.dumps((SEED, *parts)).encode()).hexdigest()


def digest(path):
    checksum = sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


def csv_rows(path, *, delimiter=","):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return [
            {" ".join(key.split()): (value or "").strip() for key, value in row.items() if key is not None}
            for row in csv.DictReader(file, delimiter=delimiter)
        ]


def manifests_csv(rows, fields):
    result = io.StringIO(newline="")
    writer = csv.DictWriter(result, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return result.getvalue()


def freeze(path, content):
    try:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(content)
    except FileExistsError:
        if path.read_text(encoding="utf-8") != content:
            raise ValueError(f"existing frozen artifact differs: {path}")


def inventory_file(path):
    if not path.is_file() or not path.stat().st_size:
        raise ValueError(f"missing or empty source file: {path}")
    return path.as_posix()


def sample(dataset, version, patient, record, *, files, fs, leads, duration, split, tasks, reference, reason, stratum):
    return dict(dataset=dataset, version=version, patient_id=patient, record_id=record,
                source_files=json.dumps([path.as_posix() for path in files]), sampling_rate_hz=fs,
                leads=json.dumps(list(leads)), duration_seconds=round(duration, 6), split=split,
                task_tags=tasks, reference_source=reference, selection_reason=reason, stratum=stratum)


def wfdb_info(header, *, raw_required):
    lines = [line.split() for line in header.read_text(encoding="utf-8-sig").splitlines()
             if line.strip() and not line.startswith("#")]
    name, leads, fs, size = lines[0][:4]
    count, rate, length = int(leads), float(fs.split("/")[0]), int(size)
    data = header.with_suffix(".dat")
    if (name != header.stem or count < 1 or length < 1 or rate <= 0 or not isfinite(rate)
            or len(lines) != count + 1 or any(not line or line[0] != data.name for line in lines[1:])):
        raise ValueError(f"unexpected single-file WFDB header: {header}")
    if raw_required:
        inventory_file(data)
    return count, rate, length, [line[-1] for line in lines[1:]]


def noise_stratum(header, rate, length):
    from wfdb import rdann

    result = QUALITY_LABEL.search(header.read_text(encoding="utf-8-sig"))
    if result is None or length < 5 * rate:
        return None
    quality, events = result.groups()
    if quality == "N2":
        return "n2_abstention"
    tags = {tag.strip() for tag in events.split("|")}
    if quality == "N1" and not tags.intersection({"VPB", "V Couplet"}):
        return None
    annotation = rdann(str(header.with_suffix("")), "atr")
    beats = [symbol for position, symbol in zip(annotation.sample, annotation.symbol)
             if 0 <= position < length and symbol in BEAT_SYMBOLS]
    couplet = any(a == b == "V" for a, b in zip(beats, beats[1:]))
    if quality == "Clean" and "V" not in beats and beats and set(beats) == {"N"}:
        return "clean_no_pvc"
    if quality == "N1" and couplet and "V Couplet" in tags:
        return "n1_couplet"
    if "V" in beats and not couplet and "V Couplet" not in tags:
        return "clean_isolated_pvc" if quality == "Clean" else "n1_isolated_pvc"
    return None


def noise_selection(root):
    directory = root / "noise-holter" / "v1.0.0"
    roster = {Path(line.strip()).name for line in (directory / "RECORDS").read_text().splitlines() if line.strip()}
    candidates = defaultdict(list)
    for header in sorted(directory.rglob("*.hea")):
        record = header.stem
        identity = NOISE_ID.fullmatch(record)
        if not identity or record not in roster:
            continue
        annotation = header.with_suffix(".atr")
        inventory_file(annotation)
        _, rate, length, leads = wfdb_info(header, raw_required=True)
        stratum = noise_stratum(header, rate, length)
        if stratum is None:
            continue
        patient = "noise-" + identity[1]
        # Assign all strips and leads from one documented patient prefix to one split.
        split = "Development" if int(order("noise-split", patient)[:8], 16) % 3 == 0 else "Test"
        tasks = "quality_abstention;coverage" if stratum == "n2_abstention" else "pvc_beat;quality"
        if stratum == "n1_couplet":
            tasks += ";ventricular_couplet"
        row = sample("noise-holter", "1.0.0", patient, record, files=[header, header.with_suffix(".dat")],
                     fs=rate, leads=leads, duration=length / rate, split=split, tasks=tasks,
                     reference=f"{annotation.as_posix()} | CLASS/EVENTS in {header.as_posix()}",
                     reason="grouped by published patient prefix, then sampled by stratum",
                     stratum=stratum)
        candidates[split, stratum].append(row)
    chosen = []
    for i, split in enumerate(("Development", "Test")):
        couplet_count = min(NOISE_QUOTAS["n1_couplet"][i], len(candidates[split, "n1_couplet"]))
        if not couplet_count:
            raise ValueError(f"Noise Holter {split} has no eligible N1 couplets")
        shortfall = NOISE_QUOTAS["n1_couplet"][i] - couplet_count
        quotas = {label: pair[i] for label, pair in NOISE_QUOTAS.items()}
        quotas.update(n1_couplet=couplet_count, n1_isolated_pvc=quotas["n1_isolated_pvc"] + shortfall)
        for label, quota in quotas.items():
            options = sorted(candidates[split, label], key=lambda row: order("noise-sample", row["record_id"]))
            if len(options) < quota:
                raise ValueError(f"Noise Holter {split}/{label} has {len(options)} eligible strips, needs {quota}")
            seen = Counter()
            ranked = []
            for row in options:
                patient_id = row["patient_id"]
                ranked.append((seen[patient_id], row))
                seen[patient_id] += 1
            chosen.extend(row for _, row in sorted(ranked, key=lambda item: item[0])[:quota])
    return chosen, {f"{split}/{label}": len(rows) for (split, label), rows in sorted(candidates.items())}


def iridia_selection(root, historical_split):
    directory = root / "iridia-af" / "v1.0.1"
    metadata = directory / "iridia-af-metadata-v1.0.1.csv"
    meta = {row["record_id"]: row for row in csv_rows(metadata)}
    reference_root = directory / "iridia-af-records-v1.0.1"
    historical = csv_rows(historical_split)
    split_by_patient = defaultdict(set)
    for row in historical:
        split_by_patient[row["patient_id"]].add(row["split"])
    if any(len(roles) != 1 for roles in split_by_patient.values()):
        raise ValueError("historical IRIDIA split mixes patient groups")
    by_event = defaultdict(list)
    priority = {"zero": 0, "one_or_two": 1, "three_or_more": 2}
    metadata_digest = digest(metadata)
    for row in historical:
        if row["split"] != "test":
            continue
        record, patient = row["record_id"], row["patient_id"]
        source = meta[record]
        expected_patient = sha256(json.dumps(("iridia_af", "1.0.1", source["patient_id"]), ensure_ascii=False,
                                              sort_keys=True).encode()).hexdigest()
        if row["metadata_sha256"] != metadata_digest or patient != expected_patient:
            raise ValueError(f"IRIDIA historical split metadata mismatch on {record}")
        folder = reference_root / record
        annotation = folder / f"{record}_ecg_labels.csv"
        if digest(annotation) != row["annotation_sha256"]:
            raise ValueError(f"IRIDIA reference checksum mismatch on {record}")
        event_rows = csv_rows(annotation)
        pattern = re.compile(rf"{re.escape(record)}_ecg_(\d+)\.h5")
        indexed = sorted((int(match[1]), path) for path in folder.glob(f"{record}_ecg_*.h5")
                         if (match := pattern.fullmatch(path.name)))
        files = [path for _, path in indexed]
        expected = int(source["record_files"])
        if [index for index, _ in indexed] != list(range(expected)):
            raise ValueError(f"IRIDIA waveform parts differ from the metadata on {record}")
        for path in files:
            inventory_file(path)
        events = int(row["record_reference_events"])
        if len(event_rows) != events:
            raise ValueError(f"IRIDIA reference counts differ from the historical split on {record}")
        label = "zero" if events == 0 else "one_or_two" if events <= 2 else "three_or_more"
        crosses_part = any(event["start_file_index"] != event["end_file_index"] for event in event_rows)
        by_event[label].append((record, patient, files, int(source["record_samples"]), annotation, label, crosses_part))
    used, benchmark = set(), []
    for label in sorted(priority, key=lambda key: (len(by_event[key]), priority[key])):
        candidates = sorted(by_event[label], key=lambda row: order("iridia-benchmark", row[0]))
        unique = {}
        for row in candidates:
            if row[1] not in used:
                unique.setdefault(row[1], row)
        picked = list(unique.values())[:4]
        benchmark.extend(picked)
        used.update(row[1] for row in picked)
    pool = sorted((row for rows in by_event.values() for row in rows), key=lambda row: order("iridia-remainder", row[0]))
    for row in pool:
        if len(benchmark) == 12:
            break
        if row[1] not in used:
            used.add(row[1])
            benchmark.append(row)
    if len(benchmark) != 12:
        raise ValueError("IRIDIA historical test partition cannot supply 12 distinct patients")
    reliability = []
    for row in sorted(pool, key=lambda entry: (not entry[6], -len(entry[2]), -entry[3],
                                               order("iridia-reliability", entry[0]))):
        if len(reliability) == 2:
            break
        if len(row[2]) > 1 and row[1] not in used:
            reliability.append(row)
            used.add(row[1])
    if len(reliability) != 2:
        raise ValueError("cannot prepare two disjoint multi-file IRIDIA reliability records")
    rows = []
    for subset, selection in (("benchmark", benchmark), ("reliability", reliability)):
        for record, patient, files, samples, annotation, label, crosses_part in selection:
            task = "af_10s_stride_5s;episode;lifecycle;proactive_task;historical_qa" if subset == "benchmark" else (
                "continuous_replay;cross_file_continuity;checkpoint_resume;alert_deduplication")
            rows.append(sample("iridia-af", "1.0.1", patient, record, files=files, fs=200, leads=["I", "II"],
                               duration=samples / 200, split="Test", tasks=task, reference=annotation.as_posix(),
                               reason=("historical patient-level test partition; reference AF crosses a file boundary"
                                       if subset == "reliability" and crosses_part else
                                       "selected from the frozen historical patient-level test partition"),
                               stratum=f"{subset}/{label}"))
    return rows, {label: len(options) for label, options in sorted(by_event.items())}


def number(value):
    try:
        result = float(value.replace(",", "."))
    except (AttributeError, ValueError):
        return None
    return result if isfinite(result) and result >= 0 else None


def music_directory(root):
    return root / "music" / "v1.0.1"


def music_checksums(directory):
    checksums = {}
    for line in (directory / "SHA256SUMS.txt").read_text().splitlines():
        checksum, name = line.split(maxsplit=1)
        if not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError("unexpected MUSIC SHA256SUMS format")
        checksums[name.lstrip("*").removeprefix("./")] = checksum
    return checksums


def get_music_file(directory, relative, checksum=None):
    path = directory / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.stat().st_size and (checksum is None or digest(path) == checksum):
            return path
        raise ValueError(f"existing MUSIC file failed verification: {path}")
    partial = path.with_name(path.name + ".part")
    if not (partial.exists() and checksum and digest(partial) == checksum):
        subprocess.run(
            ["curl", "--fail", "--silent", "--show-error", "--location", "--retry", "2",
             "--connect-timeout", "12", "--speed-limit", "1024", "--speed-time", "75", "--continue-at", "-",
             "--output", str(partial), f"{MUSIC_ORIGIN}/{relative}"],
            check=True,
        )
    if not partial.stat().st_size or checksum and digest(partial) != checksum:
        raise ValueError(f"downloaded MUSIC file failed verification: {partial}")
    partial.replace(path)
    return path


def music_selection(root):
    directory = music_directory(root)
    for item in MUSIC_INDEX:
        get_music_file(directory, item)
    checksums = music_checksums(directory)
    for item in MUSIC_INDEX[:-1]:
        if digest(directory / item) != checksums[item]:
            raise ValueError(f"MUSIC index checksum mismatch: {item}")
    records = {match[1] for line in (directory / "RECORDS").read_text().splitlines()
               if (match := MUSIC_RECORD.fullmatch(line.strip()))}
    candidates = []
    for row in csv_rows(directory / "subject-info.csv", delimiter=";"):
        if row["Holter available"] != "1" or row["Patient ID"] not in records:
            continue
        values = {field: number(row[field]) for field in MUSIC_FIELDS}
        if values[MUSIC_FIELDS[0]] is not None and values["maximum RR (ms)"]:
            candidates.append((row["Patient ID"], values))
    low, high = quantiles([values[MUSIC_FIELDS[0]] for _, values in candidates], n=3, method="inclusive")
    grouped = defaultdict(list)
    for record, values in candidates:
        pvc = values[MUSIC_FIELDS[0]]
        grouped["low" if pvc <= low else "mid" if pvc <= high else "high"].append((record, values))
    rows, gold = [], []
    for label in ("low", "mid", "high"):
        options = grouped[label].copy()
        modes = (
            ("prefer_reported_pause_sinus", lambda v: (not v["Longest RR pause (ms)"], v["Holter rhythm"] != 0)),
            ("prefer_reported_pause_other", lambda v: (not v["Longest RR pause (ms)"],
                                                         v["Holter rhythm"] not in (1, 2, 3))),
            ("prefer_shorter_max_rr_sinus", lambda v: (v["Holter rhythm"] != 0, v["maximum RR (ms)"])),
            ("prefer_longer_max_rr_other", lambda v: (v["Holter rhythm"] not in (1, 2, 3), -v["maximum RR (ms)"])),
        )
        if len(options) < len(modes):
            raise ValueError(f"MUSIC {label} PVC burden group cannot supply four cases")
        for profile, rank in modes:
            pick = min(options, key=lambda entry: (rank(entry[1]), order("music", label, profile, entry[0])))
            options.remove(pick)
            record, values = pick
            relative = f"Holter_ECG/{record}"
            header = get_music_file(directory, relative + ".hea", checksums[relative + ".hea"])
            _, fs, length, leads = wfdb_info(header, raw_required=False)
            gold.append({"record_id": record, **values})
            rows.append(sample("music", "1.0.1", record, record, files=[header, header.with_suffix(".dat")],
                               fs=fs, leads=leads, duration=length / fs, split="Test",
                               tasks="whole_record_pvc_count;maximum_rr;longest_rr_pause;coverage",
                               reference=(directory / "subject-info.csv").as_posix(),
                               reason="challenge cohort sampled from available Holters by PVC and RR/rhythm strata",
                               stratum=f"{label}/{profile}"))
    return rows, gold, {
        "eligible_cases": len(candidates), "pvc_count_tercile_boundaries": [low, high],
        "selected_with_reported_positive_pause": sum(bool(row["Longest RR pause (ms)"]) for row in gold),
        "selected_holter_rhythm_counts": dict(Counter(str(row["Holter rhythm"]) for row in gold)),
    }


def plan(root, out, historical_split):
    noise, noise_pools = noise_selection(root)
    iridia, iridia_pools = iridia_selection(root, historical_split)
    music, gold, music_pools = music_selection(root)
    rows = noise + iridia + music
    if len({(row["dataset"], row["record_id"]) for row in rows}) != len(rows):
        raise ValueError("a record appears more than once in the frozen manifest")
    roles = defaultdict(set)
    for row in rows:
        roles[row["dataset"], row["patient_id"]].add(row["split"])
    if any(len(splits) != 1 for splits in roles.values()):
        raise ValueError("patient appears in multiple splits")
    out.mkdir(parents=True, exist_ok=True)
    fields = WAVEFORM_FIELDS + ("task_tags", "reference_source", "selection_reason", "stratum")
    freeze(out / MANIFEST, manifests_csv(rows, fields))
    freeze(out / INPUTS, manifests_csv(rows, WAVEFORM_FIELDS))
    freeze(out / "MUSIC_Evaluation_Reference.csv", manifests_csv(gold, ("record_id", *MUSIC_FIELDS)))
    counts = Counter((row["dataset"], row["split"], row["stratum"]) for row in rows)
    audit = {
        "seed": SEED, "manifest_sha256": digest(out / MANIFEST), "input_manifest_sha256": digest(out / INPUTS),
        "iridia_parent_split": historical_split.as_posix(), "iridia_parent_split_sha256": digest(historical_split),
        "noise_eligible_counts": noise_pools, "iridia_test_eligible_counts": iridia_pools, "music_eligible_counts": music_pools,
        "sample_counts": {"/".join(parts): total for parts, total in sorted(counts.items())},
        "records": dict(Counter(row["dataset"] for row in rows)),
    }
    freeze(out / "selection_audit.json", json.dumps(audit, indent=2, sort_keys=True) + "\n")
    print(json.dumps(audit, sort_keys=True), flush=True)


def materialize(root, out, workers):
    path = out / MANIFEST
    audit = json.loads((out / "selection_audit.json").read_text())
    if digest(path) != audit["manifest_sha256"] or digest(out / INPUTS) != audit["input_manifest_sha256"]:
        raise ValueError("frozen manifest changed after selection")
    rows = csv_rows(path)
    directory = music_directory(root)
    checksums = music_checksums(directory)
    music_ids = [row["record_id"] for row in rows if row["dataset"] == "music"]
    if len(music_ids) != 12 or len(set(music_ids)) != 12 or any(not re.fullmatch(r"P\d{4}", key) for key in music_ids):
        raise ValueError("MUSIC download requires exactly the 12 frozen, unique Holter IDs")

    def fetch(record):
        name = f"Holter_ECG/{record}.dat"
        path = get_music_file(directory, name, checksums[name])
        print(f"verified {record} ({path.stat().st_size} bytes)", flush=True)
        return record, path.stat().st_size

    with ThreadPoolExecutor(max_workers=workers) as pool:
        music_bytes = dict(pool.map(fetch, music_ids))
    for row in rows:
        for source in json.loads(row["source_files"]):
            inventory_file(Path(source))
    report = {"status": "verified", "manifest_sha256": digest(path), "records": audit["records"],
              "music_verified_waveform_bytes": music_bytes, "music_total_waveform_bytes": sum(music_bytes.values()),
              "verification": "all manifest waveform paths present; MUSIC official SHA256 verified"}
    freeze(out / "materialization_audit.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    stages = parser.add_subparsers(dest="stage", required=True)
    for name in ("plan", "fetch"):
        command = stages.add_parser(name)
        command.add_argument("--datasets", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
        if name == "plan":
            command.add_argument("--iridia-split", type=Path, required=True)
        else:
            command.add_argument("--workers", type=int, default=3, choices=range(1, 5))
    args = parser.parse_args()
    if args.stage == "plan":
        plan(args.datasets, args.output, args.iridia_split)
    else:
        materialize(args.datasets, args.output, args.workers)


if __name__ == "__main__":
    main()
