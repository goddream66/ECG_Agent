"""Plan, execute, verify and record scoped Agent runs."""

from dataclasses import asdict
from uuid import uuid4

from agent.repositories.projection_repository import ProjectionRepository
from agent.schema import now
from .evidence import aggregate_evidence
from .executor import Executor
from .planner import prepare_task
from .replanner import replan
from .verifier import verify_completion


def _stop_reason(issues):
    if not issues:
        return "requirements_verified"
    if "task_timeout" in issues or "tool_timeout" in issues:
        return "execution_budget_exhausted"
    if {"tool_failed", "tool_permission_denied", "tool_not_permitted", "invalid_tool_input"}.intersection(issues):
        return "tool_failed"
    if {"no_matching_data", "no_source_evidence", "no_usable_measurements_in_range",
        "required_evidence_missing"}.intersection(issues):
        return "evidence_incomplete"
    return "verification_failed"


def run_task(store, task, *, planned=None):
    plan, definition = planned if planned is not None else prepare_task(task)
    executor = Executor(store, task, definition)
    attempts = executor.execute(plan)
    replans = 0
    while replans < definition.max_replans and executor.has_time_remaining():
        revised = replan(definition, plan, attempts)
        if revised == plan:
            break
        plan = revised
        attempts = executor.execute(plan)
        replans += 1
    completion_issues, requirements = verify_completion(definition, plan, attempts)
    if not completion_issues and task.intent == "state" and task.state_mode == "reconstructed":
        attempts[0]["data"] = ProjectionRepository(store).save_reconstruction(
            attempts[0]["data"], task.until, executor.task.available_by,
        )
    report = {
        "run_id": uuid4().hex, "task": asdict(task) | {"definition": asdict(definition)}, "recorded_at": now(),
        "knowledge_cutoff": executor.task.available_by,
        "status": "needs_review" if completion_issues else "evidence_available",
        "result": attempts[0]["data"] if not completion_issues else None,
        "trace": attempts, "plan": asdict(plan), "evidence": aggregate_evidence(attempts),
        "completion_issues": completion_issues,
        "completion": {"reason": _stop_reason(completion_issues), "requirements": requirements,
                       "replans": replans, "human_review_required": definition.human_review_required},
    }
    store.record_run(task.scope, report)
    return report
