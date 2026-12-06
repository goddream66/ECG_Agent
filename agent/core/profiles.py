"""Versioned research task profiles and their completion requirements."""

from dataclasses import dataclass

from .contracts import DELIVERY_REVIEW_INTENT
from .plan_schema import PlanStep


TASK_TIMEOUT_S = 15.0
PROFILE_VERSION = "1.0"


@dataclass(frozen=True)
class EvidenceRequirement:
    step_id: str
    tool_name: str
    evidence_type: str


@dataclass(frozen=True)
class TaskDefinition:
    profile_id: str
    profile_version: str
    objective: str
    trigger_types: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    required_evidence: tuple[EvidenceRequirement, ...]
    output_tool: str
    human_review_required: bool
    max_replans: int
    supplemental_tool: str | None = None
    timeout_s: float = TASK_TIMEOUT_S
    max_steps: int = 8


@dataclass(frozen=True)
class TaskProfile:
    objective: str
    primary: PlanStep
    evidence_types: tuple[str, ...] = ("signal_window",)
    triggers: tuple[str, ...] = ("query",)
    context_tool: str | None = None
    supplemental_lookup: bool = False

    def configure(self, task):
        if task.trigger not in self.triggers:
            raise ValueError("task trigger is unavailable for this task profile")

        steps = [self.primary]
        # The pinned event establishes the source before a pinned state can contribute.
        required = [
            EvidenceRequirement(self.primary.step_id, self.primary.tool_name, evidence_type)
            for evidence_type in self.evidence_types
        ]
        if task.snapshot_id is not None:
            step = PlanStep("recorded-state", "get_pinned_state", "required", (self.primary.step_id,))
            steps.append(step)
            required.extend(EvidenceRequirement(step.step_id, step.tool_name, kind)
                            for kind in ("signal_window", "patient_state_snapshot"))
        if self.context_tool and not self.supplemental_lookup:
            steps.append(PlanStep("latest-context", self.context_tool, "context_only"))
        allowed_tools = [step.tool_name for step in steps]
        if self.context_tool and self.context_tool not in allowed_tools:
            allowed_tools.append(self.context_tool)
        definition = TaskDefinition(
            profile_id=task.intent, profile_version=PROFILE_VERSION, objective=self.objective,
            trigger_types=self.triggers, allowed_tools=tuple(allowed_tools), required_evidence=tuple(required),
            output_tool=self.primary.tool_name, human_review_required=task.trigger in ("rule", "monitor"),
            max_replans=int(self.supplemental_lookup),
            supplemental_tool=self.context_tool if self.supplemental_lookup else None,
        )
        return definition, tuple(steps)


QUERY_PROFILES = {
    "latest": TaskProfile("summarize_latest_usable_ecg_window", PlanStep("step-1", "get_latest_window")),
    "trend": TaskProfile(
        "summarize_heart_rate_and_rr_over_requested_interval", PlanStep("step-1", "get_hr_trend"),
        context_tool="get_latest_window", supplemental_lookup=True,
    ),
    "events": TaskProfile("summarize_recent_monitoring_events", PlanStep("step-1", "get_recent_events")),
    "event": TaskProfile(
        "review_one_operational_event_with_source_windows", PlanStep("step-1", "get_event_evidence"),
        triggers=("query", "monitor"),
    ),
    "ecg-window-analysis": TaskProfile(
        "explain_ecg_window_measurement_and_rhythm", PlanStep("step-1", "get_ecg_window_analysis"),
    ),
    "state": TaskProfile("summarize_longitudinal_monitoring_state", PlanStep("step-1", "get_patient_state")),
    "af-events": TaskProfile("summarize_versioned_af_episode_history", PlanStep("step-1", "get_af_events")),
    "episodes": TaskProfile("summarize_committed_ecg_episodes", PlanStep("step-1", "get_event_episodes")),
    "alerts": TaskProfile("summarize_internal_alerts_and_source_evidence", PlanStep("step-1", "get_alert_records")),
    "alert-detail": TaskProfile(
        "explain_a_versioned_internal_alert", PlanStep("step-1", "get_alert_detail"),
        evidence_types=("signal_window", "alert_record_version"),
    ),
}


def _episode_review(objective):
    return TaskProfile(
        objective, PlanStep("pinned-event", "get_pinned_episode"), evidence_types=("signal_window", "event_episode_version"),
        triggers=("rule",), context_tool="get_latest_window",
    )


PROPOSAL_PROFILES = {
    "review_af_episode": _episode_review("review_detected_af_episode_at_trigger"),
    "review_reopened_af_episode": _episode_review("review_reopened_af_episode_at_trigger"),
    "investigate_data_gap": _episode_review("review_monitoring_gap_at_trigger"),
    "reconcile_retracted_af_episode": _episode_review("review_retracted_af_episode_at_trigger"),
    "review_specialty_episode": _episode_review("review_specialty_candidate_at_trigger"),
    DELIVERY_REVIEW_INTENT: TaskProfile(
        "review_waveform_delivery_interruption_at_trigger", PlanStep("delivery", "get_waveform_delivery_evidence"),
        evidence_types=("waveform_delivery_interruption",), triggers=("rule",),
    ),
}


def task_profile(intent):
    profile = QUERY_PROFILES.get(intent) or PROPOSAL_PROFILES.get(intent)
    if profile is None:
        raise ValueError(f"unsupported task intent: {intent}")
    return profile
