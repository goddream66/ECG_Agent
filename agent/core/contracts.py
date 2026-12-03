"""Task and tool-result contracts shared by reactive and proactive entry points."""

from dataclasses import dataclass

from agent.schema import timestamp


PROPOSAL_INTENTS = frozenset({"review_af_episode", "review_reopened_af_episode", "investigate_data_gap"})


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
    task_id: str | None = None
    proposal_id: str | None = None
    event_version: int | None = None
    snapshot_id: str | None = None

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
            object.__setattr__(self, "available_by", timestamp(self.available_by))
        if self.intent in PROPOSAL_INTENTS:
            if not all(isinstance(value, str) and value.strip() for value in (
                self.task_id, self.proposal_id, self.event_id, self.available_by,
            )) or type(self.event_version) is not int or self.event_version < 1:
                raise ValueError("proposal task requires a task ID, proposal ID, pinned event and knowledge cutoff")
        elif any(value is not None for value in (self.proposal_id, self.event_version, self.snapshot_id)):
            raise ValueError("only proposal tasks use pinned source revisions")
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
