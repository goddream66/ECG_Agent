"""Window processing, durable episode lifecycle and event-triggered review."""

from dataclasses import asdict
import hashlib
import json

from .core import Task, run_task
from .encoder import ANALYZER_VERSION, analyze
from .projection_store import ProjectionRepository
from .schema import encode, now, shift, stable_id


class ProactiveEngine:
    def __init__(self, store, profile):
        self.store = store
        self.profile = profile
        settings = asdict(profile)
        if profile.stride_seconds is None:
            settings.pop("stride_seconds")
        self.profile_json = encode(settings | {"version": 1, "analyzer": ANALYZER_VERSION})

    def ingest(self, window, *, source, cursor):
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
            measurement = analyze(window)
            processed = now()
            hr = measurement["heart_rate_bpm"]
            active_kind = self._condition(hr)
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
            store.db.execute("INSERT INTO windows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                window_id, *scope, window.record_id, start, end, processed, fingerprint, contiguous_start,
                (previous["hr_count"] if previous else 0) + (hr is not None),
                (previous["hr_sum"] if previous else 0) + (hr or 0),
                (previous["baseline_count"] if previous else 0) + include_baseline,
                (previous["baseline_sum"] if previous else 0) + (hr if include_baseline else 0),
                encode(body),
            ))
            baseline = store.summary(scope, shift(end, -profile.baseline_seconds), end, baseline=True)
            baseline["ready"] = baseline["window_count"] >= profile.baseline_min_windows
            if not baseline["ready"]:
                baseline["mean_hr_bpm"] = None
            body["snapshot"] = {
                "short": store.summary(scope, max(contiguous_start, shift(end, -profile.short_seconds)), end),
                "medium": store.summary(scope, shift(end, -profile.medium_seconds), end),
                "baseline": baseline,
            }
            store.db.execute("UPDATE windows SET body=? WHERE id=?", (encode(body), window_id))
            self._update_events(scope, body, active_kind, boundary)
            ProjectionRepository(store).append_window(body)
            store.advance(scope, source, cursor)
            if window.identity is not None:
                store.advance(scope, source + "\x1fwatermark", window.sample_end)
            return True

    def _condition(self, hr):
        if hr is None:
            return "signal_unusable"
        if self.profile.experimental_hr_min is not None and hr < self.profile.experimental_hr_min:
            return "experimental_low_hr"
        if self.profile.experimental_hr_max is not None and hr > self.profile.experimental_hr_max:
            return "experimental_high_hr"
        return None

    def _update_events(self, scope, body, active_kind, boundary):
        opened = {event["kind"]: event for event in self.store.open_events(scope)}
        for kind, event in opened.items():
            if boundary:
                self._save(scope, event, body, "interrupted")
            elif kind != active_kind:
                if event["status"] == "candidate":
                    status = "dismissed"
                elif active_kind == "signal_unusable":
                    status = "interrupted"
                else:
                    event["recovery_windows"] += 1
                    status = "resolved" if event["recovery_windows"] >= self.profile.recover_windows else "active"
                self._save(scope, event, body, status)
        if body["gap_since"] is not None:
            event = self._new_event(scope, body, "stream_gap", body["gap_since"])
            event["last_matching_end"] = body["gap_end"]
            self._save(scope, event, body, "recorded", notify=True)
        if active_kind is None:
            return
        event = opened.get(active_kind) if not boundary else None
        if event is None:
            event = self._new_event(scope, body, active_kind, body["start"])
        was_active = event["status"] == "active"
        event["matching_windows"] += 1
        event["recovery_windows"] = 0
        event["last_matching_end"] = body["end"]
        confirmed = event["matching_windows"] >= self.profile.confirm_windows
        self._save(scope, event, body, "active" if confirmed else "candidate", notify=confirmed and not was_active)

    @staticmethod
    def _new_event(scope, body, kind, start):
        return {
            "event_id": stable_id(*scope, kind, body["window_id"]), "kind": kind, "start": start,
            "status": "candidate", "first_window_id": body["window_id"],
            "matching_windows": 0, "recovery_windows": 0,
        }

    def _save(self, scope, event, body, status, *, notify=False):
        event.update(status=status, last_window_id=body["window_id"], observed_until=body["end"])
        self.store.save_event(scope, event)
        if notify:
            alert = {
                "channel": "internal_research_log", "created_at": now(),
                "observed_until": body["end"], "window_id": body["window_id"],
            }
            self.store.db.execute("INSERT INTO alerts VALUES (?, ?)", (event["event_id"], encode(alert)))
            self.store.db.execute(
                "INSERT INTO review_jobs(event_id, patient, stream, anchor) VALUES (?, ?, ?, ?)",
                (event["event_id"], *scope, body["end"]),
            )


def drain_reviews(store, scope):
    """Run pending reviews outside the window commit, atomically saving each result."""
    while True:
        with store.transaction(write=True):
            job = store.db.execute(
                """SELECT * FROM review_jobs WHERE patient=? AND stream=? AND status='pending'
                   ORDER BY anchor, event_id LIMIT 1""", scope,
            ).fetchone()
            if job is None:
                return
            run_id = error = None
            try:
                report = run_task(store, Task(*scope, "event", job["anchor"], event_id=job["event_id"], trigger="monitor"))
                run_id = report["run_id"]
                status = report["status"]
            except (ValueError, TypeError, KeyError, RuntimeError) as exc:
                status, error = "needs_review", str(exc)
            store.db.execute(
                "UPDATE review_jobs SET status=?, run_id=?, error=? WHERE event_id=?",
                (status, run_id, error, job["event_id"]),
            )
