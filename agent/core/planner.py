"""Deterministic task-to-tool plans for the V1 research runtime."""

from .contracts import PROPOSAL_INTENTS
from .plan_schema import Plan, PlanStep

TASK_PROFILES = {
    "latest": ("get_latest_window",),
    "trend": ("get_hr_trend",),
    "events": ("get_recent_events",),
    "event": ("get_event_evidence",),
    "state": ("get_patient_state",),
    "af-events": ("get_af_events",),
    "episodes": ("get_event_episodes",),
    "alerts": ("get_alert_records",),
}


def plan_task(task):
    if task.intent in PROPOSAL_INTENTS:
        steps = [PlanStep("pinned-event", "get_pinned_episode")]
        if task.snapshot_id is not None:
            steps.append(PlanStep("recorded-state", "get_pinned_state", "required", ("pinned-event",)))
        steps.append(PlanStep("latest-context", "get_latest_window", "context_only"))
        return Plan(tuple(steps))
    tools = TASK_PROFILES.get(task.intent)
    if tools is None:
        raise ValueError(f"unsupported query intent: {task.intent}")
    return Plan(tuple(
        PlanStep(f"step-{index}", tool_name, "primary" if index == 1 else "required")
        for index, tool_name in enumerate(tools, 1)
    ))
