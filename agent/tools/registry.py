"""Declarative input, output and permission contracts for the Agent tools."""

from dataclasses import asdict, dataclass
from math import isfinite
from typing import Callable

from agent.core.contracts import DELIVERY_REVIEW_INTENT, EPISODE_PROPOSAL_INTENTS, Task, ToolResult
from agent.repositories.sqlite_state_repository import StateStore
from agent.repositories.tool_access import check_tool_deadline
from agent.schema import encode
from .ecg_window import get_ecg_window_analysis
from .state_tools import (
    af_events, alert_detail, alert_records, event_detail, event_episodes, latest_window, patient_state,
    pinned_episode, pinned_state, recent_events, trend, waveform_delivery_evidence,
)


@dataclass(frozen=True)
class Tool:
    description: str
    category: str
    execute: Callable[[StateStore, Task], ToolResult]
    allowed_intents: frozenset[str]
    output_type: type
    output_fields: tuple[tuple[str, type], ...]
    required_inputs: tuple[tuple[str, type], ...] = ()
    nullable_output: bool = True
    timeout_s: float = 5.0
    max_retries: int = 1
    enabled: bool = True
    side_effect: str = "read_only"
    requires_approval: bool = False
    idempotent: bool = True
    version: str = "2"
    supported_modalities: tuple[str, ...] = ("ECG",)
    supported_leads: tuple[str, ...] | None = None

    def __post_init__(self):
        if (not isfinite(self.timeout_s) or self.timeout_s <= 0
                or type(self.max_retries) is not int or not 0 <= self.max_retries <= 2):
            raise ValueError("invalid tool execution budget")

    def validate_input(self, task):
        if not isinstance(task, Task):
            raise TypeError("expected a validated Task")
        if task.intent not in self.allowed_intents:
            raise ValueError("tool is unavailable for this task intent")
        for key, expected in self.required_inputs:
            value = getattr(task, key)
            if type(value) is not expected or (expected is str and not value.strip()):
                raise ValueError(f"tool requires {key}")

    def call(self, store, task):
        self.validate_input(task)
        result = self.execute(store, task)
        if not isinstance(result, ToolResult) or type(result.window_ids) is not tuple or not all(
            isinstance(value, str) and value for value in result.window_ids
        ):
            raise TypeError("invalid tool result envelope")
        data = result.data
        if data is None:
            if not self.nullable_output or result.window_ids:
                raise TypeError("unavailable tool output cannot reference source windows")
        elif type(data) is not self.output_type:
            raise TypeError("invalid tool output type")
        else:
            for item in data if self.output_type is list else (data,):
                check_tool_deadline()
                if type(item) is not dict or any(type(item.get(key)) is not expected for key, expected in self.output_fields):
                    raise TypeError("invalid tool output fields")
        encode(asdict(result))
        return result


_STATE = (("snapshot_id", str), ("current_physiological_state", dict), ("current_signal_state", dict))
_EPISODE = (("event_id", str), ("event_version", int), ("availability_time", str))
_EVENT = (("event_id", str), ("first_window_id", str), ("last_window_id", str))

TOOLS = {
    "get_ecg_window_analysis": Tool(
        "Read committed ECG measurements and rhythm screening for one window.", "signal_analysis",
        get_ecg_window_analysis, frozenset({"ecg-window-analysis"}), dict,
        (("window_id", str), ("source", dict), ("measurement", dict), ("rhythm", list)),
        (("window_id", str), ("available_by", str)),
    ),
    "get_latest_window": Tool(
        "Read the latest ECG window and its monitoring context.", "state_access",
        latest_window, EPISODE_PROPOSAL_INTENTS | {"latest", "trend"}, dict, (("window_id", str), ("measurement", dict)),
    ),
    "get_hr_trend": Tool(
        "Summarize usable HR and RR over an explicit event-time interval.", "longitudinal",
        trend, frozenset({"trend"}), dict, (("window_count", int), ("rr_summary", dict)), (("since", str),),
    ),
    "get_recent_events": Tool(
        "Read recent operational monitoring events.", "proactive_context",
        recent_events, frozenset({"events"}), list, _EVENT, nullable_output=False,
    ),
    "get_event_evidence": Tool(
        "Read evidence for one operational monitoring event.", "proactive_context",
        event_detail, frozenset({"event"}), dict, _EVENT, (("event_id", str),),
    ),
    "get_patient_state": Tool(
        "Read or reconstruct longitudinal state for one monitoring context.", "state_access",
        patient_state, frozenset({"state"}), dict, _STATE,
    ),
    "get_af_events": Tool(
        "Read versioned AF episode records.", "proactive_context",
        af_events, frozenset({"af-events"}), list, (("event_id", str), ("event_version", int)), nullable_output=False,
    ),
    "get_event_episodes": Tool(
        "Read operational, AF and specialty episodes through the unified event contract.", "proactive_context",
        event_episodes, frozenset({"episodes"}), list, _EPISODE, nullable_output=False,
    ),
    "get_alert_records": Tool(
        "Read internal alert records and their linked evidence.", "proactive_context",
        alert_records, frozenset({"alerts"}), list, (("alert_id", str), ("source_window_id", str)), nullable_output=False,
    ),
    "get_alert_detail": Tool(
        "Read one alert version and its original episode references.", "proactive_context",
        alert_detail, frozenset({"alert-detail"}), dict, (("alert", dict), ("episodes", list)),
        (("alert_id", str), ("available_by", str)),
    ),
    "get_pinned_episode": Tool(
        "Read the episode revision pinned to an internal review.", "proactive_context",
        pinned_episode, EPISODE_PROPOSAL_INTENTS, dict, _EPISODE,
        (("event_id", str), ("event_version", int), ("available_by", str)),
    ),
    "get_pinned_state": Tool(
        "Read the recorded snapshot pinned to an internal review.", "state_access",
        pinned_state, EPISODE_PROPOSAL_INTENTS, dict, _STATE, (("snapshot_id", str), ("available_by", str)),
    ),
    "get_waveform_delivery_evidence": Tool(
        "Read the acquisition delivery interruption pinned to a review.", "proactive_context",
        waveform_delivery_evidence, frozenset({DELIVERY_REVIEW_INTENT}), dict,
        (("interruption_id", str), ("record_id", str), ("time_basis", str), ("deadline_at", str), ("detected_at", str)),
        (("delivery_interruption_id", str), ("delivery_record_id", str), ("available_by", str)),
    ),
}


def tool_specifications(intent=None):
    """Describe the exact contracts available to deterministic and future planners."""
    return [
        {
            "name": name, "description": tool.description, "category": tool.category, "version": tool.version,
            "allowed_intents": sorted(tool.allowed_intents), "supported_modalities": tool.supported_modalities,
            "supported_leads": tool.supported_leads, "side_effect": tool.side_effect,
            "enabled": tool.enabled, "idempotent": tool.idempotent, "requires_approval": tool.requires_approval,
            "timeout_s": tool.timeout_s, "max_retries": tool.max_retries,
            "input_schema": {
                "contract": "Task",
                "required_fields": {"patient": "str", "stream": "str", "until": "str"}
                | {key: value.__name__ for key, value in tool.required_inputs},
            },
            "output_schema": {
                "contract": "ToolResult", "data_type": tool.output_type.__name__, "nullable": tool.nullable_output,
                "required_record_fields": {key: value.__name__ for key, value in tool.output_fields},
            },
        }
        for name, tool in TOOLS.items() if intent is None or intent in tool.allowed_intents
    ]
