"""Translate committed operational and AF versions without losing their native evidence."""

from .schema import EventEpisode


def operational(scope, row):
    windows = tuple(dict.fromkeys((row["first_window_id"], row["last_window_id"])))
    return EventEpisode(
        event_id=row["event_id"], event_type=row["kind"],
        patient_id=scope[0], monitoring_context_id=scope[1],
        event_time_start=row["start"], event_time_end=row["last_matching_end"],
        availability_time=row["available_at"], time_domain_id=row["time_domain"],
        status=row["status"], event_version=row["event_version"],
        evidence_refs=windows, source_window_refs=windows,
        boundary_semantics="stream_gap" if row["kind"] == "stream_gap" else "matching_window_envelope",
        confidence_assessment=None, detector_id="operational_thresholds", detector_version="1",
        provenance={"source": "operational", "decision_watermark": row["observed_until"]},
        payload=row,
    )


def af(scope, row, time_domain):
    windows = tuple(dict.fromkeys(row.get("member_windows", ()) or (row["anchor_window_id"],)))
    interruption = row.get("interruption") or {}
    evidence = tuple(dict.fromkeys((
        *row.get("candidate_ids", ()), *row.get("assessment_ids", ()),
        *(cell["revision_id"] for cell in row.get("positive_cells", ())),
        *row.get("bridged_cell_revision_ids", ()),
        *row.get("bridged_indeterminate_cell_revision_ids", ()),
        *row.get("termination_assessment", {}).get("cell_revision_ids", ()),
        *([interruption["assessment_id"]] if interruption.get("assessment_id") else ()),
    )))
    return EventEpisode(
        event_id=row["event_id"], event_type=row["event_type"],
        patient_id=scope[0], monitoring_context_id=scope[1],
        event_time_start=row["start"], event_time_end=row["end"],
        availability_time=row["available_at"], time_domain_id=time_domain,
        status=row["status"], event_version=row["event_version"],
        evidence_refs=evidence, source_window_refs=windows,
        boundary_semantics=row["boundary_semantics"], confidence_assessment=None,
        detector_id=row["profile_id"], detector_version=row["profile_version"],
        provenance={"source": "af", "decision_watermark": row["decision_watermark"]},
        payload=row,
    )
