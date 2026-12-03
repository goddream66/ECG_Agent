"""Select one registered supplemental lookup for insufficient evidence."""

from .plan_schema import Plan, PlanStep


def replan(task, plan, attempts):
    if task.intent == "trend" and attempts[0]["issues"] and len(plan.steps) == 1:
        return Plan((*plan.steps, PlanStep("latest-context", "get_latest_window", "context_only")))
    return plan
