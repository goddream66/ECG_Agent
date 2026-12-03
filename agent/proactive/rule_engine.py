"""Evaluate committed, scoped evidence and persist internal workflow proposals."""

import json

from agent.alerts.schema import AlertRequest
from agent.repositories.alert_repository import AlertRepository
from agent.repositories.event_repository import EventRepository
from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.rule_repository import RuleRepository
from agent.schema import now, stable_id
from .rules.conditions import evaluate
from .rules.profile import load_rule_set


def resolve_context(store, repository, scope, source, cutoff):
    committed = json.loads(source["body"])
    episode = None
    event_time = committed.get("decision_watermark", committed.get("as_of_event_time"))
    if source["source_type"] in ("event_lifecycle", "operational_event"):
        episode = EventRepository(store).get(scope, committed["event_id"], "~", cutoff)
        snapshot = ProjectionRepository(store).recorded(scope, event_time, cutoff)
    else:
        snapshot = committed
    event = episode.payload if episode else None
    fields = {}
    if snapshot:
        fields["state.valid_coverage_ratio"] = snapshot.get("data_coverage", {}).get("valid_coverage_ratio")
    if event:
        summary = (snapshot or {}).get("event_summary", {})
        refs = summary.get("episode_refs", summary.get("af_episode_refs", ()))
        projected = any(ref["event_id"] == episode.event_id and ref["event_version"] == episode.event_version
                        for ref in refs)
        source_type = episode.provenance["source"]
        fields.update({
            "event.event_type": episode.event_type,
            "event.source": source_type,
            "event.status": episode.status,
            "event.previous_status": event.get("previous_status") or "none",
            "event.aggregation_status": event.get("aggregation_status"),
            "event.reason": event.get("reason"),
            "event.has_effective_support": (repository.support_is_traceable(scope, event)
                                            if source_type == "af" else bool(episode.evidence_refs)),
            "event.has_conflict": bool(event.get("conflicting_assessment_ids")),
            "event.has_interruption_evidence": bool(event.get("interruption")) or
            episode.event_type == "stream_gap" or episode.status == "interrupted",
            "event.snapshot_projected": True if projected else None,
        })
    return committed, event, snapshot, event_time, fields


def retract_pending(repository, alerts, scope, profile_key, event, cutoff):
    for trigger in repository.triggers_for_subject(scope, profile_key, event["event_id"]):
        if trigger["status"] == "retracted":
            continue
        repository.write_trigger(scope, profile_key, dict(
            trigger, revision=trigger["revision"] + 1, status="retracted",
            evidence_event_version=event["event_version"], recorded_at=cutoff,
        ))
        alerts.cancel_pending(scope, trigger["trigger_id"])
        proposal = repository.proposal(trigger["trigger_id"])
        if proposal and proposal["status"] == "pending":
            repository.write_proposal(scope, dict(proposal, revision=proposal["revision"] + 1,
                                                  status="cancelled", recorded_at=cutoff))


def propose(repository, alerts, scope, profile, rule, subject, event, evaluation):
    trigger_id = stable_id("rule-trigger", scope, profile.content_hash, rule.rule_id, rule.version, subject)
    prior = repository.trigger(trigger_id)
    if prior and prior["status"] != "retracted":
        return False
    revision = prior["revision"] + 1 if prior else 1
    cutoff = evaluation["knowledge_cutoff"]
    repository.write_trigger(scope, profile.content_hash, {
        "trigger_id": trigger_id, "revision": revision, "status": "open", "subject_id": subject,
        "rule_id": rule.rule_id, "rule_version": rule.version, "evaluation_id": evaluation["evaluation_id"],
        "evidence_event_version": event["event_version"] if event else None, "recorded_at": cutoff,
    })
    if rule.action == "raise_internal_alert":
        alerts.enqueue(scope, AlertRequest(
            request_id=stable_id("alert-request", trigger_id, revision), trigger_id=trigger_id,
            patient_id=scope[0], monitoring_context_id=scope[1], alert_type=event.get("event_type", event.get("kind")),
            event_time=evaluation["event_time_cutoff"],
            source_window_id=event.get("anchor_window_id") or event["last_window_id"],
            evidence_refs=[{"event_id": event["event_id"], "event_version": event["event_version"]}],
            requested_action=rule.task_intent, created_at=cutoff,
        ))
        return False
    if rule.action != "no_action":
        repository.write_proposal(scope, {
            "proposal_id": stable_id("rule-proposal", trigger_id, revision), "revision": 1,
            "trigger_id": trigger_id, "status": "pending", "proposal_type": rule.action,
            "task_intent": rule.task_intent, "evidence_refs": evaluation["evidence_refs"],
            "recorded_at": cutoff,
        })
        return True
    return False


def drain_rules(store, scope, profile=None):
    profile = profile or load_rule_set()
    repository = RuleRepository(store)
    alerts = AlertRepository(store)
    sources = {rule.source_type for rule in profile.rules if rule.enabled}
    counts = {"inputs_processed": 0, "evaluations_written": 0, "proposals_created": 0}
    while True:
        with store.transaction(write=True):
            repository.bind(profile)
            pending = repository.pending(scope, profile.content_hash, sources)
            if not pending:
                return counts
            for source in pending:
                cutoff = now()
                committed, event, snapshot, event_time, fields = resolve_context(
                    store, repository, scope, source, cutoff,
                )
                is_event = source["source_type"] != "state_updated"
                stale = event is not None and event["event_version"] != committed.get("event_version")
                missing = is_event and event is None
                if event and not stale and event["status"] in ("retracted", "superseded"):
                    retract_pending(repository, alerts, scope, profile.content_hash, event, cutoff)
                references = {
                    "episode": {"id": event["event_id"], "version": event["event_version"]} if event else None,
                    "snapshot_id": snapshot["snapshot_id"] if snapshot else None,
                }
                subject = committed["event_id"] if is_event else committed["snapshot_id"]
                for rule in profile.rules:
                    if not rule.enabled or rule.source_type != source["source_type"]:
                        continue
                    value, unknown = evaluate(rule.condition, fields) if not (stale or missing) else (None, [])
                    status = "skipped" if stale or missing else {
                        True: "matched", False: "not_matched", None: "unknown",
                    }[value]
                    result = {
                        "evaluation_id": stable_id("rule-evaluation", scope, profile.content_hash,
                                                   source["source_type"], source["id"], rule.rule_id, rule.version),
                        "rule_id": rule.rule_id, "rule_version": rule.version,
                        "rule_set_id": profile.rule_set_id, "rule_set_version": profile.version,
                        "scope": {"patient_id": scope[0], "monitoring_context_id": scope[1]},
                        "status": status, "condition_result": value, "unknown_fields": unknown,
                        "reason": ("episode_version_unavailable" if missing else
                                   "episode_version_superseded" if stale else None),
                        "event_time_cutoff": event_time, "knowledge_cutoff": cutoff, "evidence_refs": references,
                    }
                    repository.write_evaluation(scope, profile.content_hash, source["id"], result)
                    counts["evaluations_written"] += 1
                    if status == "matched":
                        counts["proposals_created"] += propose(
                            repository, alerts, scope, profile, rule, subject, event, result,
                        )
                repository.acknowledge(profile.content_hash, source)
                counts["inputs_processed"] += 1
