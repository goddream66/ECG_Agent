"""Plan, execute, verify and record scoped Agent runs."""

from dataclasses import asdict
from uuid import uuid4

from agent.schema import now
from .evidence import aggregate_evidence
from .executor import Executor
from .planner import plan_task
from .replanner import replan
from .verifier import verify_completion


def run_task(store, task):
    initial_plan = plan_task(task)
    executor = Executor(store, task)
    attempts = executor.execute(initial_plan)
    final_plan = replan(task, initial_plan, attempts)
    if final_plan != initial_plan:
        attempts = executor.execute(final_plan)
    completion_issues = verify_completion(final_plan, attempts)
    report = {
        "run_id": uuid4().hex, "task": asdict(task), "recorded_at": now(),
        "status": "needs_review" if completion_issues else "evidence_available",
        "result": attempts[0]["data"] if not completion_issues else None,
        "trace": attempts, "plan": asdict(final_plan), "evidence": aggregate_evidence(attempts),
        "completion_issues": completion_issues,
    }
    store.record_run(task.scope, report)
    return report
