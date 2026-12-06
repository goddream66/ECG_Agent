"""Drain frozen, bounded-lookahead rhythm work from durable waveform coverage."""

import json

from agent.processing.ecgfounder_model import ECGFounderModelManifest, ECGFounderRunner
from agent.processing.ecgfounder_preprocessing import SOURCE_HZ, WINDOW_SAMPLES
from agent.processing.guarded_rhythm import score_samples, with_run_trace
from agent.processing.observations import RhythmObservation
from agent.repositories.af_repository import import_observation
from agent.repositories.monitoring_end_repository import MonitoringEndRepository, WAVEFORM_PRODUCER_SUFFIX
from agent.repositories.waveform_repository import WaveformRepository
from agent.schema import now, shift, stable_id


class WaveformRhythm:
    def __init__(self, store, scope, record, manifest_path, device):
        self.store = store
        self.scope = scope
        self.record = record
        self.repo = WaveformRepository(store, scope, record)
        self.terminal = MonitoringEndRepository(store, scope)
        configuration = json.loads(self.repo.settings()["settings"])
        self.start = configuration["start"]
        self.unit = configuration["unit"]
        self.channels = len(configuration["lead_names"])
        self.lead = configuration["lead"]
        self.lead_index = configuration["lead_names"].index(self.lead)
        self.step = configuration["step_samples"]
        if (self.lead != "I" or configuration["fs"] != SOURCE_HZ or configuration["width_samples"] != WINDOW_SAMPLES
                or self.step != 5 * SOURCE_HZ):
            raise ValueError("the guarded ECGFounder profile requires Lead I at 200 Hz with 10-second windows and 5-second steps")
        if self.unit not in ("mV", "uV", "V"):
            raise ValueError("ECGFounder requires a known voltage unit")
        manifest = ECGFounderModelManifest.load(manifest_path)
        if manifest.source_waveform_unit is not None and manifest.source_waveform_unit != self.unit:
            raise ValueError("the waveform unit must match the ECGFounder training manifest")
        self.runner = ECGFounderRunner(manifest, device)
        self.producer = self.runner.producer + WAVEFORM_PRODUCER_SUFFIX
        self.version = self.runner.producer_version
        self.model_provenance = self.runner.provenance
        self.binding = stable_id("waveform-journal-source", scope, record, configuration)
        self.checkpoint = stable_id(self.binding, self.producer, self.version)

    def drain(self):
        with self.store.transaction():
            released = self.repo.settings()["released_until"]
            terminal = self.terminal.get()
        cursor = self.store.checkpoint(self.scope, self.checkpoint)
        report = {
            "released_until_sample": released, "producer": self.producer, "producer_version": self.version,
            "score_semantics": self.runner.manifest.score_semantics, "processing_temporal_mode": "bounded_lookahead",
            "published": 0, "scored": 0, "failed": 0, "unavailable": 0, "awaiting_guard": False,
            "monitoring_complete": False,
        }
        last_end = shift(self.start, released / SOURCE_HZ)
        while cursor + WINDOW_SAMPLES <= released:
            rows = self.store.record_windows(
                self.scope, self.record, shift(self.start, (cursor + WINDOW_SAMPLES) / SOURCE_HZ), last_end, limit=128,
            )
            if not rows:
                break
            for row in rows:
                window = json.loads(row["body"])
                started_at = now()
                observation = self._observe(window, released, terminal)
                if observation is None:
                    report["awaiting_guard"] = True
                    return report
                observation = with_run_trace(observation, window, started_at, now())
                cursor = window["sample_start"] + self.step
                with self.store.transaction(write=True):
                    if self.store.checkpoint(self.scope, self.checkpoint) >= cursor:
                        continue
                    if import_observation(self.store, self.scope, observation):
                        report["published"] += 1
                        if observation.score is not None:
                            report["scored"] += 1
                        elif observation.status == "failed":
                            report["failed"] += 1
                        else:
                            report["unavailable"] += 1
                    self.store.advance(self.scope, self.checkpoint, cursor)
        if terminal and terminal["ready_at"] is not None:
            with self.store.transaction(write=True):
                self.terminal.mark_rhythm_ready(terminal, self.record, self.producer, self.version)
            report["monitoring_complete"] = True
        return report

    def _observe(self, window, released, terminal):
        first, end = window["sample_start"], window["sample_end"]
        left, right = self.runner.manifest.preprocessing.input_range(first)
        segment_start, segment_end = self.repo.segment_at(first)
        fields = {
            "observation_id": stable_id("ecgfounder-af-rhythm", window["window_id"], self.producer, self.version),
            "window_id": window["window_id"], "producer": self.producer, "producer_version": self.version,
        }
        provenance = {
            "model": self.model_provenance, "window_sample_interval": [first, end],
            "requested_sample_interval": [left, right], "source_binding_sha256": self.binding,
            "processing_temporal_mode": "bounded_lookahead",
        }
        if left < segment_start:
            return RhythmObservation(
                **fields, quality="unknown", label="analysis_unavailable",
                provenance=provenance | {"reason": "left_guard_crosses_segment"},
            )
        if right > segment_end and segment_end < released:
            # The first missing sample must be sealed before an as-of view can
            # distinguish a permanent guard gap from a tail still arriving.
            missing_end = segment_end + 1
            return RhythmObservation(
                **fields, quality="unknown", label="analysis_unavailable", required_input_end_sample=missing_end,
                provenance=provenance | {"reason": "right_guard_crosses_gap",
                                        "required_input_end_sample": missing_end},
            )
        if right > released:
            if terminal is None:
                return None
            reason = (
                "right_guard_crosses_monitoring_end" if self.record == terminal["record"]
                else "right_guard_crosses_record_end"
            )
            return RhythmObservation(
                **fields, quality="unknown", label="analysis_unavailable", required_input_end_sample=released,
                provenance=provenance | {"reason": reason, "required_input_end_sample": released},
            )
        samples, spans = self.repo.read_window(left, right, self.channels, self.lead_index)
        return score_samples(samples, self.unit, self.runner, fields, provenance | {
            "source_spans": spans, "required_input_end_sample": right,
        }, right)
