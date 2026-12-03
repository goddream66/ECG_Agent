"""Submit scoped corrections to a window's ECG measurement evidence."""

import json

from agent.processing.measurements import peak_measurements
from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.task_repository import TaskRepository
from agent.schema import now
from agent.trackers.health_state_tracker import project_pending


class MeasurementRevisionService:
    def __init__(self, store):
        self.store = store
        self.repository = ProjectionRepository(store)

    def history(self, scope, window_id, *, available_by=None):
        cutoff = available_by or now()
        with self.store.transaction():
            window = self._window(scope, window_id, cutoff)
            observations = self.repository.observation_history(scope, window_id, cutoff)
            effective = observations[-1]["object_id"] if observations else self._native_id(window)
            return {"window_id": window_id, "available_by": cutoff, "effective_observation_id": effective,
                    "source_measurement": window["measurement"], "observations": observations}

    def submit(self, scope, window_id, revision_id, expected_observation_id, *, actor, reason,
               peaks=None, review_task_id=None, review_revision=None):
        if not all(isinstance(value, str) and value.strip() for value in (revision_id, actor, reason)):
            raise ValueError("measurement revision requires a revision ID, actor and reason")
        if (review_task_id is None) != (review_revision is None) or (
            review_revision is not None and (type(review_revision) is not int or review_revision < 1)
        ):
            raise ValueError("a review reference requires both a task ID and positive review revision")
        with self.store.transaction(write=True):
            cutoff = now()
            window = self._window(scope, window_id, cutoff)
            report = self._submit(scope, window, revision_id, expected_observation_id, cutoff,
                                  actor, reason, peaks, review_task_id, review_revision)
        project_pending(self.store, scope)
        return report

    def _submit(self, scope, window, revision_id, expected, cutoff, actor, reason, peaks, review_task_id, review_revision):
        window_id = window["window_id"]
        measurement = self._measurement(window, peaks)
        provenance = {"actor": actor, "reason": reason, "method": "reviewed_r_peaks" if peaks is not None else "measurement_withheld"}
        if review_task_id is not None:
            review = TaskRepository(self.store).scoped_review(scope, review_task_id, review_revision)
            if review is None or not any(
                item["reference"].get("window_id") == window_id for item in review["reviewed_evidence"]["source_refs"]
            ):
                raise ValueError("the referenced human review does not contain this source window")
            provenance["review"] = {"task_id": review_task_id, "revision": review_revision, "review_id": review["review_id"]}

        object_id = self.repository.evidence_id("ecg_observation", window_id, window["analyzer_version"], revision_id)
        prior = self.repository.observation(scope, object_id, window_id, window["end"], "~")
        if prior:
            payload = dict(measurement, revision_id=revision_id, revision_available_at=prior["availability_time"],
                           supersedes_observation_id=expected, revision_provenance=provenance)
            if prior["payload"] != payload:
                raise ValueError("measurement revision idempotency conflict")
            return {"added": False, "observation": prior}

        current = self.repository.effective_observation(scope, window_id, "~")
        if current and current["availability_time"] > cutoff:
            raise ValueError("the revision clock precedes the current observation availability")
        current_id = current["object_id"] if current else self._native_id(window)
        if expected != current_id:
            raise ValueError("the effective observation changed; refresh measurement history")
        if current is None and current_id is not None:
            # Older databases can have a usable committed native window before
            # its observation has been indexed. Preserve its canonical identity.
            self.repository.append(window, "ecg_observation", window["measurement"])
        added = self.repository.append_observation_revision(
            scope, window_id, measurement, revision_id=revision_id, available_at=cutoff,
            supersedes=expected, provenance=provenance,
        )
        return {"added": added, "observation": self.repository.observation(scope, object_id, window_id, window["end"], cutoff)}

    def _window(self, scope, window_id, cutoff):
        row = self.store.window(window_id)
        if row is None or (row["patient"], row["stream"]) != scope or row["processed"] > cutoff:
            raise ValueError("source window is unavailable in the requested scope and time")
        return json.loads(row["body"])

    def _native_id(self, window):
        if window["measurement"]["quality"] == "usable":
            return self.repository.evidence_id("ecg_observation", window["window_id"], window["analyzer_version"])
        return None

    @staticmethod
    def _measurement(window, peaks):
        source = window["measurement"]
        raw_quality = source.get("raw_quality_status", source["quality"])
        quality = {"raw_quality_status": raw_quality}
        if "raw_quality_assessment" in source:
            quality["raw_quality_assessment"] = source["raw_quality_assessment"]
        if peaks is None:
            return quality | {"quality": "unusable", "reason": "manual_measurement_withheld",
                              "heart_rate_bpm": None, "median_rr_ms": None, "peak_count": None}
        if raw_quality != "usable":
            raise ValueError("reviewed R peaks require a source window with usable waveform quality")
        if (len(peaks) < 3 or any(type(sample) is not int or not window["sample_start"] <= sample < window["sample_end"]
                                 for sample in peaks)
                or any(left >= right for left, right in zip(peaks, peaks[1:]))):
            raise ValueError("provide at least three increasing R-peak indices inside the source window")
        return quality | {"quality": "usable", "reason": None} | peak_measurements(peaks, window["sampling_rate_hz"])
