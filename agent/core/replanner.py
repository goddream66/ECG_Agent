"""Select a bounded supplemental lookup that can explain insufficient evidence."""

from .plan_schema import Plan, PlanStep


_INCOMPLETE_EVIDENCE = {"no_matching_data", "no_source_evidence", "no_usable_measurements_in_range"}


def replan(definition, plan, attempts):
    context = definition.supplemental_tool
    if (not context
            or not _INCOMPLETE_EVIDENCE.intersection(attempts[0]["issues"])
            or any(step.tool_name == context for step in plan.steps)):
        return plan
    return Plan((*plan.steps, PlanStep("latest-context", context, "context_only")))
