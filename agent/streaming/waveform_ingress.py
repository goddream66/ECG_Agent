"""Release complete fixed-grid windows from an append-only waveform journal."""

from collections import Counter
import json
from math import isfinite
from pathlib import Path

from agent.data.adapters.journal import journal_entries
from agent.data.signal_chunk import ADAPTER_VERSION, PAYLOAD_DTYPE, SignalChunk, sample_offset
from agent.proactive import ProactiveEngine, drain_reviews
from agent.repositories.waveform_repository import WaveformRepository
from agent.schema import MonitoringProfile, SignalWindow, encode, now, shift, stable_id
from agent.trackers.health_state_tracker import project_pending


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
        options = json.loads(Path(args.profile).read_text(encoding="utf-8-sig")) if args.profile else {}
        profile = MonitoringProfile(**({"stride_seconds": 5} | options))
        self.engine = ProactiveEngine(store, profile)
        self.width, self.step = profile.grid(self.fs)
        stat = self.path.stat()
        self.file_id = stat.st_dev, stat.st_ino
        self.source = f"{self.path}\x1f" + encode([self.record, ADAPTER_VERSION])
        self.offset_key = self.source + "\x1fjournal-byte"
        self.repository = WaveformRepository(store, self.scope, self.record)
        format_metadata = {"start": self.start, "fs": self.fs, "unit": self.unit,
                           "lead": self.lead, "source": str(self.path)}
        with store.transaction(write=True):
            store.bind_stream(self.scope, self.engine.profile_json, self.time_basis)
            store.bind_record(self.scope, self.record, encode(format_metadata))
            self.repository.bind(format_metadata | {
                "time_basis": self.time_basis, "lead_names": leads, "file_id": self.file_id,
                "width_samples": self.width, "step_samples": self.step, "grid_anchor": 0,
                "adapter_version": ADAPTER_VERSION, "payload_dtype": PAYLOAD_DTYPE.str,
            })

    def ingest_journal(self, follow):
        results = Counter(committed_windows=self._drain(follow), staged=0, duplicate=0, conflicts=0)
        for payload, start, end in journal_entries(
            self.path, follow=follow, offset=self.store.checkpoint(self.scope, self.offset_key),
            file_id=self.file_id,
        ):
            try:
                outcome = self._accept(payload, start, end)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError(f"invalid waveform entry at byte {start}: {exc}") from exc
            if outcome == "release":
                results["committed_windows"] += self._drain(follow)
            elif outcome in ("staged", "duplicate"):
                results[outcome] += 1
            elif outcome is not None:
                results["conflicts"] += 1
                if follow:
                    print(encode({"byte_offset": start, "conflict": outcome}), flush=True)
        return dict(results) | {"released_until_sample": self.repository.settings()["released_until"]}

    def _accept(self, payload, start, end):
        kind = payload.get("type")
        with self.store.transaction(write=True):
            current = self.store.checkpoint(self.scope, self.offset_key)
            if current >= end:
                return None
            if current != start:
                raise ValueError("waveform entry does not start at the committed journal offset")
            if kind == "chunk":
                chunk = SignalChunk.parse(
                    payload, context=(*self.scope, self.record), start_time=self.start,
                    fs=self.fs, channels=self.channels,
                )
                outcome = self.repository.stage(chunk, start)
            elif kind == "release":
                offset = sample_offset(payload.get("sample_end"))
                shift(self.start, offset / self.fs)
                self.repository.release(offset)
                outcome = "release"
            else:
                raise ValueError("expected type 'chunk' or 'release'")
            self.store.advance(self.scope, self.offset_key, end)
            return outcome

    def _drain(self, follow):
        repo = self.repository
        cursor = self.store.checkpoint(self.scope, self.source)
        released_until = repo.settings()["released_until"]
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
        if self.store.checkpoint(self.scope, self.source):
            with self.store.transaction(write=True):
                end = repo.observed_end(released_until)
                if end:
                    self.store.record_release(self.scope, self.record, shift(self.start, end / self.fs), now())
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
    segments, next_page = segments[:limit], len(segments) > limit
    gaps = []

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
    if not next_page and previous < released and after < released:
        add_gap(previous, released)
    return {"released_until_sample": released, "segments": segments, "gaps": gaps, "recent_conflicts": conflicts,
            "next_after_sample": previous if next_page else None}
