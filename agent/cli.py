"""Command-line ingestion, replay and query entry points."""

import argparse
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
from time import sleep

from .alerts.lifecycle import AlertLifecycle
from .alerts.notifications import AlertNotificationDispatcher
from .alerts.schema import ALERT_PRIORITY_ORDER, TRANSITIONS as ALERT_TRANSITIONS
from .core import TASK_PROFILES
from .core.contracts import PROPOSAL_INTENTS
from .core.proposal_workflow import run_pending_proposals
from .evaluation.specialty import score_pvc, summarize_specialty
from .guidelines.index import EVENT_TERMS, FIELDS, GuidelineIndex
from .processing.observations import RhythmObservation
from .proactive.af_worker import drain_af_work, subscribe_af
from .proactive.event_detector import AFProfile
from .proactive.event_pipeline import replay_af
from .proactive.rule_engine import drain_rules
from .proactive.specialty_monitor import apply_specialty_alerts
from .processing.rr_rhythm import RRProfile
from .streaming.rr_screening import screen_stream
from .proactive.rules.profile import load_rule_set
from .reactive.ask import MODES as ASK_MODES, ModelRouter, ask
from .reactive.pipeline import query_state
from .repositories.af_repository import AFRepository
from .repositories.alert_repository import AlertRepository
from .repositories.af_worker_repository import AFWorkerRepository
from .repositories.conversation_repository import ConversationRepository
from .repositories.event_repository import EventRepository
from .repositories.projection_repository import ProjectionRepository
from .repositories.rhythm_ingress_repository import RhythmIngress
from .repositories.source_asset_repository import SourceAssetRepository
from .repositories.specialty_repository import SpecialtyRepository
from .repositories.sqlite_state_repository import StateStore
from .reviews.feedback import REVIEW_DECISIONS, REVIEW_QUEUE_FILTERS, ReviewFeedback, TaskReviewService
from .reviews.heart_rate_recovery import heart_rate_recovery
from .reviews.judge_endpoint import ChatCompletionClient, JudgeEndpoint
from .reviews.judge_workflow import GATE_MODES, execute_rehab_judge
from .reviews.measurement_revision import MeasurementRevisionService
from .reviews.rehab import REPORT_VERSIONS, compose_rehab_review, read_rehab_context, register_rehab_context
from .reviews.rehab_judge import run_rehab_judge
from .schema import encode, now, timestamp
from .state.patient_projection import patient_summary
from .streaming.replay_engine import ingest
from .streaming.progress import stream_progress
from .streaming.specialty_import import import_specialty
from .streaming.waveform_delivery import WaveformDeliveryMonitor
from .streaming.waveform_ingress import WaveformIngress, waveform_status
from .streaming.waveform_rhythm import WaveformRhythm
from .tools.registry import tool_specifications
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
            command.add_argument("--window-id")
            command.add_argument("--alert-id")
            command.add_argument("--alert-version", type=int)
            command.add_argument("--available-by", type=timestamp, help="wall-clock evidence cutoff for state")
            command.add_argument("--state-mode", choices=["recorded", "reconstructed"], default="reconstructed")
            command.add_argument("--view", choices=("detailed", "physiology"), default="detailed",
                                 help="compact signal, rolling state and alert view for state queries")
    specialty_commands = {
        "specialty-import": "import WFDB or JSONL beat and rhythm evidence",
        "specialty-summary": "summarize specialty evidence in a committed record",
        "specialty-observations": "read a batch of specialty observations",
        "specialty-score": "score PVC against fully annotated reference beats",
        "specialty-alerts": "process pending opt-in specialty alerts",
        "rehab-heart-rate-recovery": "calculate a scoped exercise recovery measurement",
    }
    for name, help_text in specialty_commands.items():
        specialty = commands.add_parser(name, help=help_text)
        specialty.add_argument("--patient", required=True)
        specialty.add_argument("--stream", required=True)
        if name in ("specialty-import", "specialty-summary", "specialty-observations", "specialty-score"):
            specialty.add_argument("--record", required=True)
        if name in ("specialty-import", "specialty-summary", "specialty-observations"):
            specialty.add_argument("--producer", required=name == "specialty-import")
            specialty.add_argument("--source-kind", choices=("detector", "reference"),
                                   default="reference" if name == "specialty-import" else "detector")
        if name in ("specialty-summary", "specialty-observations", "specialty-score", "rehab-heart-rate-recovery"):
            specialty.add_argument("--until", required=True, type=timestamp)
            specialty.add_argument("--available-by", type=timestamp)
        if name in ("specialty-summary", "specialty-observations", "specialty-score"):
            specialty.add_argument("--since", type=timestamp, required=name == "specialty-score")
        if name == "specialty-import":
            specialty.add_argument("path", type=Path)
            specialty.add_argument("--annotation", help="WFDB annotation extension, for example atr")
            specialty.add_argument("--alerts", action="store_true")
        elif name == "specialty-observations":
            specialty.add_argument("--kind", choices=("beat", "rhythm", "coverage", "pause"))
            specialty.add_argument("--limit", type=int, default=100)
        elif name == "specialty-score":
            specialty.add_argument("--detector", required=True)
            specialty.add_argument("--reference", required=True)
            specialty.add_argument("--tolerance-ms", type=float, required=True)
        elif name == "rehab-heart-rate-recovery":
            specialty.add_argument("--session-id", required=True)
            specialty.add_argument("--exercise-end", type=timestamp)
            specialty.add_argument("--recovery-seconds", type=float, default=60)
            specialty.add_argument("--window-seconds", type=float, default=10)
            specialty.add_argument("--minimum-coverage", type=float, default=0.8)
    tools = commands.add_parser("tool-specs", help="list registered Agent tool contracts")
    tools.add_argument("--intent", choices=sorted(set(TASK_PROFILES) | PROPOSAL_INTENTS))
    questions = commands.add_parser("ask", help="route a scoped question to verified ECG tools")
    questions.add_argument("question")
    questions.add_argument("--patient", required=True)
    questions.add_argument("--stream", required=True)
    questions.add_argument("--until", required=True, type=timestamp)
    questions.add_argument("--available-by", required=True, type=timestamp)
    questions.add_argument("--mode", choices=ASK_MODES, default="template")
    questions.add_argument("--thread-id", help="opt in to a conversation bound to this patient and stream")
    questions.add_argument("--follow-up", choices=("same", "latest"), help="revisit the thread's last verified alert")
    questions.add_argument("--endpoint-profile", type=Path, help="explicit endpoint for intent classification")
    questions.add_argument("--window-id")
    questions.add_argument("--alert-id")
    questions.add_argument("--alert-version", type=int)
    questions.add_argument("--since", type=timestamp)
    questions.add_argument("--reference-since", type=timestamp)
    questions.add_argument("--reference-until", type=timestamp)
    questions.add_argument("--reference-available-by", type=timestamp)
    questions.add_argument("--guideline-as-of", type=date.fromisoformat)
    questions.add_argument("--guideline-corpus", type=Path, help="versioned local guideline corpus")
    for field, choices in FIELDS.items():
        questions.add_argument("--" + field.replace("_", "-"), choices=(*choices, "unknown"))
    history = commands.add_parser("ask-history", help="read recent turns in a scoped conversation")
    history.add_argument("--patient", required=True)
    history.add_argument("--stream", required=True)
    history.add_argument("--thread-id", required=True)
    history.add_argument("--limit", type=int, default=20)
    events = commands.add_parser("event-history", help="read committed ECG event versions at two cutoffs")
    events.add_argument("--patient", required=True)
    events.add_argument("--stream", required=True)
    events.add_argument("--event-id", required=True)
    events.add_argument("--until", required=True, type=timestamp)
    events.add_argument("--available-by", required=True, type=timestamp)
    events.add_argument("--limit", type=int, default=20)
    events.add_argument("--before-version", type=int)
    guidelines = commands.add_parser("guideline-lookup", help="look up local heart failure rehabilitation references")
    guidelines.add_argument("--as-of", required=True, type=date.fromisoformat, help="guideline publication cutoff date")
    guidelines.add_argument("--query", default="", help="topic keywords without patient details")
    guidelines.add_argument("--event-type", choices=EVENT_TERMS)
    for field, choices in FIELDS.items():
        guidelines.add_argument("--" + field.replace("_", "-"), choices=(*choices, "unknown"))
    guidelines.add_argument("--corpus", type=Path, help="local guideline corpus JSON")
    guidelines.add_argument("--corpus-version")
    guidelines.add_argument("--limit", type=int, default=5)
    rehab = commands.add_parser("rehab-review", help="compose an offline addendum to a committed AF review task")
    rehab.add_argument("--patient", required=True)
    rehab.add_argument("--stream", required=True)
    rehab.add_argument("--task-id", required=True)
    rehab_source = rehab.add_mutually_exclusive_group(required=True)
    rehab_source.add_argument("--context", type=Path, help="versioned rehabilitation session JSON")
    rehab_source.add_argument("--session-id", help="look up a registered rehabilitation session")
    rehab.add_argument("--guideline-as-of", required=True, type=date.fromisoformat)
    rehab.add_argument("--guideline-corpus", type=Path, help="versioned local guideline corpus")
    rehab.add_argument("--available-by", type=timestamp, help="optional later cutoff for session evidence only")
    rehab.add_argument("--schema-version", choices=REPORT_VERSIONS, default=REPORT_VERSIONS[0])
    rehab.add_argument("--output", type=Path, help="write a new, immutable JSON report file")
    context = commands.add_parser("rehab-context-add", help="register a rehabilitation session version")
    context.add_argument("--patient", required=True)
    context.add_argument("--stream", required=True)
    context.add_argument("--context", required=True, type=Path)
    judge = commands.add_parser("rehab-judge-check", help="validate an offline shadow Judge response")
    judge.add_argument("--report", required=True, type=Path, help="saved rehabilitation review JSON")
    judge.add_argument("--response", required=True, type=Path, help="offline Judge response JSON")
    judge.add_argument("--model-id", required=True)
    judge.add_argument("--model-version", required=True)
    live_judge = commands.add_parser("rehab-judge-run", help="run a shadow Judge against an explicit model endpoint")
    live_judge.add_argument("--report", required=True, type=Path, help="saved rehabilitation review JSON")
    live_judge.add_argument("--endpoint-profile", required=True, type=Path, help="Chat Completions endpoint profile JSON")
    live_judge.add_argument("--gate", choices=GATE_MODES, default="manual", help="explicit or evidence-targeted review")
    live_judge.add_argument("--cache-dir", type=Path, help="optionally reuse successful results from this directory")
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
    chunks.add_argument("--idle-timeout-seconds", type=float, help="watch for silence in acquisition delivery")
    waveform = commands.add_parser("waveform-status", help="inspect released segments, gaps and recent conflicts")
    waveform.add_argument("--patient", required=True)
    waveform.add_argument("--stream", required=True)
    waveform.add_argument("--record", required=True)
    waveform.add_argument("--after-sample", type=int, default=0)
    waveform.add_argument("--limit", type=int, default=100)
    progress = commands.add_parser("stream-progress", help="view committed record and stream processing progress")
    progress.add_argument("--patient", required=True)
    progress.add_argument("--stream", required=True)
    progress.add_argument("--record", required=True)
    watch = commands.add_parser("waveform-watch", help="check a registered acquisition delivery deadline")
    watch.add_argument("--patient", required=True)
    watch.add_argument("--stream", required=True)
    watch.add_argument("--record", required=True)
    watch.add_argument("--follow", action="store_true", help="continue checking independently of the journal reader")
    watch.add_argument("--rule-profile", help="evaluate delivery review rules after each check")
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
    rr = commands.add_parser("rr-screen", help="publish RR rhythm evidence from committed ECG measurements")
    rr.add_argument("--patient", required=True)
    rr.add_argument("--stream", required=True)
    rr.add_argument("--window-id")
    rr.add_argument("--until", type=timestamp)
    rr.add_argument("--rr-profile", type=Path, help="frozen RR screening thresholds; defaults to VitalAgent replication")
    rr.add_argument("--measurement-source", choices=("native", "effective"), default="native")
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
    measurement_history = commands.add_parser("measurement-history", help="read native and revised ECG measurements")
    measurement_history.add_argument("--patient", required=True)
    measurement_history.add_argument("--stream", required=True)
    measurement_history.add_argument("--window-id", required=True)
    measurement_history.add_argument("--available-by", type=timestamp)
    measurement_revision = commands.add_parser("measurement-revise", help="append a reviewed ECG measurement revision")
    measurement_revision.add_argument("--patient", required=True)
    measurement_revision.add_argument("--stream", required=True)
    measurement_revision.add_argument("--window-id", required=True)
    measurement_revision.add_argument("--revision-id", required=True)
    measurement_revision.add_argument("--actor", required=True)
    measurement_revision.add_argument("--reason", required=True)
    expected = measurement_revision.add_mutually_exclusive_group(required=True)
    expected.add_argument("--expected-observation-id")
    expected.add_argument("--expect-no-observation", action="store_true")
    changes = measurement_revision.add_mutually_exclusive_group(required=True)
    changes.add_argument("--r-peak", action="append", type=int, help="reviewed stream sample index; repeat for each R peak")
    changes.add_argument("--withhold", action="store_true", help="mark the measurement unusable")
    measurement_revision.add_argument("--review-task-id")
    measurement_revision.add_argument("--review-revision", type=int)
    review_queue = commands.add_parser("review-tasks", help="list internal review tasks or read one task's evidence")
    review_queue.add_argument("--patient", required=True)
    review_queue.add_argument("--stream", required=True)
    review_queue.add_argument("--task-id")
    review_queue.add_argument("--status", default="pending", choices=REVIEW_QUEUE_FILTERS)
    review_queue.add_argument("--limit", type=int, default=100)
    review = commands.add_parser("review-submit", help="record manually supplied feedback on a task")
    review.add_argument("--patient", required=True)
    review.add_argument("--stream", required=True)
    review.add_argument("--task-id", required=True)
    review.add_argument("--expected-revision", type=int, required=True)
    review.add_argument("--reviewer", required=True)
    review.add_argument("--reviewer-role", required=True)
    review.add_argument("--decision", choices=REVIEW_DECISIONS, required=True)
    review.add_argument("--notes")
    review.add_argument("--action-taken")
    review.add_argument("--follow-up-required", action="store_true")
    alert = commands.add_parser("alert-update", help="update an internal alert's review status")
    alert.add_argument("--patient", required=True)
    alert.add_argument("--stream", required=True)
    alert.add_argument("--alert-id", required=True)
    alert.add_argument("--expected-version", type=int, required=True)
    alert.add_argument("--actor", required=True)
    alert.add_argument("--reason", required=True)
    alert.add_argument("--action-taken", help="describe the manually confirmed action")
    alert.add_argument("--review-task-id", help="optional task containing the recorded human review")
    alert.add_argument("--review-revision", type=int)
    alert.add_argument("status", choices=tuple(status for status in ALERT_TRANSITIONS if status != "open"))
    escalate = commands.add_parser("alert-escalate", help="raise the workflow priority of an active alert")
    escalate.add_argument("--patient", required=True)
    escalate.add_argument("--stream", required=True)
    escalate.add_argument("--alert-id", required=True)
    escalate.add_argument("--expected-version", type=int, required=True)
    escalate.add_argument("--priority", choices=ALERT_PRIORITY_ORDER, required=True)
    escalate.add_argument("--actor", required=True)
    escalate.add_argument("--reason", required=True)
    delivery = commands.add_parser("deliver-alerts", help="send queued alerts to the local simulator")
    delivery.add_argument("--patient", required=True)
    delivery.add_argument("--stream", required=True)
    delivery.add_argument("--limit", type=int, default=100)
    audit = commands.add_parser("alert-deliveries", help="inspect simulated notification receipts and attempts")
    audit.add_argument("--patient", required=True)
    audit.add_argument("--stream", required=True)
    audit.add_argument("--alert-id")
    audit.add_argument("--limit", type=int, default=100)
    alert_history = commands.add_parser("alert-history", help="list versions of one internal alert")
    alert_history.add_argument("--patient", required=True)
    alert_history.add_argument("--stream", required=True)
    alert_history.add_argument("--alert-id", required=True)
    alert_history.add_argument("--available-by", type=timestamp)
    return root


