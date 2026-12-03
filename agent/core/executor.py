"""Execute registered tools against a scoped, time-bounded evidence view."""

from dataclasses import replace
import sqlite3
from time import monotonic, sleep

from agent.repositories.tool_access import ToolDeadlineExceeded, tool_read_access
from agent.schema import now
from agent.tools.registry import TOOLS
from .profiles import TASK_TIMEOUT_S, task_profile
from .verifier import verify


RETRY_DELAY_S = 0.05
_TEMPORARY_LOCKS = frozenset({getattr(sqlite3, "SQLITE_BUSY", 5), getattr(sqlite3, "SQLITE_LOCKED", 6)})
_AUTH_ERROR = getattr(sqlite3, "SQLITE_AUTH", 23)
_UNAVAILABLE_ISSUES = {"no_matching_data", "no_usable_measurements_in_range"}


def _sqlite_code(error):
    return (getattr(error, "sqlite_errorcode", 0) or 0) & 0xff


def _temporary_lock(error):
    return isinstance(error, sqlite3.OperationalError) and (
        _sqlite_code(error) in _TEMPORARY_LOCKS
        or str(error) in ("database is locked", "database table is locked", "database schema is locked")
    )


class Executor:
    def __init__(self, store, task, definition=None):
        self.store = store
        self.definition = definition if definition is not None else task_profile(task.intent).configure(task)[0]
        self.task = replace(task, available_by=task.available_by or now())
        self.attempts = []
        self.completed = set()
        self.executed_steps = ()
        self.deadline = monotonic() + min(TASK_TIMEOUT_S, self.definition.timeout_s)

    def has_time_remaining(self):
        return monotonic() < self.deadline

    def execute(self, plan):
        finished = len(self.executed_steps)
        if len(plan.steps) > self.definition.max_steps:
            raise ValueError("plan exceeds maximum steps for this task profile")
        if plan.steps[:finished] != self.executed_steps:
            raise ValueError("a revised plan must preserve executed steps")
        for step in plan.steps[finished:]:
            self.attempts.append(self._call(step))
        self.executed_steps = plan.steps
        return self.attempts

    def _call(self, step):
        tool = TOOLS.get(step.tool_name)
        entry = {"step_id": step.step_id, "tool": step.tool_name, "version": tool.version if tool else None,
                 "issues": [], "data": None, "evidence": [], "calls": []}
        if step.role != "primary":
            entry["role"] = step.role
        if not set(step.depends_on) <= self.completed:
            return entry | {"status": "skipped", "issues": ["dependency_unsatisfied"]}
        if (tool is None or step.tool_name not in self.definition.allowed_tools
                or not tool.enabled or tool.side_effect != "read_only" or tool.requires_approval):
            return entry | {"status": "invalid_input", "issues": ["tool_not_permitted"]}
        try:
            tool.validate_input(self.task)
        except (ValueError, TypeError) as exc:
            return entry | {"status": "invalid_input", "issues": ["invalid_tool_input"], "error": str(exc)}

        started = monotonic()
        if started >= self.deadline:
            return entry | {"status": "timeout", "issues": ["task_timeout"]}
        deadline = min(self.deadline, started + tool.timeout_s)
        for attempt in range(1 + (tool.max_retries if tool.idempotent else 0)):
            call_started = monotonic()
            try:
                with tool_read_access(self.store.db, lambda: monotonic() >= deadline):
                    result = tool.call(self.store, self.task)
                    issues, evidence = verify(self.store, self.task, step.tool_name, result)
            except ToolDeadlineExceeded as exc:
                entry["calls"].append({"status": "timeout", "elapsed_seconds": round(monotonic() - call_started, 6)})
                issue = "task_timeout" if deadline == self.deadline else "tool_timeout"
                entry.update(status="timeout", issues=[issue], error=str(exc))
                break
            except (sqlite3.DatabaseError, ValueError, TypeError, KeyError, RuntimeError) as exc:
                retryable = _temporary_lock(exc)
                entry["calls"].append({"status": "failed", "elapsed_seconds": round(monotonic() - call_started, 6),
                                       "retryable": retryable, "error": str(exc)})
                if retryable and tool.idempotent and attempt < tool.max_retries and monotonic() + RETRY_DELAY_S < deadline:
                    sleep(RETRY_DELAY_S)
                    continue
                denied = isinstance(exc, sqlite3.DatabaseError) and (
                    _sqlite_code(exc) == _AUTH_ERROR or str(exc) == "not authorized"
                )
                issue = "tool_permission_denied" if denied else "tool_failed"
                entry.update(status="failed", issues=[issue], error=str(exc))
                break
            else:
                status = "unavailable" if _UNAVAILABLE_ISSUES.intersection(issues) else "partial" if issues else "success"
                entry["calls"].append({"status": status, "elapsed_seconds": round(monotonic() - call_started, 6)})
                entry.update(status=status, issues=issues, evidence=evidence)
                if not issues:
                    self.completed.add(step.step_id)
                    if step.role != "context_only":
                        entry["data"] = result.data
                break
        entry["elapsed_seconds"] = round(monotonic() - started, 6)
        return entry
