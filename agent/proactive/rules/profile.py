"""Load frozen rule definitions from JSON without executing expressions."""

from dataclasses import dataclass
from importlib.resources import files
import json
from pathlib import Path

from agent.alerts.schema import REVIEW_ACTIONS
from agent.schema import stable_id
from .conditions import validate

ACTIONS = {"create_agent_task", "request_data_quality_review", "request_human_review",
           "raise_internal_alert", "no_action"}


@dataclass(frozen=True)
class RuleDefinition:
    rule_id: str
    version: str
    enabled: bool
    condition: dict | None = None
    action: str = "no_action"
    task_intent: str | None = None
    source_type: str = "event_lifecycle"

    def __post_init__(self):
        if not all(isinstance(value, str) and value.strip() for value in (self.rule_id, self.version)):
            raise ValueError("rule ID and version are required")
        if type(self.enabled) is not bool or self.action not in ACTIONS:
            raise ValueError("invalid rule enablement or unsupported action")
        if self.source_type not in ("event_lifecycle", "operational_event", "state_updated"):
            raise ValueError("unsupported rule source type")
        if self.action == "raise_internal_alert" and (
            self.source_type == "state_updated" or self.task_intent not in REVIEW_ACTIONS
        ):
            raise ValueError("an internal alert requires event evidence and a supported review action")
        if self.enabled:
            validate(self.condition)
        if self.action != "no_action" and (not isinstance(self.task_intent, str) or not self.task_intent.strip()):
            raise ValueError("an internal action requires a task intent")


@dataclass(frozen=True)
class RuleSet:
    rule_set_id: str
    version: str
    rules: tuple[RuleDefinition, ...]
    content_hash: str


def load_rule_set(path=None):
    source = Path(path) if path else files(__package__).joinpath("iridia_af_v1.json")
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or set(data) != {"rule_set_id", "version", "rules"}:
        raise ValueError("invalid rule set schema")
    if not all(isinstance(data[key], str) and data[key].strip() for key in ("rule_set_id", "version")):
        raise ValueError("rule set ID and version are required")
    if not isinstance(data["rules"], list) or not data["rules"]:
        raise ValueError("a rule set requires at least one rule")
    rules = tuple(RuleDefinition(**rule) for rule in data["rules"])
    if len({rule.rule_id for rule in rules}) != len(rules):
        raise ValueError("duplicate rule ID in one rule set")
    return RuleSet(data["rule_set_id"], data["version"], rules, stable_id(data))