def rhythm_rows(file):
    for line in file:
        if line.strip():
            yield RhythmObservation(**json.loads(line))


def main(argv=None):
    arg_parser = parser()
    args = arg_parser.parse_args(argv)
    try:
        if args.command == "tool-specs":
            print(encode(tool_specifications(args.intent)))
            return 0
        if args.command == "guideline-lookup":
            result = GuidelineIndex.load(args.corpus).lookup(
                as_of=args.as_of, query=args.query, event_type=args.event_type,
                scenario=args.scenario, phase=args.phase, population=args.population, af_status=args.af_status,
                limit=args.limit, corpus_version=args.corpus_version,
            )
            print(encode(result))
            return 0
        if args.command == "rehab-judge-check":
            report = json.loads(args.report.read_text(encoding="utf-8-sig"))
            result = run_rehab_judge(
                report, lambda request: json.loads(args.response.read_text(encoding="utf-8-sig")),
                model_id=args.model_id, model_version=args.model_version,
            )
            print(encode(result))
            return 0
        if args.command == "rehab-judge-run":
            report = json.loads(args.report.read_text(encoding="utf-8-sig"))
            endpoint = JudgeEndpoint.load(args.endpoint_profile)
            result = execute_rehab_judge(report, endpoint, mode=args.gate, cache_dir=args.cache_dir)
            print(encode(result))
            return 0
        with StateStore(args.db, initial_snapshot_evidence="anchors") as store:
            if args.command == "rehab-review":
                document = read_rehab_context(args.context) if args.context is not None else None
                index = GuidelineIndex.load(args.guideline_corpus) if args.guideline_corpus else None
                with store.transaction():
                    result = compose_rehab_review(
                        store, (args.patient, args.stream), args.task_id, document,
                        guideline_as_of=args.guideline_as_of, available_by=args.available_by,
                        schema_version=args.schema_version,
                        index=index, session_id=args.session_id,
                    )
                if args.output is not None:
                    payload = encode(result)
                    with args.output.open("x", encoding="utf-8", newline="\n") as file:
                        file.write(payload + "\n")
            elif args.command == "rehab-context-add":
                result = register_rehab_context(store, (args.patient, args.stream), read_rehab_context(args.context))
            elif args.command == "rehab-heart-rate-recovery":
                result = heart_rate_recovery(
                    store, (args.patient, args.stream), args.session_id, args.until, args.available_by or now(),
                    recovery_seconds=args.recovery_seconds, window_seconds=args.window_seconds,
                    minimum_coverage=args.minimum_coverage, exercise_end=args.exercise_end,
                )
            elif args.command == "specialty-import":
                result = import_specialty(
                    store, (args.patient, args.stream), args.record, args.path, producer=args.producer,
                    source_kind=args.source_kind, annotation=args.annotation, alerts=args.alerts,
                )
            elif args.command in ("specialty-summary", "specialty-observations", "specialty-score"):
                scope, cutoff = (args.patient, args.stream), args.available_by or now()
                if args.since is not None and args.since >= args.until:
                    raise ValueError("specialty since must precede until")
                if args.command == "specialty-score":
                    result = score_pvc(store, scope, args.record, args.detector, args.reference,
                                       args.since, args.until, cutoff, args.tolerance_ms)
                else:
                    repo = SpecialtyRepository(store)
                    producer = args.producer or repo.only_producer(scope, args.record, args.source_kind,
                                                                   args.until, cutoff)
                    if args.command == "specialty-summary":
                        result = summarize_specialty(store, scope, args.record, producer, args.source_kind,
                                                     args.since, args.until, cutoff)
                    else:
                        result = list(repo.observations(scope, args.record, producer, args.source_kind,
                                                       args.until, cutoff, since=args.since, kind=args.kind,
                                                       limit=args.limit))
            elif args.command == "specialty-alerts":
                result = apply_specialty_alerts(store, (args.patient, args.stream))
            elif args.command == "event-history":
                result = EventRepository(store).history(
                    (args.patient, args.stream), args.event_id, args.until, args.available_by,
                    limit=args.limit, before_version=args.before_version,
                )
            elif args.command == "query":
                result = query_state(
                    store, args.patient, args.stream, args.intent, until=args.until,
                    since=args.since, event_id=args.event_id, available_by=args.available_by,
                    state_mode=args.state_mode, window_id=args.window_id,
                    alert_id=args.alert_id, alert_version=args.alert_version,
                    view=args.view,
                )
            elif args.command == "ask":
                router = (ModelRouter(ChatCompletionClient(JudgeEndpoint.load(args.endpoint_profile)))
                          if args.endpoint_profile is not None else None)
                result = ask(
                    store, (args.patient, args.stream), args.question,
                    until=args.until, available_by=args.available_by, mode=args.mode, router=router,
                    window_id=args.window_id, alert_id=args.alert_id, alert_version=args.alert_version,
                    since=args.since, reference_since=args.reference_since, reference_until=args.reference_until,
                    reference_available_by=args.reference_available_by,
                    guideline_as_of=args.guideline_as_of, guideline_context={key: getattr(args, key) for key in FIELDS},
                    guideline_index=GuidelineIndex.load(args.guideline_corpus) if args.guideline_corpus else None,
                    thread_id=args.thread_id, follow_up=args.follow_up,
                )
            elif args.command == "ask-history":
                result = ConversationRepository(store).history(
                    (args.patient, args.stream), args.thread_id, limit=args.limit,
                )
            elif args.command == "monitor-chunks":
                result = WaveformIngress(store, args).ingest_journal(args.follow)
            elif args.command == "waveform-status":
                result = waveform_status(store, (args.patient, args.stream), args.record,
                                         after=args.after_sample, limit=args.limit)
            elif args.command == "stream-progress":
                result = stream_progress(store, (args.patient, args.stream), args.record)
            elif args.command == "waveform-watch":
                scope = args.patient, args.stream
                watch = WaveformDeliveryMonitor(store, scope, args.record)
                if watch.repository.settings() is None:
                    raise ValueError("register an acquisition idle timeout with monitor-chunks first")
                profile = load_rule_set(args.rule_profile) if args.rule_profile else None
                project_pending(store, scope)
                previous = None
                while True:
                    watch.poll()
                    result = watch.repository.view()
                    if profile:
                        result["rules"] = drain_rules(store, scope, profile, delivery_record=args.record)
                    if not args.follow or result["status"] == "monitoring_ended":
                        break
                    state = result["status"], result["interruption_id"]
                    if state != previous or (profile and result["rules"]["inputs_processed"]):
                        print(encode(result), flush=True)
                    previous = state
                    sleep(1)
            elif args.command == "waveform-rhythm":
                rhythm = WaveformRhythm(store, (args.patient, args.stream), args.record,
                                        args.model_manifest, args.device)
                previous = None
                while True:
                    result = rhythm.drain()
                    if not args.follow or result["monitoring_complete"]:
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
                    actor=args.actor, reason=args.reason, action_taken=args.action_taken,
                    review_task_id=args.review_task_id, review_revision=args.review_revision,
                ).to_dict()
                project_pending(store, scope)
            elif args.command == "alert-escalate":
                scope = args.patient, args.stream
                result = AlertLifecycle(store).escalate(
                    scope, args.alert_id, args.expected_version, args.priority, actor=args.actor, reason=args.reason,
                ).to_dict()
                project_pending(store, scope)
            elif args.command == "deliver-alerts":
                result = AlertNotificationDispatcher(store).drain((args.patient, args.stream), limit=args.limit)
            elif args.command == "alert-deliveries":
                result = AlertNotificationDispatcher(store).audit(
                    (args.patient, args.stream), alert_id=args.alert_id, limit=args.limit,
                )
            elif args.command == "alert-history":
                history = AlertRepository(store).history(
                    (args.patient, args.stream), args.alert_id, args.available_by or now(),
                )
                result = [alert.to_dict() for alert in history]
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
            elif args.command == "measurement-history":
                result = MeasurementRevisionService(store).history(
                    (args.patient, args.stream), args.window_id, available_by=args.available_by,
                )
            elif args.command == "measurement-revise":
                result = MeasurementRevisionService(store).submit(
                    (args.patient, args.stream), args.window_id, args.revision_id, args.expected_observation_id,
                    actor=args.actor, reason=args.reason, peaks=args.r_peak,
                    review_task_id=args.review_task_id, review_revision=args.review_revision,
                )
            elif args.command == "review-tasks":
                scope = args.patient, args.stream
                reviews = TaskReviewService(store)
                if args.task_id:
                    result = reviews.detail(scope, args.task_id)
                else:
                    result = reviews.queue(scope, status=args.status, limit=args.limit)
            elif args.command == "review-submit":
                feedback = ReviewFeedback(
                    args.reviewer, args.reviewer_role, args.decision, notes=args.notes,
                    action_taken=args.action_taken, follow_up_required=args.follow_up_required,
                )
                result = TaskReviewService(store).submit(
                    (args.patient, args.stream), args.task_id, args.expected_revision, feedback,
                )
            elif args.command == "rule-replay":
                scope = args.patient, args.stream
                result = drain_rules(store, scope, load_rule_set(args.rule_profile))
                alert_updates = AlertLifecycle(store).apply_pending(scope)
                result.update({key: count for key, count in alert_updates.items() if count})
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
            elif args.command == "rr-screen":
                rr_profile = RRProfile(**json.loads(args.rr_profile.read_text(encoding="utf-8-sig"))) if args.rr_profile else RRProfile()
                result = screen_stream(store, (args.patient, args.stream), rr_profile, source=args.measurement_source,
                                       until=args.until or "~", window_id=args.window_id)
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
                alert_updates = AlertLifecycle(store).apply_pending(scope)
                if any(alert_updates.values()):
                    result["rules"].update({key: count for key, count in alert_updates.items() if count})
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
