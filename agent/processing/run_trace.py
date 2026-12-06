"""Stable processing identities and execution evidence for committed outputs."""

from agent.schema import stable_id


def processing_run(window_id, *, lead, tool_name, tool_version, config_version, started_at, completed_at,
                   status, inputs, quality_assessments=(), output_observations=(), error_code=None):
    if started_at > completed_at or status not in ("success", "partial_success", "rejected", "failed"):
        raise ValueError("invalid processing execution state")
    return {
        "schema_version": "1.0",
        "processing_run_id": stable_id("processing-run", window_id, lead, tool_name, tool_version, config_version),
        "source_window_id": window_id, "selected_lead": lead, "tool_name": tool_name, "tool_version": tool_version,
        "config_version": config_version, "started_at": started_at, "completed_at": completed_at, "status": status,
        "quality_assessment_ids": list(quality_assessments), "output_observation_ids": list(output_observations),
        "error_code": error_code, "provenance": inputs,
    }
