"""Process durable per-scope AF work and hand off to state and rules."""

import json
import sqlite3

from agent.alerts.lifecycle import AlertLifecycle
from agent.repositories.af_repository import AFRepository
from agent.repositories.af_worker_repository import AFWorkerRepository
from agent.repositories.monitoring_end_repository import MonitoringEndRepository
from agent.repositories.rhythm_ingress_repository import RhythmIngress
from agent.trackers.health_state_tracker import project_pending
from .event_detector import AFProfile
from .event_pipeline import apply_af_replay
from .rule_engine import drain_rules
from .rules.profile import RuleDefinition, RuleSet


def subscribe_af(store, scope, profile, rules):
    with store.transaction(write=True):
        return AFWorkerRepository(store).subscribe(scope, profile, rules)


def processing_step(store, scope, profile, window_limit):
    repository = AFRepository(store)
    state = repository.bind_profile(scope, profile)
    final = store.latest(scope)
    release = store.observation_horizon(scope, final["record"])
    ceiling = max(final["end"], release["event_time"]) if release else final["end"]
    if state["complete"]:
        # Continue accepting corrections to a completed profile at its recorded endpoint.
        watermark = state["watermark"]
        reached_head = True
    else:
        ends = store.window_ends(scope, state["watermark"] or "", ceiling, window_limit + 1)
        watermark = ends[window_limit - 1] if len(ends) > window_limit else ceiling
        reached_head = watermark == ceiling
    endings = MonitoringEndRepository(store, scope)
    complete = reached_head and endings.ready_for_af(endings.get(), profile)
    return apply_af_replay(store, scope, profile, until=watermark, complete=complete), reached_head


def drain_af_work(store, scope, *, window_limit=1, step_limit=200):
    if type(window_limit) is not int or not 1 <= window_limit <= 1000:
        raise ValueError("window limit must be between 1 and 1000")
    if type(step_limit) is not int or not 1 <= step_limit <= 10000:
        raise ValueError("step limit must be between 1 and 10000")
    repository = AFWorkerRepository(store)
    ingress = RhythmIngress(store)
    counts = {"aggregation_steps": 0, "downstream_steps": 0, "episode_versions_written": 0,
              "rule_evaluations_written": 0, "alerts_created": 0, "alerts_escalated": 0,
              "rhythm_committed": 0, "rhythm_conflicts": 0}
    for _ in range(step_limit):
        job = None
        try:
            with store.transaction(write=True):
                resolved = ingress.drain(scope)
                counts["rhythm_committed"] += resolved["committed"]
                counts["rhythm_conflicts"] += resolved["conflicts"]
                job = repository.next_job(scope)
                if job is None:
                    break
                if job["phase"] == "aggregate":
                    profile = AFProfile(**json.loads(job["analysis_profile"]))
                    report, reached = processing_step(store, scope, profile, window_limit)
                    repository.begin_downstream(job, reached_head=reached)
                    counts["aggregation_steps"] += 1
                    counts["episode_versions_written"] += report["episode_versions_written"]
                    continue

            rules = load_bound_rules(job["rule_profile"])
            project_pending(store, scope)
            processed = drain_rules(store, scope, rules)
            alert_updates = AlertLifecycle(store).apply_pending(scope)
            if any(alert_updates.values()):
                project_pending(store, scope)
            with store.transaction(write=True):
                if repository.finish_downstream(job):
                    counts["downstream_steps"] += 1
            counts["rule_evaluations_written"] += processed["evaluations_written"]
            for key, count in alert_updates.items():
                counts[key] += count
        except (ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
            if job is not None:
                with store.transaction(write=True):
                    repository.record_failure(job, exc)
            raise
    pending = repository.next_job(scope) is not None or bool(ingress.ready(scope, 1))
    return dict(counts, work_pending=pending)


def load_bound_rules(body):
    data = json.loads(body)
    return RuleSet(data["rule_set_id"], data["version"],
                   tuple(RuleDefinition(**item) for item in data["rules"]), data["content_hash"])
