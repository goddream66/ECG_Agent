"""Command-line ingestion, replay and query entry points."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
import sys

from .core import TASK_PROFILES, Task, run_task
from .data import journal_windows, replay_wfdb
from . import iridia
from .af_detection import AFProfile, RhythmObservation
from .af_store import replay_af
from .proactive import ProactiveEngine, drain_reviews
from .patient_state import project_pending
from .projection_store import ProjectionRepository
from .schema import MonitoringProfile, encode, now, timestamp
from .state import StateStore

REPLAY_PROJECTION_WINDOWS = 12


def parser():
    root = argparse.ArgumentParser(prog="ecg-agent")
    root.add_argument("--db", default="runtime/state.sqlite3")
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("replay", "monitor", "query"):
        command = commands.add_parser(name)
        command.add_argument("--patient", required=True)
        command.add_argument("--stream", required=True)
        if name != "query":
            command.add_argument("--profile", help="monitoring profile JSON file")
            command.add_argument("path")
        if name == "replay":
            command.add_argument("--record", required=True)
            command.add_argument("--start", required=True, type=timestamp)
            command.add_argument("--time-basis", choices=["replay", "acquisition"], default="replay")
            command.add_argument("--lead")
        if name == "monitor":
            command.add_argument("--follow", action="store_true", help="wait for new complete journal lines")
        if name == "query":
            command.add_argument("intent", choices=TASK_PROFILES)
            command.add_argument("--since", type=timestamp)
            command.add_argument("--until", type=timestamp)
            command.add_argument("--event-id")
            command.add_argument("--available-by", type=timestamp, help="wall-clock evidence cutoff for state")
            command.add_argument("--state-mode", choices=["recorded", "reconstructed"], default="reconstructed")
    dataset = commands.add_parser("replay-iridia", help="replay one unpacked IRIDIA-AF record")
    dataset.add_argument("path", help="directory containing the record's HDF5 parts")
    dataset.add_argument("--metadata", required=True, help="official metadata CSV")
    dataset.add_argument("--record", required=True)
    dataset.add_argument("--stream", required=True)
    dataset.add_argument("--start", required=True, type=timestamp, help="explicit shifted replay time origin")
    dataset.add_argument("--lead", choices=["I", "II"], default="I")
    dataset.add_argument("--unit", choices=["mV", "uV", "V", "unknown"], default="unknown")
    dataset.add_argument("--hdf5-key")
    dataset.add_argument("--visible-until", type=int, help="exclusive replay watermark in stream samples")
    project = commands.add_parser("project", help="recover a pending local state projection")
    project.add_argument("--patient", required=True)
    project.add_argument("--stream", required=True)
    project.add_argument("--backfill", action="store_true", help="index evidence for databases created before projections")
    backup = commands.add_parser("backup", help="create a checked SQLite backup at a new path")
    backup.add_argument("destination")
    af = commands.add_parser("af-replay", help="assess and aggregate committed rhythm evidence")
    af.add_argument("--patient", required=True)
    af.add_argument("--stream", required=True)
    af.add_argument("--profile", required=True)
    af.add_argument("--observations", help="JSONL of upstream RhythmObservation objects")
    af.add_argument("--until", type=timestamp)
    af.add_argument("--complete", action="store_true", help="explicitly mark the monitoring context complete")
    return root


def ingest(store, args):
    if args.command == "replay-iridia":
        return ingest_iridia(store, args)
    options = json.loads(Path(args.profile).read_text(encoding="utf-8")) if args.profile else {}
    profile = MonitoringProfile(**options)
    engine = ProactiveEngine(store, profile)
    scope = args.patient, args.stream
    path = Path(args.path).resolve()
    if args.command == "replay":
        if path.suffix.lower() == ".hea":
            path = path.with_suffix("")
        source = f"{path}.hea\x1f" + encode([args.record, args.start, args.time_basis, args.lead, engine.profile_json])
        resume = store.checkpoint(scope, source)
        windows = (
            (window, window.sample_start + profile.grid(window.fs)[1]) for window in replay_wfdb(
                path, patient=args.patient, stream=args.stream, record=args.record,
                start=args.start, time_basis=args.time_basis, lead=args.lead,
                seconds=profile.window_seconds, stride=profile.stride_seconds, resume_sample=resume,
            )
        )
    else:
        stat = path.stat()
        source = f"{path}\x1f" + encode([stat.st_dev, stat.st_ino, engine.profile_json])
        windows = journal_windows(
            path, patient=args.patient, stream=args.stream, follow=args.follow,
            offset=store.checkpoint(scope, source),
        )
    count = 0
    project_pending(store, scope)
    drain_reviews(store, scope)
    for window, cursor in windows:
        if engine.ingest(window, source=source, cursor=cursor):
            drain_reviews(store, scope)
            count += 1
            if args.command == "monitor" or count % REPLAY_PROJECTION_WINDOWS == 0:
                project_pending(store, scope)
            if args.command == "monitor" and args.follow:
                print(encode({"window_id": window.window_id, "end": window.end}), flush=True)
    project_pending(store, scope)
    return {"committed_windows": count}


def ingest_iridia(store, args):
    record = iridia.manifest(args.path, args.metadata, args.record, hdf5_key=args.hdf5_key)
    scope = record.patient_id, args.stream
    engine = ProactiveEngine(store, MonitoringProfile(stride_seconds=5))
    source = f"{record.directory}\x1f" + encode([record.checksum, args.start, args.lead, args.unit])
    with store.transaction(write=True):
        store.bind_manifest(scope, args.record, record.checksum, {
            "source_record_start_time": record.source_record_start_time,
            "time_semantics": "shifted", "parts": [asdict(part) for part in record.parts],
            "lead_order": ["I", "II"], "sampling_rate_hz": iridia.FS,
            "calibration": {"stream_sample_start": 0, "stream_sample_end": iridia.CALIBRATION_SAMPLES},
            "segment_tails": record.tails(), "gaps": record.gaps,
        })
        store.bind_record(scope, args.record, encode({
            "start": args.start, "fs": float(iridia.FS), "unit": args.unit,
            "lead": args.lead, "source": str(record.directory),
        }))
    cursor = store.checkpoint(scope, source)
    watermark_source = source + "\x1fwatermark"
    available = record.parts[-1].end
    watermark = min(available, args.visible_until) if args.visible_until is not None else available
    if watermark < store.checkpoint(scope, watermark_source):
        raise ValueError("cannot move a committed replay watermark backwards")
    count = 0
    project_pending(store, scope)
    drain_reviews(store, scope)
    for window, next_start in iridia.windows(
        record, stream=args.stream, start=args.start, lead=args.lead, unit=args.unit,
        cursor=cursor, visible_until=watermark,
    ):
        if engine.ingest(window, source=source, cursor=next_start):
            drain_reviews(store, scope)
            count += 1
            if count % REPLAY_PROJECTION_WINDOWS == 0:
                project_pending(store, scope)
    project_pending(store, scope)
    with store.transaction(write=True):
        store.advance(scope, watermark_source, watermark)
    return {"committed_windows": count, "patient_id": record.patient_id,
            "source_manifest_sha256": record.checksum, "segment_tails": record.tails(),
            "visible_until_stream_sample": watermark}


def main(argv=None):
    arg_parser = parser()
    args = arg_parser.parse_args(argv)
    try:
        with StateStore(args.db) as store:
            if args.command == "query":
                task = Task(args.patient, args.stream, args.intent, args.until or now(), args.since,
                            args.event_id, available_by=args.available_by, state_mode=args.state_mode)
                with store.transaction(write=True):
                    result = run_task(store, task)
            elif args.command == "project":
                scope = args.patient, args.stream
                if args.backfill:
                    with store.transaction(write=True):
                        ProjectionRepository(store).backfill(scope)
                snapshot = project_pending(store, scope)
                result = {"snapshot_id": snapshot["snapshot_id"] if snapshot else None}
            elif args.command == "backup":
                store.backup_to(args.destination)
                result = {"backup": str(Path(args.destination).resolve())}
            elif args.command == "af-replay":
                scope = args.patient, args.stream
                profile = AFProfile(**json.loads(Path(args.profile).read_text(encoding="utf-8-sig")))
                if args.observations:
                    with Path(args.observations).open(encoding="utf-8-sig") as file:
                        result = replay_af(store, scope, profile, until=args.until, complete=args.complete,
                                           observations=(RhythmObservation(**json.loads(line))
                                                         for line in file if line.strip()))
                else:
                    result = replay_af(store, scope, profile, until=args.until, complete=args.complete)
                project_pending(store, scope)
            else:
                result = ingest(store, args)
        print(encode(result))
        return 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, TypeError, OSError, sqlite3.Error) as exc:
        print(f"ecg-agent: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
