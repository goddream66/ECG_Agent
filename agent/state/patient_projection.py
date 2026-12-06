"""Summarize an explicit set of recorded monitoring contexts for one patient."""

from dataclasses import asdict, dataclass

from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import now, stable_id, timestamp


@dataclass(frozen=True)
class PatientContextView:
    monitoring_context_id: str
    snapshot_id: str
    state_version: int
    snapshot_status: str
    time_domain_id: str
    as_of_event_time: str
    as_of_availability_time: str
    data_coverage: dict
    event_summary: dict
    alert_summary: dict
    af_burden_metrics: list[dict]


def patient_summary(store, patient, contexts, *, until=None, available_by=None):
    if not isinstance(patient, str) or not patient.strip():
        raise ValueError("patient summary requires a patient ID")
    if isinstance(contexts, str) or not contexts or not all(isinstance(item, str) and item.strip() for item in contexts):
        raise ValueError("patient summary requires explicit monitoring context IDs")
    requested = sorted(set(contexts))
    generated = now()
    until = timestamp(until) if until is not None else generated
    cutoff = timestamp(available_by) if available_by is not None else generated
    repository = ProjectionRepository(store)
    views, missing = [], []
    with store.transaction():
        for context in requested:
            snapshot = repository.recorded((patient, context), until, cutoff)
            if snapshot is None:
                missing.append(context)
                continue
            views.append(PatientContextView(
                context, snapshot["snapshot_id"], snapshot["state_version"], snapshot["snapshot_status"],
                snapshot["time_domain_id"], snapshot["as_of_event_time"], snapshot["as_of_availability_time"],
                snapshot["data_coverage"], snapshot["event_summary"], snapshot["alert_summary"],
                snapshot["long_term_state"].get("af_burden_metrics", []),
            ))
    references = [{"monitoring_context_id": view.monitoring_context_id, "snapshot_id": view.snapshot_id,
                   "state_version": view.state_version} for view in views]
    identity = stable_id("patient-context-summary-v1", patient, requested, references)
    resolutions = []
    if missing:
        resolutions.append("requested_context_snapshot_unavailable")
    if any(view.snapshot_status != "complete" for view in views):
        resolutions.append("partial_context_state")
    return {
        "schema_version": "1.0", "snapshot_id": identity, "state_version": identity,
        "scope_type": "patient", "patient_id": patient, "monitoring_context_id": None,
        "profile_id": "explicit_recorded_contexts", "profile_version": "1.0",
        "snapshot_status": "partial" if resolutions else "complete", "generated_at": generated,
        "as_of_event_time": None, "as_of_availability_time": cutoff, "event_time_watermark": None,
        "availability_time_watermark": max((item.as_of_availability_time for item in views), default=None),
        "context_event_time_cutoff": until,
        "requested_context_ids": requested, "unavailable_context_ids": missing,
        "contexts": [asdict(view) for view in views], "source_refs": {"recorded_context_snapshots": references},
        "unresolved_items": resolutions,
    }
