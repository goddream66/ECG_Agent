"""Task and tool-result contracts shared by reactive and proactive entry points."""

from dataclasses import dataclass

from agent.schema import timestamp


EPISODE_PROPOSAL_INTENTS = frozenset({
    "review_af_episode", "review_reopened_af_episode", "investigate_data_gap", "reconcile_retracted_af_episode",
    "review_specialty_episode",
})
DELIVERY_REVIEW_INTENT = "investigate_waveform_delivery"
PROPOSAL_INTENTS = EPISODE_PROPOSAL_INTENTS | {DELIVERY_REVIEW_INTENT}


def _identifier(value):
    return isinstance(value, str) and bool(value.strip())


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
    delivery_interruption_id: str | None = None
    delivery_record_id: str | None = None
    window_id: str | None = None
    alert_id: str | None = None
    alert_version: int | None = None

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
        if self.intent == "ecg-window-analysis" and not _identifier(self.window_id):
            raise ValueError("ECG window analysis requires a window ID")
        if self.window_id is not None and self.intent != "ecg-window-analysis":
            raise ValueError("only ECG window analysis accepts a window ID")
        if self.intent == "event" and not self.event_id:
            raise ValueError("event requires an event ID")
        if self.intent == "alert-detail":
            if not _identifier(self.alert_id):
                raise ValueError("alert detail requires an alert ID")
            if self.alert_version is not None and (type(self.alert_version) is not int or self.alert_version < 1):
                raise ValueError("invalid alert version")
        elif self.alert_id is not None or self.alert_version is not None:
            raise ValueError("only alert detail accepts an alert ID and version")
        if self.available_by is not None:
            object.__setattr__(self, "available_by", timestamp(self.available_by))
        if self.intent in PROPOSAL_INTENTS and not all(
            _identifier(value) for value in (self.task_id, self.proposal_id, self.available_by)
        ):
            raise ValueError("proposal task requires a task ID, proposal ID and knowledge cutoff")
        if self.intent in EPISODE_PROPOSAL_INTENTS:
            if not _identifier(self.event_id) or type(self.event_version) is not int or self.event_version < 1:
                raise ValueError("episode proposal requires a pinned event version")
        elif self.event_version is not None or self.snapshot_id is not None:
            raise ValueError("only episode proposals use pinned event and snapshot versions")
        if self.intent == DELIVERY_REVIEW_INTENT:
            if (not all(_identifier(value) for value in (self.delivery_interruption_id, self.delivery_record_id))
                    or self.event_id is not None):
                raise ValueError("waveform delivery review requires a pinned interruption and record")
        elif self.delivery_interruption_id is not None or self.delivery_record_id is not None:
            raise ValueError("only waveform delivery reviews pin interruption records")
        if self.intent not in PROPOSAL_INTENTS and self.proposal_id is not None:
            raise ValueError("only proposal tasks use proposal IDs")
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
