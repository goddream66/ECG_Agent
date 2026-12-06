"""Replay and live journal orchestration with committed cursors."""

from dataclasses import asdict
from itertools import takewhile
import json
from pathlib import Path

from agent.data import journal_windows, replay_wfdb
from agent.data.adapters import iridia_af as iridia
from agent.data.adapters.wfdb import normalize_record_path, wfdb_manifest, wfdb_source_assets
from agent.proactive import ProactiveEngine, drain_reviews
from agent.repositories.source_asset_repository import SourceAssetRepository
from agent.schema import encode, now, shift
from agent.trackers.health_state_tracker import project_pending
from .rhythm_replay import replay_iridia_rhythm
from .window_processor import iridia_windows


REPLAY_PROJECTION_WINDOWS = 12


def ingest(store, args):
    if args.command == "replay-iridia":
        return ingest_iridia(store, args)
    options = json.loads(Path(args.profile).read_text(encoding="utf-8")) if args.profile else None
    scope = args.patient, args.stream
    profile = store.profile_for_ingest(scope, options)
    engine = ProactiveEngine(store, profile)
    path = Path(args.path).resolve()
    if args.command == "replay":
        path = normalize_record_path(path)
        source = f"{path}.hea\x1f" + encode([args.record, args.start, args.time_basis, args.lead, engine.profile_json])
        options = dict(patient=args.patient, stream=args.stream, record=args.record,
                       start=args.start, time_basis=args.time_basis, lead=args.lead,
                       seconds=profile.window_seconds, stride=profile.stride_seconds)
        checksum, manifest = wfdb_manifest(path)
        assets = wfdb_source_assets(path, manifest, args.record)
        with store.transaction(write=True):
            resume = store.checkpoint(scope, source)
            if resume and store.manifest_checksum(scope, args.record) is None:
                verify_legacy_wfdb(store, takewhile(
                    lambda window: window.sample_start < resume, replay_wfdb(path, **options),
                ), profile, resume)
            store.bind_manifest(scope, args.record, checksum, manifest)
            SourceAssetRepository(store).register(scope, args.record, assets)
        windows = ((window, window.sample_start + profile.grid(window.fs)[1])
                   for window in replay_wfdb(path, **options, resume_sample=resume, assets=assets))
    else:
        stat = path.stat()
        source = f"{path}\x1f" + encode([stat.st_dev, stat.st_ino, engine.profile_json])
        windows = journal_windows(
            path, patient=args.patient, stream=args.stream, follow=args.follow,
            offset=store.checkpoint(scope, source),
        )
    count = 0
    engine.recover_specialty_alerts(scope)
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


def verify_legacy_wfdb(store, windows, profile, resume):
    cursor = 0
    for window in windows:
        prior = store.window(window.window_id)
        if prior is None or prior["fingerprint"] != window.fingerprint:
            raise ValueError("legacy WFDB source disagrees with a committed window")
        cursor = window.sample_start + profile.grid(window.fs)[1]
    if cursor != resume:
        raise ValueError("legacy WFDB checkpoint has no matching committed windows")


def ingest_iridia(store, args):
    if getattr(args, "rhythm_preprocessed", None) and not args.rhythm_model_manifest:
        raise ValueError("preprocessed rhythm replay requires --rhythm-model-manifest")
    record = iridia.manifest(args.path, args.metadata, args.record, hdf5_key=args.hdf5_key,
                             continuity_audit=args.continuity_audit)
    scope = record.patient_id, args.stream
    profile = store.profile_for_ingest(scope, stride_seconds=5)
    if profile.grid(iridia.FS) != (iridia.WINDOW_SAMPLES, iridia.STRIDE_SAMPLES):
        raise ValueError("IRIDIA monitoring requires its existing 10-second window and 5-second stride")
    engine = ProactiveEngine(store, profile)
    source = bind_iridia_source(store, record, scope, args)
    cursor = store.checkpoint(scope, source)
    watermark_source = source + "\x1fwatermark"
    available = record.parts[-1].end
    watermark = min(available, args.visible_until) if args.visible_until is not None else available
    if watermark < store.checkpoint(scope, watermark_source):
        raise ValueError("cannot move a committed replay watermark backwards")
    count = 0
    project_pending(store, scope)
    drain_reviews(store, scope)
    for window, next_start in iridia_windows(
        record, stream=args.stream, start=args.start, lead=args.lead, unit=args.unit,
        cursor=cursor, visible_until=watermark,
    ):
        if engine.ingest(window, source=source, cursor=next_start):
            drain_reviews(store, scope)
            count += 1
            if count % REPLAY_PROJECTION_WINDOWS == 0:
                project_pending(store, scope)
    project_pending(store, scope)
    last_released_sample = max((min(right, watermark) for left, right in record.segments if left < watermark), default=0)
    with store.transaction(write=True):
        store.advance(scope, watermark_source, watermark)
        if last_released_sample:
            store.record_release(scope, record.record_id, shift(args.start, last_released_sample / iridia.FS), now())
    result = {"committed_windows": count, "patient_id": record.patient_id,
              "source_manifest_sha256": record.checksum, "segment_tails": record.tails(),
              "visible_until_stream_sample": watermark}
    if args.rhythm_model_manifest:
        result["rhythm"] = replay_iridia_rhythm(store, record, scope, args, watermark)
    return result


def bind_iridia_source(store, record, scope, args):
    checksum = record.checksum
    source = f"{record.directory}\x1f" + encode([checksum, args.start, args.lead, args.unit])
    with store.transaction(write=True):
        store.bind_manifest(scope, record.record_id, checksum, {
            "source_record_start_time": record.source_record_start_time,
            "time_semantics": "shifted", "parts": [asdict(part) for part in record.parts],
            "lead_order": ["I", "II"], "sampling_rate_hz": iridia.FS,
            "calibration": {"stream_sample_start": 0, "stream_sample_end": iridia.CALIBRATION_SAMPLES},
            "segment_tails": record.tails(), "gaps": record.gaps,
            "continuity_audit_ref": record.continuity_audit_ref,
        })
        SourceAssetRepository(store).register(scope, record.record_id, record.assets())
        store.bind_record(scope, record.record_id, encode({
            "start": args.start, "fs": float(iridia.FS), "unit": args.unit,
            "lead": args.lead, "source": str(record.directory),
        }))
    return source
