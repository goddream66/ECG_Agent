"""Load frozen rule definitions from JSON without executing expressions."""

from dataclasses import dataclass
from importlib.resources import files
import json
from pathlib import Path

from agent.alerts.schema import ALERT_PRIORITY_ORDER, DELIVERY_MODES, REVIEW_ACTIONS, higher_priority
from agent.core.contracts import DELIVERY_REVIEW_INTENT
from agent.schema import stable_id
from .conditions import validate

ACTIONS = {"create_agent_task", "request_data_quality_review", "request_human_review",
           "raise_internal_alert", "no_action"}
EVENT_SOURCES = frozenset({"event_lifecycle", "operational_event", "specialty_event"})


@dataclass(frozen=True)
class RuleDefinition:
    rule_id: str
    version: str
    enabled: bool
    condition: dict | None = None
    action: str = "no_action"
    task_intent: str | None = None
    source_type: str = "event_lifecycle"
    delivery_mode: str | None = None
    alert_priority: str | None = None
    target_alert_rule_id: str | None = None

    def __post_init__(self):
        if not all(isinstance(value, str) and value.strip() for value in (self.rule_id, self.version)):
            raise ValueError("rule ID and version are required")
        if type(self.enabled) is not bool or self.action not in ACTIONS:
            raise ValueError("invalid rule enablement or unsupported action")
        if self.source_type not in EVENT_SOURCES | {"state_updated", "waveform_delivery"}:
            raise ValueError("unsupported rule source type")
        if self.action == "raise_internal_alert" and (
            self.source_type not in EVENT_SOURCES or self.task_intent not in REVIEW_ACTIONS
        ):
            raise ValueError("an internal alert requires event evidence and a supported review action")
        if self.delivery_mode is not None and (
            self.action != "raise_internal_alert" or self.delivery_mode not in DELIVERY_MODES
        ):
            raise ValueError("alert delivery mode requires an internal alert action and an authorized delivery mode")
        if self.alert_priority is not None and (
            self.action != "raise_internal_alert" or self.alert_priority not in ALERT_PRIORITY_ORDER
        ):
            raise ValueError("an alert priority requires an internal alert action and a supported priority")
        if self.target_alert_rule_id is not None and (
            self.action != "raise_internal_alert" or self.alert_priority is None or self.delivery_mode is not None
            or not isinstance(self.target_alert_rule_id, str) or not self.target_alert_rule_id.strip()
        ):
            raise ValueError("an escalation requires a target alert rule and priority and inherits its delivery mode")
        if self.action in ("create_agent_task", "request_data_quality_review") and (
            (self.source_type == "waveform_delivery") != (self.task_intent == DELIVERY_REVIEW_INTENT)
        ):
            raise ValueError("the waveform delivery review task requires the waveform delivery source")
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

    def __post_init__(self):
        by_id = {rule.rule_id: rule for rule in self.rules}
        if len(by_id) != len(self.rules):
            raise ValueError("duplicate rule ID in one rule set")
        for rule in self.rules:
            if rule.target_alert_rule_id is None:
                continue
            target = by_id.get(rule.target_alert_rule_id)
            if (target is None or target.action != "raise_internal_alert" or target.target_alert_rule_id is not None
                    or target.source_type != rule.source_type or (rule.enabled and not target.enabled)):
                raise ValueError("target must be a base alert rule with the same source type")
            if not higher_priority(rule.alert_priority, target.alert_priority or "informational"):
                raise ValueError("escalation priority must be higher than the base alert priority")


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
    return RuleSet(data["rule_set_id"], data["version"], rules, stable_id(data))
