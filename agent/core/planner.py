"""Build a structured plan from the resolved task profile."""

from .plan_schema import Plan
from .profiles import QUERY_PROFILES, task_profile


TASK_PROFILES = {intent: (profile.primary.tool_name,) for intent, profile in QUERY_PROFILES.items()}


def prepare_task(task):
    definition, steps = task_profile(task.intent).configure(task)
    return Plan(steps), definition


def plan_task(task):
    return prepare_task(task)[0]
