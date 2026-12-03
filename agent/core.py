"""Shared query and event orchestration with scoped, traceable tool execution."""

from dataclasses import asdict, dataclass
from datetime import datetime
from math import isclose
from typing import Callable
from uuid import uuid4
import json

from .schema import encode, now, timestamp
from .state import StateStore
from .patient_state import measurement_summary, measurements, monitoring_state, snapshot_anchor_ids
from .projection_store import ProjectionRepository
from .af_store import latest_episodes


@dataclass(frozen=True)
class Task:
    patient: str
    stream: str
    intent: str
    until: str
    since: str | None = None
    event_id: str | None = None
    trigger: str = "query"
    available_by: str | None = None
    state_mode: str = "reconstructed"

    def __post_init__(self):
        if not all(isinstance(value, str) and value.strip() for value in (self.patient, self.stream)):
            raise ValueError("patient and stream are required")
        object.__setattr__(self, "until", timestamp(self.until))
        if self.since is not None:
            object.__setattr__(self, "since", timestamp(self.since))
            if self.since >= self.until:
                raise ValueError("since must precede until")
        if self.intent == "trend" and self.since is None:
            raise ValueError("trend requires an explicit since timestamp")
        if self.intent == "event" and not self.event_id:
            raise ValueError("event requires an event ID")
        if self.available_by is not None:
            if self.intent not in ("state", "af-events"):
                raise ValueError("available-by is supported for state and AF event queries")
            object.__setattr__(self, "available_by", timestamp(self.available_by))
        if self.state_mode not in ("recorded", "reconstructed") or (
            self.state_mode == "recorded" and self.intent != "state"
        ):
            raise ValueError("state mode must be recorded or reconstructed for state queries")

    @property
    def scope(self):
        return self.patient, self.stream


@dataclass(frozen=True)
class ToolResult:
    data: dict | list | None
    window_ids: tuple[str, ...]


@dataclass(frozen=True)
class Tool:
    version: str
    execute: Callable[[StateStore, Task], ToolResult]
    output_type: type

    def call(self, store, task):
        if not isinstance(task, Task):
            raise TypeError("expected a validated Task")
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


def latest_window(store, task):
    row = store.latest(task.scope, task.until)
    if row is None:
        return ToolResult(None, ())
    elapsed = datetime.fromisoformat(task.until) - datetime.fromisoformat(row["end"])
    return ToolResult(json.loads(row["body"]) | {"seconds_before_query_end": elapsed.total_seconds()}, (row["id"],))


def trend(store, task):
    rows = measurements(store.db, task.scope, task.since, task.until, now())
    result = measurement_summary([row for row in rows if row["start"] >= task.since], task.since, task.until)
    ids = result["source_window_ids"]
    anchor = ids[-1] if ids else None
    result["through_window_id"] = anchor
    return ToolResult(result, (anchor,) if anchor else ())


def recent_events(store, task):
    events = store.events(task.scope, task.until, 20)
    return ToolResult(events, tuple(event["last_window_id"] for event in events))


def af_events(store, task):
    episodes = latest_episodes(store, task.scope, task.until, task.available_by or now(), include_inactive=True)
    return ToolResult(episodes, tuple(event["anchor_window_id"] for event in episodes))


def event_detail(store, task):
    event = store.event(task.scope, task.event_id, task.until)
    if event is None:
        return ToolResult(None, ())
    return ToolResult(event, (event["first_window_id"], event["last_window_id"]))


def patient_state(store, task):
    cutoff = task.available_by or now()
    repository = ProjectionRepository(store)
    if task.state_mode == "recorded":
        result = repository.recorded(task.scope, task.until, cutoff)
        return ToolResult(result, snapshot_anchor_ids(result) if result else ())
    result, windows = monitoring_state(store, task.scope, task.until, cutoff)
    if result is not None:
        result = repository.save_reconstruction(result, task.until, cutoff)
    return ToolResult(result, windows)


TOOLS = {
    "get_latest_window": Tool("1", latest_window, dict),
    "get_hr_trend": Tool("1", trend, dict),
    "get_recent_events": Tool("1", recent_events, list),
    "get_event_evidence": Tool("1", event_detail, dict),
    "get_patient_state": Tool("1", patient_state, dict),
    "get_af_events": Tool("1", af_events, list),
}

TASK_PROFILES = {
    "latest": ("get_latest_window",),
    "trend": ("get_hr_trend",),
    "events": ("get_recent_events",),
    "event": ("get_event_evidence",),
    "state": ("get_patient_state",),
    "af-events": ("get_af_events",),
}


def verify(store, task, name, result):
    issues = []
    evidence = []
    for window_id in dict.fromkeys(result.window_ids):
        row = store.window(window_id)
        if row is None or (row["patient"], row["stream"]) != task.scope:
            issues.append("window_source_mismatch")
            continue
        if row["end"] > task.until:
            issues.append("window_after_query_end")
            continue
        if task.available_by is not None and row["processed"] > task.available_by:
            issues.append("evidence_after_availability_cutoff")
            continue
        body = json.loads(row["body"])
        measurement = body["measurement"]
        hr, rr = measurement["heart_rate_bpm"], measurement["median_rr_ms"]
        if measurement["quality"] == "usable":
            if hr is None or rr is None or rr <= 0 or not isclose(hr * rr, 60000, abs_tol=1):
                issues.append("inconsistent_hr_rr")
        elif hr is not None or rr is not None:
            issues.append("measurement_on_unusable_signal")
        evidence.append({key: body[key] for key in (
            "window_id", "record_id", "source_ref", "start", "end", "time_basis", "processed_at",
            "analyzer_version",
        )} | {"quality": measurement["quality"]})
    if result.data is None or result.data == []:
        issues.append("no_matching_data")
    elif not evidence:
        issues.append("no_source_evidence")
    if name == "get_hr_trend" and result.data["window_count"] == 0:
        issues.append("no_usable_measurements_in_range")
    if name == "get_latest_window" and evidence and evidence[0]["quality"] != "usable":
        issues.append("latest_signal_unusable")
    return list(dict.fromkeys(issues)), evidence


def run_task(store, task):
    plan = TASK_PROFILES.get(task.intent)
    if plan is None:
        raise ValueError(f"unsupported query intent: {task.intent}")
    attempts = []
    for name in plan:
        tool = TOOLS[name]
        result = tool.call(store, task)
        issues, evidence = verify(store, task, name, result)
        attempts.append({
            "tool": name, "version": tool.version, "issues": issues,
            "data": result.data if not issues else None, "evidence": evidence,
        })
    # One supplemental lookup can establish whether the source has any history.
    if task.intent == "trend" and attempts[0]["issues"]:
        result = TOOLS["get_latest_window"].call(store, task)
        issues, evidence = verify(store, task, "get_latest_window", result)
        attempts.append({
            "tool": "get_latest_window", "version": TOOLS["get_latest_window"].version,
            "issues": issues, "evidence": evidence, "role": "context_only",
        })
    primary = attempts[0]
    recorded = now()
    report = {
        "run_id": uuid4().hex, "task": asdict(task), "recorded_at": recorded,
        "status": "needs_review" if primary["issues"] else "evidence_available",
        "result": primary["data"], "trace": attempts,
    }
    store.db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", (
        report["run_id"], *task.scope, recorded, encode(report),
    ))
    return report
