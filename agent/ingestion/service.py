"""Commit windows, their evidence and source progress in a single transaction."""

from dataclasses import asdict
import hashlib
import json

from agent.processing.pipeline_orchestrator import ANALYZER_VERSION
from agent.events.detection import condition
from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import encode, now, shift


class WindowIngestionService:
    def __init__(self, store, profile):
        self.store = store
        self.profile = profile
        settings = asdict(profile)
        if profile.stride_seconds is None:
            settings.pop("stride_seconds")
        self.profile_json = encode(settings | {"version": 1, "analyzer": ANALYZER_VERSION})

    def ingest(self, window, *, source, cursor, analyzer, commit_events):
        profile = self.profile
        store = self.store
        width, step = profile.grid(window.fs)
        if len(window.samples) != width:
            raise ValueError("window sample count does not match the monitoring profile")
        overlapping = step < width
        if overlapping and (window.sample_start < window.grid_anchor or (window.sample_start - window.grid_anchor) % step):
            raise ValueError("window start is off the configured grid")
        scope = window.patient_id, window.stream_id
        ingested = now()
        window_id = window.window_id
        fingerprint = window.fingerprint
        start, end = window.start, window.end
        with store.transaction(write=True):
            store.bind_stream(scope, self.profile_json, window.time_basis)
            store.bind_record(scope, window.record_id, encode({
                "start": window.record_start, "fs": window.fs, "unit": window.unit,
                "lead": window.lead, "source": source.split("\x1f", 1)[0],
            }))
            prior = store.window(window_id)
            if prior is not None:
                if prior["fingerprint"] != fingerprint:
                    raise ValueError("conflicting samples for an already committed window")
                store.advance(scope, source, cursor)
                return False
            previous = store.latest(scope)
            prior_body = json.loads(previous["body"]) if previous else {}
            same_record = previous is not None and previous["record"] == window.record_id
            segment = (window.identity or {}).get("stream_segment_id")
            boundary = not same_record or segment != prior_body.get("stream_segment_id")
            previous_end = previous["end"] if previous else shift(window.record_start, window.grid_anchor / window.fs)
            gap = start > previous_end
            gap_start = previous_end if gap else None
            gap_end = start if gap else None
            if window.identity is not None:
                gap_start = gap_end = None
                if window.preceding_gap is not None:
                    left, right = window.preceding_gap
                    gap_start = shift(window.record_start, left / window.fs)
                    gap_end = shift(window.record_start, right / window.fs)
            if previous and start < previous_end:
                if boundary or not overlapping or window.sample_start != prior_body["sample_start"] + step:
                    raise ValueError("late or overlapping ECG window is outside the next grid position")
                digest = hashlib.sha256(window.samples[:width - step].tobytes()).hexdigest()
                if digest != prior_body.get("overlap_suffix_sha256"):
                    raise ValueError("conflicting ECG samples in overlapping windows")
            if overlapping and same_record and not boundary and window.sample_start != prior_body["sample_start"] + step:
                boundary = True
            boundary = boundary or gap
            contiguous_start = start if boundary else previous["contiguous_start"]
            measurement = analyzer(window)
            processed = now()
            if "raw_quality_assessment" in measurement:
                measurement = measurement | {
                    "raw_quality_assessment": measurement["raw_quality_assessment"] | {"created_at": processed},
                }
            hr = measurement["heart_rate_bpm"]
            active_kind = condition(profile, hr)
            include_baseline = hr is not None and active_kind is None
            body = {
                "window_id": window_id, "patient_id": window.patient_id, "stream_id": window.stream_id,
                "record_id": window.record_id, "record_start": window.record_start,
                "time_basis": window.time_basis, "sample_start": window.sample_start,
                "sample_end": window.sample_end, "stream_offset_s": window.sample_start / window.fs,
                "sampling_rate_hz": window.fs, "lead": window.lead, "unit": window.unit,
                "source_ref": window.source_ref, "start": start, "end": end,
                "ingested_at": ingested, "processed_at": processed, "available_at": processed,
                "analyzer_version": ANALYZER_VERSION, "measurement": measurement,
                "baseline_eligible": include_baseline,
                "gap_since": gap_start, "gap_end": gap_end, "continuous_since": contiguous_start,
                "gap_basis": (window.preceding_gap_basis or "stream_timestamp") if gap_start is not None else None,
                "stream_segment_id": segment,
                "window_identity": window.identity,
                "source_spans": window.source_spans,
                "stream_sample_start": window.sample_start, "stream_sample_end": window.sample_end,
                "processing_temporal_mode": "bounded_lookahead",
                "required_input_end_sample": window.sample_end,
                "evidence_available_event_time": end,
            }
            if overlapping:
                body["overlap_suffix_sha256"] = hashlib.sha256(window.samples[step:].tobytes()).hexdigest()
            store.insert_window(scope, body, fingerprint, previous)
            commit_events(scope, body, active_kind, boundary)
            ProjectionRepository(store).append_window(body)
            store.advance(scope, source, cursor)
            if window.identity is not None:
                store.advance(scope, source + "\x1fwatermark", window.sample_end)
            return True
