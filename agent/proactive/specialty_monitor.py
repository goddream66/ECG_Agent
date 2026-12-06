"""Process specialty evidence in the existing waveform commit transaction."""

from dataclasses import asdict
from importlib.resources import files
from math import ceil

import numpy as np

from agent.alerts.lifecycle import AlertLifecycle
from agent.processing.measurements import r_peaks
from agent.processing.quality import qualify
from agent.processing.specialty_beats import GUARD_SECONDS, check_pause, classify_beat, waveform_shape
from agent.processing.specialty_profile import SpecialtyProfile
from agent.proactive.rule_engine import drain_rules
from agent.proactive.rules.profile import load_rule_set
from agent.repositories.specialty_repository import SpecialtyRepository
from agent.schema import stable_id


def apply_specialty_alerts(store, scope):
    rules = load_rule_set(files("agent.proactive.rules").joinpath("specialty_v1.json"))
    return drain_rules(store, scope, rules) | AlertLifecycle(store).apply_pending(scope)


class SpecialtyMonitor:
    def __init__(self, store, config):
        self.repository = SpecialtyRepository(store)
        self.profile = SpecialtyProfile(**config)
        self.producer = "native-specialty-1:" + stable_id(asdict(self.profile))[:16]

    def process(self, scope, window, source_window, boundary):
        repo, profile = self.repository, self.profile
        previous = repo.checkpoint(scope, source_window.record_id)
        state = dict(previous) if previous and not boundary else {
            "raw": [], "frontier": source_window.sample_start, "last": None, "templates": [], "intervals": [], "run": None,
        }
        fs = source_window.fs
        guard = ceil(GUARD_SECONDS * fs)
        signal, quality_reason = qualify(source_window.samples, source_window.unit)
        left = state["frontier"]
        right = max(left, source_window.sample_end - guard)
        if signal is None:
            if left < right:
                repo.observe(window, self.producer, "detector", "coverage", left, right, {
                    "status": "unassessable", "reason": quality_reason,
                })
            repo.advance(scope, source_window.record_id,
                         dict(raw=[], frontier=right, last=None, templates=[], intervals=[], run=None,
                              raw_end=source_window.sample_end))
            return False
        if state["raw"]:
            raw_start = state["raw_end"] - len(state["raw"])
            signal = np.concatenate((state["raw"], signal[state["raw_end"] - source_window.sample_start:]))
        else:
            raw_start = source_window.sample_start
        first = min(right, max(left, raw_start + guard))
        if left < first:
            repo.observe(window, self.producer, "detector", "coverage", left, first, {
                "status": "unassessable", "reason": "insufficient_left_context",
            })
        if first < right:
            repo.observe(window, self.producer, "detector", "coverage", first, right, {"status": "usable"})
        peaks = r_peaks(signal, fs) + raw_start if first < right else np.empty(0, dtype=int)
        emitted = False
        for sample in peaks[(peaks >= first) & (peaks < right)].tolist():
            last = state["last"]
            interval = (sample - last["start_sample"]) / fs if last is not None else None
            if interval is not None and interval < 0.10:
                continue
            shape = waveform_shape(signal, fs, sample - raw_start) if profile.pvc_screening else None
            if profile.pvc_screening:
                label, details = classify_beat(state, shape, interval)
            else:
                label, details = "unassessable", {"reason": "pvc_screening_disabled"}
            beat, _ = repo.observe(window, self.producer, "detector", "beat", sample, sample + 1, {
                "label": label, "rr_seconds": interval, "features": details,
            })
            if profile.pause_seconds is not None and interval is not None and interval >= profile.pause_seconds:
                emitted |= self._pause(window, signal, fs, raw_start, last, beat, interval)
            if profile.pvc_screening:
                emitted |= self._ventricular(window, fs, state, beat)
            state["last"] = beat
        retention = ceil(profile.interval_history_seconds * fs)
        state.update(raw=signal[-retention:].tolist(), raw_end=source_window.sample_end, frontier=right)
        repo.advance(scope, source_window.record_id, state)
        return emitted

    def _pause(self, window, signal, fs, raw_start, left, right, interval):
        start, end = left["start_sample"], right["start_sample"]
        status, reason = check_pause(signal, fs, raw_start, start, end)
        pause, _ = self.repository.observe(window, self.producer, "detector", "pause", start, end, {
            "status": status, "reason": reason, "rr_seconds": interval, "beat_ids": [left["id"], right["id"]],
            "independent_detector": "wfdb_xqrs",
        })
        return status == "suspected" and self.repository.event(
            window, self.producer, "detector", "long_rr_suspected", start, end,
            [left, right, pause], status="recorded", alerts=self.profile.alerts, details={"rr_seconds": interval},
        )

    def _ventricular(self, window, fs, state, beat):
        profile = self.profile
        run = state["run"]
        sample = beat["start_sample"]
        if beat["label"] != "PVC_suspected":
            state["run"] = None
            if (run and beat["label"] == "non_pvc" and profile.ventricular_run_min_bpm is not None
                    and not run["sustained"] and run["count"] >= profile.ventricular_run_min_beats):
                duration = (run["last"]["start_sample"] - run["first"]["start_sample"]) / fs
                rate = 60 * (run["count"] - 1) / duration
                if duration < profile.sustained_seconds and rate >= profile.ventricular_run_min_bpm:
                    return self._run_event(window, "nsvt_suspected", run, [beat], rate)
            return False
        if run is None:
            state["run"] = {"first": beat, "last": beat, "count": 1, "sustained": False}
            return False
        run["last"] = beat
        run["count"] += 1
        start = run["first"]["start_sample"]
        duration = (sample - start) / fs
        rate = 60 * (run["count"] - 1) / duration
        if run["count"] == 2:
            return self._run_event(window, "ventricular_couplet_suspected", run, [], rate)
        if (profile.ventricular_run_min_bpm is not None and not run["sustained"]
                and run["count"] >= profile.ventricular_run_min_beats
                and duration >= profile.sustained_seconds and rate >= profile.ventricular_run_min_bpm):
            run["sustained"] = True
            return self._run_event(window, "vt_suspected", run, [], rate)
        return False

    def _run_event(self, window, kind, run, extra, rate):
        start, end = run["first"]["start_sample"], run["last"]["end_sample"]
        refs = self.repository.native_beat_refs(window, self.producer, start, end)
        return self.repository.event(
            window, self.producer, "detector", kind, start, end,
            [*refs, *extra], status="recorded", alerts=self.profile.alerts,
            details={"beat_count": run["count"], "rate_bpm": round(rate, 3)},
        )
