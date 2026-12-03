"""Declarative registry for auditable, typed query tools."""

from dataclasses import asdict, dataclass
from typing import Callable

from agent.core.contracts import PROPOSAL_INTENTS, Task, ToolResult
from agent.repositories.sqlite_state_repository import StateStore
from agent.schema import encode
from .state_tools import (
    af_events, alert_records, event_detail, event_episodes, latest_window, patient_state,
    pinned_episode, pinned_state, recent_events, trend,
)


@dataclass(frozen=True)
class Tool:
    version: str
    execute: Callable[[StateStore, Task], ToolResult]
    output_type: type
    allowed_intents: frozenset[str]

    def call(self, store, task):
        if not isinstance(task, Task):
            raise TypeError("expected a validated Task")
        if task.intent not in self.allowed_intents:
            raise ValueError("tool is unavailable for this task intent")
        result = self.execute(store, task)
        if (
            not isinstance(result, ToolResult)
            or (result.data is not None and not isinstance(result.data, self.output_type))
            or not isinstance(result.window_ids, tuple)
            or not all(isinstance(value, str) for value in result.window_ids)
        ):
            raise TypeError("invalid tool output")
        encode(asdict(result))
        return result


TOOLS = {
    "get_latest_window": Tool("1", latest_window, dict, PROPOSAL_INTENTS | {"latest", "trend"}),
    "get_hr_trend": Tool("1", trend, dict, frozenset({"trend"})),
    "get_recent_events": Tool("1", recent_events, list, frozenset({"events"})),
    "get_event_evidence": Tool("1", event_detail, dict, frozenset({"event"})),
    "get_patient_state": Tool("1", patient_state, dict, frozenset({"state"})),
    "get_af_events": Tool("1", af_events, list, frozenset({"af-events"})),
    "get_event_episodes": Tool("1", event_episodes, list, frozenset({"episodes"})),
    "get_alert_records": Tool("1", alert_records, list, frozenset({"alerts"})),
    "get_pinned_episode": Tool("1", pinned_episode, dict, PROPOSAL_INTENTS),
    "get_pinned_state": Tool("1", pinned_state, dict, PROPOSAL_INTENTS),
}
