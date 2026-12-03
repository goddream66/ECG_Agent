"""Execute a registered, scoped step and retain its verification trace."""

from time import monotonic

from agent.tools.registry import TOOLS
from .verifier import verify


class Executor:
    def __init__(self, store, task):
        self.store = store
        self.task = task
        self.attempts = []
        self.completed = set()

    def execute(self, plan):
        for step in plan.steps[len(self.attempts):]:
            self.attempts.append(self._call(step))
        return self.attempts

    def _call(self, step):
        tool = TOOLS[step.tool_name]
        entry = {"step_id": step.step_id, "tool": step.tool_name, "version": tool.version,
                 "issues": [], "data": None, "evidence": []}
        if step.role != "primary":
            entry["role"] = step.role
        if not set(step.depends_on) <= self.completed:
            entry["issues"] = ["dependency_unsatisfied"]
            return entry
        started = monotonic()
        try:
            result = tool.call(self.store, self.task)
            issues, evidence = verify(self.store, self.task, step.tool_name, result)
        except (ValueError, TypeError, KeyError) as exc:
            entry.update(issues=["tool_failed"], error=str(exc))
            return entry
        entry["elapsed_seconds"] = round(monotonic() - started, 6)
        entry["evidence"] = evidence
        entry["issues"] = issues
        if not issues:
            self.completed.add(step.step_id)
            if step.role != "context_only":
                entry["data"] = result.data
        return entry
