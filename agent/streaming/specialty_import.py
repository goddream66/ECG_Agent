"""Import scoped beat or rhythm onset evidence from WFDB or portable JSONL."""

import json
import re

import wfdb

from agent.data.adapters.wfdb import normalize_record_path, wfdb_manifest
from agent.proactive.specialty_monitor import apply_specialty_alerts
from agent.repositories.specialty_repository import SpecialtyRepository


BEAT_LABELS = {
    "V": "PVC_suspected", "N": "non_pvc", "S": "non_pvc", "A": "non_pvc", "a": "non_pvc", "J": "non_pvc",
    "L": "non_pvc", "R": "non_pvc", "B": "non_pvc", "e": "non_pvc", "j": "non_pvc", "n": "non_pvc",
    "F": "unassessable", "/": "unassessable", "f": "unassessable", "Q": "unassessable",
    "?": "unassessable", "E": "unassessable", "r": "unassessable",
}
RHYTHM_LABELS = {"(VT": "vt_onset", "(VFL": "vfl_onset", "(VF": "vf_onset"}
LABELS = frozenset(BEAT_LABELS.values()) | frozenset(RHYTHM_LABELS.values())


def _wfdb_items(path, extension):
    annotation = wfdb.rdann(str(path), extension)
    notes = annotation.aux_note or [""] * len(annotation.sample)
    for sample, symbol, note in zip(annotation.sample, annotation.symbol, notes):
        note = (note or "").strip("\x00 ")
        rhythm = RHYTHM_LABELS.get(note.upper())
        if symbol in BEAT_LABELS:
            yield {"sample": int(sample), "label": BEAT_LABELS[symbol], "raw_label": symbol}
        elif rhythm:
            yield {"sample": int(sample), "label": rhythm, "raw_label": note}


def _json_items(path):
    with path.open(encoding="utf-8-sig") as source:
        for line in source:
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict) or set(row) != {"sample", "label"}:
                    raise ValueError("specialty JSONL rows require exactly sample and label")
                yield row


def import_specialty(store, scope, record, path, *, producer, source_kind, annotation=None, alerts=False):
    if not producer.strip() or producer.startswith("native-specialty-"):
        raise ValueError("provide a distinct non-native producer name with its version")
    if source_kind not in ("reference", "detector"):
        raise ValueError("unsupported specialty evidence source")
    if annotation is not None:
        if not re.fullmatch(r"[a-zA-Z0-9]+", annotation):
            raise ValueError("WFDB annotation extension must be alphanumeric")
        path = normalize_record_path(path)
        if wfdb_manifest(path)[0] != store.manifest_checksum(scope, record):
            raise ValueError("WFDB annotation record does not match the committed waveform manifest")
    repo = SpecialtyRepository(store)
    counts = {"observations_written": 0, "events_written": 0, "outside_committed_windows": 0}
    last_sample = -1
    with store.transaction(write=True):
        binding = store.db.execute(
            """SELECT s.time_basis FROM records r JOIN streams s USING(patient,stream)
               WHERE r.patient=? AND r.stream=? AND r.record=?""", (*scope, record),
        ).fetchone()
        if not binding:
            raise ValueError("replay or monitor the source record before importing specialty evidence")
        if alerts and source_kind == "reference" and binding["time_basis"] != "replay":
            raise ValueError("reference alerts are only available for explicit replay")
        windows = iter(store.db.execute(
            "SELECT body FROM windows WHERE patient=? AND stream=? AND record=? ORDER BY end, id", (*scope, record),
        ))
        first = next(windows, None)
        window = json.loads(first["body"]) if first else None
        items = _wfdb_items(path, annotation) if annotation else _json_items(path)
        for item in items:
            sample, label = item["sample"], item["label"]
            if (type(sample) is not int or sample < 0 or sample < last_sample
                    or not isinstance(label, str) or label not in LABELS):
                raise ValueError("specialty observations require ordered samples and supported labels")
            last_sample = sample
            while window is not None and sample >= window["sample_end"]:
                following = next(windows, None)
                window = json.loads(following["body"]) if following else None
            if window is None or sample < window["sample_start"]:
                counts["outside_committed_windows"] += 1
                continue
            rhythm = label in RHYTHM_LABELS.values()
            measurement = window["measurement"]
            usable = measurement.get("raw_quality_status", measurement["quality"]) == "usable"
            effective_label = label if source_kind == "reference" or usable else "unassessable"
            observation, written = repo.observe(
                window, producer, source_kind, "rhythm" if rhythm else "beat", sample, sample + 1,
                {"label": effective_label, "raw_label": item.get("raw_label", label), "quality_usable": usable,
                 "processing_temporal_mode": "offline_import"},
            )
            counts["observations_written"] += written
            if rhythm and effective_label == label and (source_kind == "detector" or alerts):
                counts["events_written"] += repo.event(
                    window, producer, source_kind, label, sample, None, [observation],
                    status="recorded", alerts=alerts,
                )
    if alerts:
        counts.update(apply_specialty_alerts(store, scope))
    return counts
