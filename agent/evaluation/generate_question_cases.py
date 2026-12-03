"""Generate ECG window questions and temporal controls from a frozen snapshot."""

import argparse
from bisect import insort
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from agent.data.assets import sha256
from agent.schema import encode, shift, stable_id
from .agent_questions import SCHEMA_VERSION, SPLITS


_WINDOW_TOOL = "get_ecg_window_analysis"


def _window_cases(row, split):
    window_id, patient, stream, end, processed, body = row
    measurement = json.loads(body)["measurement"]
    group = stable_id("ecg-window-questions-1", patient, stream, window_id)
    identity = {
        "question_group": group, "patient": patient, "stream": stream, "split": split,
        "intent": "ecg-window-analysis", "allowed_tools": [_WINDOW_TOOL], "required_tools": [_WINDOW_TOOL],
    }
    parameters = {"window_id": window_id, "until": end, "available_by": processed}
    checks = [{"path": "/facts/window_id", "value": window_id}]
    for key in ("quality", "heart_rate_bpm", "median_rr_ms"):
        checks.append({"path": f"/facts/measurement/{key}", "value": measurement[key]})
    yield identity | {
        "case_id": stable_id(group, "positive"),
        "question": "这段 ECG 窗口中，当前可用的心率和 RR 间期是多少？",
        "parameters": parameters, "status": "evidence_available", "facts": checks,
        "required_evidence": [{"evidence_type": "signal_window", "window_id": window_id}],
    }
    yield identity | {
        "case_id": stable_id(group, "before-evidence"),
        "question": "截止所给时点，这个窗口已有可用的 ECG 测量吗？",
        "parameters": parameters | {"available_by": shift(processed, -0.000001)},
        "status": "needs_review",
        "facts": [{"path": "/facts", "value": None}, {"path": "/evidence", "value": []}],
    }


def generate_question_protocol(snapshot, patient_splits, *, windows_per_patient=2, seed=0):
    """Derive gold from committed native records without calling the Agent."""
    snapshot = Path(snapshot).resolve(strict=True)
    if (not isinstance(patient_splits, dict) or not patient_splits
            or any(not isinstance(patient, str) or not patient or split not in SPLITS
                   for patient, split in patient_splits.items())):
        raise ValueError("provide a patient-to-split map")
    if type(windows_per_patient) is not int or not 1 <= windows_per_patient <= 100:
        raise ValueError("windows per patient must be in [1, 100]")
    if any(Path(str(snapshot) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("use a standalone SQLite backup")
    checksum = sha256(snapshot)
    selected = defaultdict(list)
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        for row in source.execute("SELECT id,patient,stream,end,processed,body FROM windows"):
            if row[1] not in patient_splits:
                continue
            pool = selected[row[1]]
            insort(pool, (stable_id(seed, row[1], row[2], row[0]), row))
            if len(pool) > windows_per_patient:
                pool.pop()
    if sha256(snapshot) != checksum:
        raise ValueError("snapshot content changed while selecting cases")
    if set(patient_splits) - set(selected):
        raise ValueError("the requested split map contains patients without committed windows")
    cases = [case for patient in sorted(selected) for _, row in selected[patient]
             for case in _window_cases(row, patient_splits[patient])]
    return {"schema_version": SCHEMA_VERSION, "snapshot_sha256": checksum, "cases": cases,
            "generation": {"policy": "native_window_and_before_availability_control",
                           "seed": seed, "windows_per_patient": windows_per_patient}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--patient-splits", type=Path, required=True)
    parser.add_argument("--windows-per-patient", type=int, default=2)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        splits = json.loads(args.patient_splits.read_text(encoding="utf-8-sig"))
        result = generate_question_protocol(args.snapshot, splits, windows_per_patient=args.windows_per_patient,
                                            seed=args.seed)
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(encode(result) + "\n")
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
