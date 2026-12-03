"""Command-line ingestion, replay and query entry points."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from time import sleep

from .alerts.lifecycle import AlertLifecycle
from .core import TASK_PROFILES
from .core.proposal_workflow import run_pending_proposals
from .processing.observations import RhythmObservation
from .proactive.af_worker import drain_af_work, subscribe_af
from .proactive.event_detector import AFProfile
from .proactive.event_pipeline import replay_af
from .proactive.rule_engine import drain_rules
from .proactive.rules.profile import load_rule_set
from .reactive.pipeline import query_state
from .repositories.af_repository import AFRepository
from .repositories.af_worker_repository import AFWorkerRepository
from .repositories.projection_repository import ProjectionRepository
from .repositories.rhythm_ingress_repository import RhythmIngress
from .repositories.source_asset_repository import SourceAssetRepository
from .repositories.sqlite_state_repository import StateStore
from .schema import encode, now, timestamp
from .state.patient_projection import patient_summary
from .streaming.replay_engine import ingest
from .streaming.waveform_ingress import WaveformIngress, waveform_status
from .streaming.waveform_rhythm import WaveformRhythm
from .trackers.health_state_tracker import project_pending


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
    chunks = commands.add_parser("monitor-chunks", help="monitor raw ECG chunks and source release records")
    chunks.add_argument("path", help="append-only waveform JSONL")
    chunks.add_argument("--patient", required=True)
    chunks.add_argument("--stream", required=True)
    chunks.add_argument("--record", required=True)
    chunks.add_argument("--start", required=True, type=timestamp)
    chunks.add_argument("--fs", required=True, type=float, help="acquisition sampling rate in Hz")
    chunks.add_argument("--lead-name", required=True, action="append", help="lead in payload order; repeat as needed")
    chunks.add_argument("--lead", required=True, help="selected single lead for ECG processing")
    chunks.add_argument("--unit", required=True, choices=("mV", "uV", "V", "unknown"))
    chunks.add_argument("--time-basis", default="acquisition", choices=("acquisition", "replay", "shifted"))
    chunks.add_argument("--profile", help="monitoring profile JSON file")
    chunks.add_argument("--follow", action="store_true", help="wait for new complete journal lines")
    waveform = commands.add_parser("waveform-status", help="inspect released segments, gaps and recent conflicts")
    waveform.add_argument("--patient", required=True)
    waveform.add_argument("--stream", required=True)
    waveform.add_argument("--record", required=True)
    waveform.add_argument("--after-sample", type=int, default=0)
    waveform.add_argument("--limit", type=int, default=100)
    waveform_model = commands.add_parser("waveform-rhythm", help="score released raw ECG with bounded lookahead")
    waveform_model.add_argument("--patient", required=True)
    waveform_model.add_argument("--stream", required=True)
    waveform_model.add_argument("--record", required=True)
    waveform_model.add_argument("--model-manifest", required=True, type=Path)
    waveform_model.add_argument("--device", default="cuda", choices=("cpu", "cuda"))
    waveform_model.add_argument("--follow", action="store_true", help="continue draining as waveform samples are released")
    dataset = commands.add_parser("replay-iridia", help="replay one unpacked IRIDIA-AF record")
    dataset.add_argument("path", help="directory containing the record's HDF5 parts")
    dataset.add_argument("--metadata", required=True, help="official metadata CSV")
    dataset.add_argument("--record", required=True)
    dataset.add_argument("--stream", required=True)
    dataset.add_argument("--start", required=True, type=timestamp, help="explicit shifted replay time origin")
    dataset.add_argument("--lead", choices=["I", "II"], default="I")
    dataset.add_argument("--unit", choices=["mV", "uV", "V", "unknown"], default="unknown")
    dataset.add_argument("--hdf5-key")
    dataset.add_argument("--continuity-audit", help="checksummed JSON of audited file offsets")
    dataset.add_argument("--visible-until", type=int, help="exclusive replay watermark in stream samples")
    dataset.add_argument("--rhythm-model-manifest", help="frozen, locally supplied ECGFounder AF head manifest")
    dataset.add_argument("--rhythm-preprocessed", help="directory of prepared rhythm model inputs")
    dataset.add_argument("--rhythm-device", default="cpu", choices=("cpu", "cuda"))
    assets = commands.add_parser("source-assets", help="query registered waveform files for one replay record")
    assets.add_argument("--patient", required=True)
    assets.add_argument("--stream", required=True)
    assets.add_argument("--record", required=True)
    patient = commands.add_parser("patient-summary", help="query recorded state for an explicit set of patient contexts")
    patient.add_argument("--patient", required=True)
    patient.add_argument("--context", action="append", required=True, help="monitoring context ID, repeat as needed")
    patient.add_argument("--until", type=timestamp)
    patient.add_argument("--available-by", type=timestamp)
    project = commands.add_parser("project", help="recover a pending local state projection")
    project.add_argument("--patient", required=True)
    project.add_argument("--stream", required=True)
    project.add_argument("--backfill", action="store_true", help="index evidence for databases created before projections")
    backup = commands.add_parser("backup", help="create a checked SQLite backup at a new path")
    backup.add_argument("destination")
    subscribe = commands.add_parser("af-subscribe", help="bind a durable AF and rule profile to a monitoring context")
    subscribe.add_argument("--patient", required=True)
    subscribe.add_argument("--stream", required=True)
    subscribe.add_argument("--profile", required=True, type=Path)
    subscribe.add_argument("--rule-profile")
    worker = commands.add_parser("af-worker", help="process subscribed AF windows and downstream state and rules")
    worker.add_argument("--patient", required=True)
    worker.add_argument("--stream", required=True)
    worker.add_argument("--window-limit", type=int, default=1, help="maximum new windows per aggregation transaction")
    worker.add_argument("--step-limit", type=int, default=200)
    worker.add_argument("--follow", action="store_true")
    jobs = commands.add_parser("af-jobs", help="show AF worker phases and pending input ranges")
    jobs.add_argument("--patient", required=True)
    jobs.add_argument("--stream", required=True)
    submit = commands.add_parser("rhythm-submit", help="buffer scoped rhythm observations from JSONL")
    submit.add_argument("--patient", required=True)
    submit.add_argument("--stream", required=True)
    submit.add_argument("path", type=Path)
    af = commands.add_parser("af-replay", help="assess and aggregate committed rhythm evidence")
    af.add_argument("--patient", required=True)
    af.add_argument("--stream", required=True)
    af.add_argument("--profile", required=True)
    af.add_argument("--observations", help="JSONL of upstream RhythmObservation objects")
    af.add_argument("--until", type=timestamp)
    af.add_argument("--complete", action="store_true", help="explicitly mark the monitoring context complete")
    af.add_argument("--rule-profile", help="optional frozen Rule Set JSON")
    cells = commands.add_parser("af-cells", help="query committed AF temporal cell decisions")
    cells.add_argument("--patient", required=True)
    cells.add_argument("--stream", required=True)
    cells.add_argument("--profile-id", required=True)
    cells.add_argument("--profile-version", required=True)
    cells.add_argument("--since", type=timestamp)
    cells.add_argument("--until", required=True, type=timestamp)
    cells.add_argument("--available-by", type=timestamp)
    cells.add_argument("--limit", type=int, default=100)
    rules = commands.add_parser("rule-replay", help="evaluate committed lifecycle and snapshot outbox entries")
    rules.add_argument("--patient", required=True)
    rules.add_argument("--stream", required=True)
    rules.add_argument("--rule-profile")
    proposals = commands.add_parser("run-proposals", help="run supported internal review proposals")
    proposals.add_argument("--patient", required=True)
    proposals.add_argument("--stream", required=True)
    proposals.add_argument("--limit", type=int, default=100)
    alert = commands.add_parser("alert-update", help="update an internal alert's review status")
    alert.add_argument("--patient", required=True)
    alert.add_argument("--stream", required=True)
    alert.add_argument("--alert-id", required=True)
    alert.add_argument("--expected-version", type=int, required=True)
    alert.add_argument("--actor", required=True)
    alert.add_argument("--reason", required=True)
    alert.add_argument("status", choices=("acknowledged", "resolved", "dismissed", "retracted"))
    return root


def rhythm_rows(file):
    for line in file:
        if line.strip():
            yield RhythmObservation(**json.loads(line))


def main(argv=None):
    arg_parser = parser()
    args = arg_parser.parse_args(argv)
    try:
        with StateStore(args.db) as store:
            if args.command == "query":
                result = query_state(
                    store, args.patient, args.stream, args.intent, until=args.until,
                    since=args.since, event_id=args.event_id, available_by=args.available_by,
                    state_mode=args.state_mode,
                )
            elif args.command == "monitor-chunks":
                result = WaveformIngress(store, args).ingest_journal(args.follow)
            elif args.command == "waveform-status":
                result = waveform_status(store, (args.patient, args.stream), args.record,
                                         after=args.after_sample, limit=args.limit)
            elif args.command == "waveform-rhythm":
                rhythm = WaveformRhythm(store, (args.patient, args.stream), args.record,
                                        args.model_manifest, args.device)
                previous = None
                while True:
                    result = rhythm.drain()
                    if not args.follow:
                        break
                    progress = result["released_until_sample"], result["awaiting_guard"]
                    if result["published"] or progress != previous:
                        print(encode(result), flush=True)
                    previous = progress
                    sleep(1)
            elif args.command == "source-assets":
                result = SourceAssetRepository(store).for_record((args.patient, args.stream), args.record)
            elif args.command == "patient-summary":
                result = patient_summary(store, args.patient, args.context, until=args.until, available_by=args.available_by)
            elif args.command == "alert-update":
                scope = args.patient, args.stream
                result = AlertLifecycle(store).transition(
                    scope, args.alert_id, args.expected_version, args.status,
                    actor=args.actor, reason=args.reason,
                ).to_dict()
                project_pending(store, scope)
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
            elif args.command == "run-proposals":
                result = run_pending_proposals(store, (args.patient, args.stream), limit=args.limit)
            elif args.command == "rule-replay":
                scope = args.patient, args.stream
                result = drain_rules(store, scope, load_rule_set(args.rule_profile))
                created = AlertLifecycle(store).drain_requests(scope)
                if created:
                    result["alerts_created"] = created
                project_pending(store, scope)
            elif args.command == "af-subscribe":
                scope = args.patient, args.stream
                profile = AFProfile(**json.loads(args.profile.read_text(encoding="utf-8-sig")))
                subscribed = subscribe_af(store, scope, profile, load_rule_set(args.rule_profile))
                result = {"subscribed": subscribed, "profile_key": profile.key}
            elif args.command == "af-worker":
                scope = args.patient, args.stream
                while True:
                    result = drain_af_work(store, scope, window_limit=args.window_limit, step_limit=args.step_limit)
                    if not args.follow:
                        break
                    if any(result[key] for key in ("aggregation_steps", "downstream_steps", "rhythm_committed", "rhythm_conflicts")):
                        print(encode(result), flush=True)
                    if not result["work_pending"]:
                        sleep(1)
            elif args.command == "af-jobs":
                scope = args.patient, args.stream
                ingress = RhythmIngress(store)
                result = {"jobs": AFWorkerRepository(store).jobs(scope), "rhythm_ingress": ingress.counts(scope),
                          "recent_rhythm_conflicts": ingress.conflicts(scope)}
            elif args.command == "rhythm-submit":
                scope = args.patient, args.stream
                ingress = RhythmIngress(store)
                with args.path.open(encoding="utf-8-sig") as file, store.transaction(write=True):
                    submitted = sum(ingress.submit(scope, item) for item in rhythm_rows(file))
                    resolved = ingress.drain(scope)
                result = {"submitted": submitted, **resolved, "pending": ingress.counts(scope)["pending"]}
            elif args.command == "af-cells":
                result = AFRepository(store).temporal_cells_as_of(
                    (args.patient, args.stream), args.profile_id, args.profile_version,
                    args.since, args.until, args.available_by or now(), args.limit,
                )
            elif args.command == "af-replay":
                scope = args.patient, args.stream
                rule_set = load_rule_set(args.rule_profile)
                profile = AFProfile(**json.loads(Path(args.profile).read_text(encoding="utf-8-sig")))
                if args.observations:
                    with Path(args.observations).open(encoding="utf-8-sig") as file:
                        result = replay_af(store, scope, profile, until=args.until, complete=args.complete,
                                           observations=rhythm_rows(file))
                else:
                    result = replay_af(store, scope, profile, until=args.until, complete=args.complete)
                project_pending(store, scope)
                result["rules"] = drain_rules(store, scope, rule_set)
                created = AlertLifecycle(store).drain_requests(scope)
                if created:
                    result["rules"]["alerts_created"] = created
                    project_pending(store, scope)
            else:
                result = ingest(store, args)
        print(encode(result))
        return 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, TypeError, OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"ecg-agent: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
