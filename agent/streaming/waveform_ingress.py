"""Release complete fixed-grid windows from an append-only waveform journal."""

from collections import Counter
import json
from math import isfinite
from pathlib import Path

from agent.data.adapters.journal import journal_entries
from agent.data.signal_chunk import ADAPTER_VERSION, PAYLOAD_DTYPE, SignalChunk, sample_offset
from agent.proactive import ProactiveEngine, drain_reviews
from agent.repositories.monitoring_end_repository import MonitoringEndRepository
from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.waveform_repository import WaveformRepository
from agent.repositories.waveform_delivery_repository import WaveformDeliveryRepository
from agent.schema import SignalWindow, encode, now, shift, stable_id
from agent.trackers.health_state_tracker import project_pending
from .waveform_delivery import WaveformDeliveryMonitor


def _grid_start(sample, step):
    return ((sample + step - 1) // step) * step


class WaveformIngress:
    def __init__(self, store, args):
        self.store = store
        self.scope = args.patient, args.stream
        self.record = args.record
        self.path = Path(args.path).resolve()
        leads = args.lead_name
        if not all(value.strip() for value in (*self.scope, self.record, args.lead, *leads)):
            raise ValueError("record, scope and lead names must be nonempty")
        if len(set(leads)) != len(leads) or args.lead not in leads:
            raise ValueError("register each lead once and select a registered lead")
        if not isfinite(args.fs) or not 80 <= args.fs <= 4000:
            raise ValueError("sampling rate must be between 80 and 4000 Hz")
        self.lead_index = leads.index(args.lead)
        self.start, self.fs = args.start, args.fs
        self.lead, self.unit, self.time_basis = args.lead, args.unit, args.time_basis
        self.channels = len(leads)
        options = json.loads(Path(args.profile).read_text(encoding="utf-8-sig")) if args.profile else None
        profile = store.profile_for_ingest(self.scope, options, stride_seconds=5)
        self.engine = ProactiveEngine(store, profile)
        self.width, self.step = profile.grid(self.fs)
        stat = self.path.stat()
        self.file_id = stat.st_dev, stat.st_ino
        self.source = f"{self.path}\x1f" + encode([self.record, ADAPTER_VERSION])
        self.offset_key = self.source + "\x1fjournal-byte"
        self.repository = WaveformRepository(store, self.scope, self.record)
        self.terminal = MonitoringEndRepository(store, self.scope)
        self.delivery = WaveformDeliveryMonitor(store, self.scope, self.record)
        format_metadata = {"start": self.start, "fs": self.fs, "unit": self.unit,
                           "lead": self.lead, "source": str(self.path)}
        with store.transaction(write=True):
            terminal = self.terminal.get()
            if terminal and terminal["record"] != self.record:
                raise ValueError("monitoring context has ended; start a new stream")
            store.bind_stream(self.scope, self.engine.profile_json, self.time_basis)
            store.bind_record(self.scope, self.record, encode(format_metadata))
            self.repository.bind(format_metadata | {
                "time_basis": self.time_basis, "lead_names": leads, "file_id": self.file_id,
                "width_samples": self.width, "step_samples": self.step, "grid_anchor": 0,
                "adapter_version": ADAPTER_VERSION, "payload_dtype": PAYLOAD_DTYPE.str,
            })
            timeout_seconds = getattr(args, "idle_timeout_seconds", None)
            if timeout_seconds is not None:
                self.delivery.bind(timeout_seconds, self.time_basis)

    def _on_idle(self):
        if self.terminal.get():
            return True
        interruption = self.delivery.poll()
        if interruption:
            print(encode({"delivery_status": "interrupted", **interruption}), flush=True)
        return False

    def ingest_journal(self, follow):
        self.engine.recover_specialty_alerts(self.scope)
        results = Counter(committed_windows=self._drain(follow), staged=0, duplicate=0, conflicts=0)
        for payload, start, end in journal_entries(
            self.path, follow=follow and self.terminal.get() is None,
            offset=self.store.checkpoint(self.scope, self.offset_key),
            file_id=self.file_id, on_idle=self._on_idle,
        ):
            try:
                outcome = self._accept(payload, start, end)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError(f"invalid waveform entry at byte {start}: {exc}") from exc
            if outcome in ("release", "end"):
                results["committed_windows"] += self._drain(follow)
                if outcome == "end" and follow:
                    break
            elif outcome in ("staged", "duplicate", "staged_recovery"):
                results["duplicate" if outcome == "duplicate" else "staged"] += 1
                if outcome == "staged_recovery":
                    project_pending(self.store, self.scope)
                    if follow:
                        print(encode({"delivery_status": "receiving", "byte_offset": start}), flush=True)
            elif outcome is not None:
                results["conflicts"] += 1
                if follow:
                    print(encode({"byte_offset": start, "conflict": outcome}), flush=True)
        report = dict(results) | {"released_until_sample": self.repository.settings()["released_until"]}
        terminal = self.terminal.get()
        if terminal:
            report["monitoring_end"] = terminal["event_time"]
        return report

    def _accept(self, payload, start, end):
        kind = payload.get("type")
        with self.store.transaction(write=True):
            current = self.store.checkpoint(self.scope, self.offset_key)
            if current >= end:
                return None
            if current != start:
                raise ValueError("waveform entry does not start at the committed journal offset")
            terminal = self.terminal.get()
            if terminal:
                if (kind != "end" or terminal["record"] != self.record
                        or sample_offset(payload.get("sample_end")) != terminal["sample_end"]):
                    raise ValueError("monitoring context has ended; start a new stream")
                outcome = "end"
            elif kind == "chunk":
                chunk = SignalChunk.parse(
                    payload, context=(*self.scope, self.record), start_time=self.start,
                    fs=self.fs, channels=self.channels,
                )
                received_at = now()
                outcome = self.repository.stage(chunk, start, received_at=received_at)
                if outcome == "staged" and self.delivery.accept_receipt(received_at, chunk.chunk_id):
                    outcome = "staged_recovery"
            elif kind in ("release", "end"):
                offset = sample_offset(payload.get("sample_end"))
                event_time = shift(self.start, offset / self.fs)
                if kind == "end":
                    self._declare_end(offset, event_time)
                self.repository.release(offset)
                outcome = kind
            else:
                raise ValueError("expected type 'chunk', 'release' or 'end'")
            self.store.advance(self.scope, self.offset_key, end)
            return outcome

    def _declare_end(self, offset, event_time):
        latest = self.store.latest(self.scope)
        if latest and (latest["end"] > event_time or (latest["record"] != self.record and latest["end"] > self.start)):
            raise ValueError("monitoring end precedes committed waveform windows")
        if self.repository.has_samples_after(offset):
            raise ValueError("monitoring end precedes staged waveform samples")
        if self.repository.other_records_have_unreleased_samples() or self.repository.other_records_have_pending_windows():
            raise ValueError("finish releasing and processing earlier records before ending monitoring")
        self.terminal.declare(self.record, offset, event_time)
        self.delivery.repository.end_monitoring(self.terminal.get()["declared_at"])

    def _drain(self, follow):
        repo = self.repository
        cursor = self.store.checkpoint(self.scope, self.source)
        with self.store.transaction():
            released_until = repo.settings()["released_until"]
            terminal = self.terminal.get()
        if terminal and terminal["record"] != self.record:
            terminal = None
        project_pending(self.store, self.scope)
        drain_reviews(self.store, self.scope)
        count = 0
        while cursor + self.width <= released_until:
            row = repo.next_segment(cursor + self.width)
            if row is None:
                break
            segment_start, segment_end = row
            first = _grid_start(segment_start, self.step)
            left = max(cursor, first)
            right = left + self.width
            if right > min(segment_end, released_until):
                cursor = _grid_start(segment_end, self.step)
                continue
            samples, spans = repo.read_window(left, right, self.channels, self.lead_index)
            gap = None
            if left == first and segment_start > 0:
                gap = repo.previous_segment_end(segment_start), segment_start
            window = SignalWindow(
                *self.scope, self.record, self.start, self.time_basis, left, self.fs, self.lead,
                self.unit, f"{self.path}#samples={left}:{right}", samples,
                identity={
                    "source_kind": "waveform_journal", "patient_id": self.scope[0],
                    "stream_id": self.scope[1], "record_id": self.record, "lead": self.lead,
                    "stream_segment_id": stable_id(self.scope, self.record, segment_start),
                    "sample_interval": [left, right], "step_samples": self.step,
                },
                source_spans=spans, preceding_gap=gap, preceding_gap_basis="source_watermark",
            )
            cursor = left + self.step
            if self.engine.ingest(window, source=self.source, cursor=cursor):
                count += 1
                project_pending(self.store, self.scope)
                drain_reviews(self.store, self.scope)
                if follow:
                    print(encode({"window_id": window.window_id, "end": window.end}), flush=True)
        # Publish the raw-sample watermark after draining complete windows. The
        # AF consumer can then also reconsider shorter right-guard tails.
        with self.store.transaction(write=True):
            end = repo.observed_end(released_until)
            if end and self.store.checkpoint(self.scope, self.source):
                self.store.record_release(self.scope, self.record, shift(self.start, end / self.fs), now())
            if terminal:
                ready_at = self.terminal.mark_waveform_ready(terminal)
                latest = self.store.latest(self.scope) if ready_at else None
                if latest:
                    window = json.loads(latest["body"])
                    projection = ProjectionRepository(self.store)
                    seq, _ = projection.append(
                        dict(window, end=terminal["event_time"], processed_at=ready_at), "monitoring_end",
                        {"record_id": self.record, "sample_end": terminal["sample_end"],
                         "monitoring_end": terminal["event_time"], "declared_at": terminal["declared_at"]},
                        identity=[self.record, terminal["sample_end"]],
                    )
                    projection.enqueue(self.scope, seq)
        if terminal:
            project_pending(self.store, self.scope)
        return count


def waveform_status(store, scope, record, *, after, limit):
    after = sample_offset(after)
    if not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    repo = WaveformRepository(store, scope, record)
    with store.transaction():
        state = json.loads(repo.settings()["settings"])
        released, segments, conflicts = repo.status(after, limit)
        previous = repo.previous_segment_end(after)
        terminal = MonitoringEndRepository(store, scope).get()
        delivery = WaveformDeliveryRepository(store, scope, record)
        delivery_state, interruptions = delivery.view(), delivery.history(limit)
    segments, next_page = segments[:limit], len(segments) > limit
    gaps = []
    tails = []

    def add_gap(left, right):
        first = _grid_start(max(0, left - state["width_samples"] + 1), state["step_samples"])
        stop = _grid_start(right, state["step_samples"])
        gaps.append({
            "sample_start": left, "sample_end": right,
            "start": shift(state["start"], left / state["fs"]), "end": shift(state["start"], right / state["fs"]),
            "detection_reason": "missing_at_source_release",
            "incomplete_grid": {"first_start": first, "stop_start": stop, "step": state["step_samples"],
                                "width": state["width_samples"], "completeness_status": "incomplete"},
        })

    for segment in segments:
        if segment["sample_start"] > max(previous, after):
            add_gap(previous, segment["sample_start"])
        previous = segment["sample_end"]
        if previous < released or terminal:
            first_end = _grid_start(segment["sample_start"], state["step_samples"]) + state["width_samples"]
            tail_start = (
                previous - (previous - first_end) % state["step_samples"]
                if first_end <= previous else segment["sample_start"]
            )
            if tail_start < previous:
                tails.append({"sample_start": tail_start, "sample_end": previous,
                              "tail_remainder_samples": previous - tail_start, "tail_disposition": "recorded_not_analyzed"})
    if not next_page and previous < released and after < released:
        add_gap(previous, released)
    return {"released_until_sample": released, "segments": segments, "gaps": gaps, "tails": tails,
            "recent_conflicts": conflicts, "next_after_sample": previous if next_page else None,
            "monitoring_end": dict(terminal) if terminal else None, "waveform_delivery": delivery_state,
            "recent_delivery_interruptions": interruptions}
