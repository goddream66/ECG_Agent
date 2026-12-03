"""Bounded deterministic execution plans."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PlanStep:
    step_id: str
    tool_name: str
    role: str = "primary"
    depends_on: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.step_id or not self.tool_name or self.role not in ("primary", "required", "context_only"):
            raise ValueError("invalid plan step")


@dataclass(frozen=True)
class Plan:
    steps: tuple[PlanStep, ...]
    version: str = "1.0"

    def __post_init__(self):
        if not self.steps or self.steps[0].role != "primary" or len(self.steps) > 8:
            raise ValueError("a plan requires a primary step and permits up to eight steps")
        seen = set()
        for index, step in enumerate(self.steps):
            if step.step_id in seen or not set(step.depends_on) <= seen or (index and step.role == "primary"):
                raise ValueError("plan step IDs and dependencies must define an ordered plan")
            seen.add(step.step_id)
