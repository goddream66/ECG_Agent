"""Evaluate AF detection, internal alerts and evidence reports by decision time."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter_ns

import numpy as np

from agent.alerts.lifecycle import AlertLifecycle
from agent.core.proposal_workflow import run_pending_proposals
from agent.proactive.rule_engine import drain_rules
from agent.proactive.rules.profile import RuleSet, load_rule_set
from agent.repositories.task_repository import TaskRepository
from agent.schema import encode, stable_id
from agent.trackers.health_state_tracker import project_pending
from .af_alert_metrics import alert_rates
from .cohort_metrics import ratio
from .event_metrics import duration, intersection, normalize


STAGES = ("detection", "confirmation", "alert")


def evaluation_rules():
    base = next(rule for rule in load_rule_set().rules if rule.rule_id == "RE_EVT_001")
    # A candidate can be interrupted before its first confirmation. The rule engine
    # deduplicates successful activations by event ID, including subsequent resumes.
    activation = [item for item in base.condition["all"] if item["field"] != "event.previous_status"]
    condition = {"all": [
        {"field": "event.event_type", "operator": "eq", "value": "atrial_fibrillation"},
        *activation,
    ]}
    review = replace(base, condition=condition)
    alert = replace(review, rule_id="AF_MONITORING_ALERT", action="raise_internal_alert", task_intent="review")
    rules = (review, alert)
    rule_set_id, version = "af-monitoring-evaluation", "1.0"
    return RuleSet(rule_set_id, version, rules, stable_id(rule_set_id, version, [asdict(rule) for rule in rules]))


def commit_outputs(store, scope, rules):
    """Commit AF review runs and internal alerts through their production workflows."""
    project_pending(store, scope)
    drain_rules(store, scope, rules)
    lifecycle = AlertLifecycle(store)
    alerts = lifecycle.repository
    pending_ids = alerts.pending_request_ids(scope)
    lifecycle.apply_pending(scope)
    alert_stamp = perf_counter_ns()
    created = [alerts.get(scope, f"requested:{key}", version=1) for key in pending_ids]
    reports = {}
    runs = TaskRepository(store)
    while batch := run_pending_proposals(store, scope)["tasks"]:
        report_stamp = perf_counter_ns()
        for task in batch:
            status, evidence, report = runs.evidence_run(scope, task["task_id"])
            reports[evidence["event_id"], evidence["event_version"]] = {
                "task_id": task["task_id"], "run_id": report["run_id"], "status": status,
                "completion_issues": report["completion_issues"], "recorded_at": report["recorded_at"],
                "completed_stamp": report_stamp, "evidence_report": report,
            }
    if created:
        project_pending(store, scope)
    return created, alert_stamp, reports


def distribution(values):
    if not values:
        return {"count": 0, "median": None, "p90": None, "p95": None}
    median, p90, p95 = np.percentile(values, [50, 90, 95]).tolist()
    return {"count": len(values), "median": median, "p90": p90, "p95": p95}


def contains(spans, point):
    return any(start <= point < stop for start, stop in spans)


def summarize_monitoring(actions, references, mask):
    """Score point decisions independently of episode support interval IoU."""
    mask = normalize(mask)
    known, uncertain = [], []
    for ref in references:
        observed = list(intersection(normalize(ref["intervals"]), mask))
        if not observed:
            continue
        entries = known if ref["duration_audit_status"] == "within_tolerance" else uncertain
        entries.append((ref, observed))
    af = normalize(span for _, spans in known for span in spans)
    uncertain = normalize(span for _, spans in uncertain for span in spans)
    known_seconds = duration(mask) - duration(uncertain) + duration(intersection(uncertain, af))

    actions = sorted(actions, key=lambda row: row["event_equivalent_seconds"])
    by_stage = defaultdict(list)
    alert_outcomes = Counter(unmatched=0, in_reference_af=0, unknown_reference=0)
    reports = Counter(linked=0, evidence_available=0, needs_review=0, missing=0)
    for action in actions:
        point = action["event_equivalent_seconds"]
        kind = action["stage"]
        by_stage[kind].append(action)
        if kind == "alert":
            outcome = ("in_reference_af" if contains(af, point) else "unknown_reference"
                       if not contains(mask, point) or contains(uncertain, point) else "unmatched")
            alert_outcomes[outcome] += 1
            report = action.get("report")
            reports["linked" if report else "missing"] += 1
            if report:
                reports[report["status"]] += 1

    report_delays = [
        row["report"]["replay_seconds"] - row["replay_seconds"]
        for row in by_stage["alert"] if row.get("report")
    ]
    outcomes = []
    delays = defaultdict(list)
    counts = Counter({stage: 0 for stage in STAGES})
    alerted_reports = 0
    for ref, observed in known:
        onset = ref.get("boundary_points_seconds", {}).get("onset")
        onset_visible = onset is not None and contains(observed, onset)
        row = {
            "reference_id": ref["id"], "observable_intervals_seconds": observed, "censored": ref["censored"],
            "observable_onset_seconds": onset if onset_visible else None,
        }
        for stage in STAGES:
            first = next((item for item in by_stage[stage]
                          if contains(observed, item["event_equivalent_seconds"])), None)
            row[stage] = first
            if first is not None:
                counts[stage] += 1
                if onset_visible:
                    latency = first["event_equivalent_seconds"] - onset
                    row[f"{stage}_latency_seconds"] = latency
                    delays[stage].append(latency)
        linked = [item["report"] for item in by_stage["alert"]
                  if item.get("report") and contains(observed, item["event_equivalent_seconds"])]
        complete = next((item for item in linked if item["status"] == "evidence_available"), None)
        row["report"] = complete or next(iter(linked), None)
        alerted_reports += complete is not None
        outcomes.append(row)

    alerts = alert_outcomes.total()
    return {
        "reference_af_episodes": len(known), "uncertain_reference_episodes": sum(
            ref["duration_audit_status"] != "within_tolerance" for ref in references),
        "benchmark_observable_seconds": duration(mask), "known_reference_seconds": known_seconds,
        "covered_reference_by_stage": dict(counts),
        "reference_coverage_by_stage": {stage: ratio(counts[stage], len(known)) for stage in STAGES},
        "alert_missed_reference_rate": ratio(len(known) - counts["alert"], len(known)),
        "alerts": alerts, "alert_outcomes": dict(alert_outcomes),
        "unmatched_alerts_per_known_monitoring_hour": ratio(alert_outcomes["unmatched"] * 3600, known_seconds),
        "reported_reference_episodes": alerted_reports,
        "reference_evidence_report_coverage": ratio(alerted_reports, len(known)),
        "report_outcomes": dict(reports), "report_evidence_available_rate": ratio(reports["evidence_available"], alerts),
        "alert_to_report_completion_replay_seconds": distribution(report_delays),
        "latency_seconds": {stage: distribution(delays[stage]) for stage in STAGES},
        "reference_outcomes": outcomes, "alert_details": by_stage["alert"],
    }



def cohort_report(paths):
    """Pool compatible one-record workflow results using one denominator per metric."""
    policy = None
    records = {}
    observed = known = references = uncertain = reported = 0
    coverage, alerts, reports = Counter(), Counter(), Counter()
    latencies = defaultdict(list)
    report_delays = []
    primary_protocol = None
    primary_counts, unattributed = Counter(), Counter()
    for path in paths:
        raw = path.read_bytes()
        source = json.loads(raw)
        report = source["monitoring_workflow"]
        primary = source.get("primary_alert_metrics")
        identity = source["record_id"]
        if identity in records:
            raise ValueError(f"duplicate monitoring record: {identity}")
        settings = {key: source[key] for key in (
            "protocol_sha256", "split", "replay_clock", "replay_speed", "model_runtime", "aggregation_profile_key",
            "preprocessing_in_timed_path", "preprocessed_input_sha256",
        )} | {key: report[key] for key in ("rule_set_sha256", "attribution", "alert_delivery_mode")}
        if primary:
            settings.update({key: source[key] for key in ("screening", "producer", "producer_version", "rr_profile_sha256")})
        if policy is not None and policy != settings:
            raise ValueError("monitoring reports must share the frozen protocol, workflow, runtime and replay clock")
        policy = settings
        records[identity] = {"patient_id": source["patient_id"], "report_sha256": sha256(raw).hexdigest()}
        if len(records) > 1 and bool(primary) != bool(primary_protocol):
            raise ValueError("cannot pool legacy and Table 8 alert reports")
        if primary:
            if primary_protocol is not None and primary_protocol != primary["protocol"]:
                raise ValueError("alert reports must share the Table 8 scoring protocol")
            primary_protocol = primary["protocol"]
            primary_counts.update(primary["counts"])
            unattributed.update(primary["unattributed_actions"])
            records[identity].update(
                source_manifest_sha256=source["source_manifest_sha256"], sample_start=source["sample_start"],
                sample_end=source["sample_end"], reference_grid_sha256=primary["reference_grid_sha256"],
            )
        observed += report["benchmark_observable_seconds"]
        known += report["known_reference_seconds"]
        references += report["reference_af_episodes"]
        uncertain += report["uncertain_reference_episodes"]
        reported += report["reported_reference_episodes"]
        coverage.update(report["covered_reference_by_stage"])
        alerts.update(report["alert_outcomes"])
        reports.update(report["report_outcomes"])
        for row in report["reference_outcomes"]:
            for stage in STAGES:
                if f"{stage}_latency_seconds" in row:
                    latencies[stage].append(row[f"{stage}_latency_seconds"])
        report_delays.extend(
            row["report"]["replay_seconds"] - row["replay_seconds"]
            for row in report["alert_details"] if row.get("report")
        )
    if not records:
        raise ValueError("at least one monitoring workflow report is required")
    result = {
        "schema_version": "1.0", "protocol": policy, "records": records,
        "record_count": len(records), "patient_count": len({row["patient_id"] for row in records.values()}),
        "benchmark_observable_seconds": observed, "known_reference_seconds": known,
        "reference_af_episodes": references, "uncertain_reference_episodes": uncertain,
        "covered_reference_by_stage": dict(coverage),
        "reference_coverage_by_stage": {stage: ratio(coverage[stage], references) for stage in STAGES},
        "alert_missed_reference_rate": ratio(references - coverage["alert"], references),
        "alerts": alerts.total(), "alert_outcomes": dict(alerts),
        "unmatched_alerts_per_known_monitoring_hour": ratio(alerts["unmatched"] * 3600, known),
        "reported_reference_episodes": reported, "reference_evidence_report_coverage": ratio(reported, references),
        "report_outcomes": dict(reports), "report_evidence_available_rate": ratio(reports["evidence_available"], alerts.total()),
        "latency_seconds": {stage: distribution(latencies[stage]) for stage in STAGES},
        "alert_to_report_completion_replay_seconds": distribution(report_delays),
    }
    if primary_protocol:
        result["primary_alert_metrics"] = {
            "protocol": primary_protocol, **alert_rates(primary_counts), "unattributed_actions": dict(unattributed),
        }
    return result


def _record_inputs(cohort):
    return {key: {field: value for field, value in row.items() if field != "report_sha256"}
            for key, row in cohort["records"].items()}


def compare_aggregation(window_support_paths, temporal_cell_paths):
    conditions = {}
    for name, paths in (("window_support", window_support_paths), ("temporal_cell", temporal_cell_paths)):
        reports = [json.loads(path.read_bytes()) for path in paths]
        if not reports or any(report.get("aggregation") != name for report in reports):
            raise ValueError(f"expected only replay reports for {name}")
        condition = cohort_report(paths)
        if "primary_alert_metrics" not in condition:
            raise ValueError("aggregation comparison requires the Table 8 alert scoring block")
        conditions[name] = condition
    left, right = conditions.values()
    setting = "aggregation_profile_key"
    if ({key: value for key, value in left["protocol"].items() if key != setting}
            != {key: value for key, value in right["protocol"].items() if key != setting}
            or left["primary_alert_metrics"]["protocol"] != right["primary_alert_metrics"]["protocol"]
            or _record_inputs(left) != _record_inputs(right)):
        raise ValueError("aggregation comparison requires the same records, reference grid and replay protocol")
    return {"schema_version": "af-alert-aggregation-comparison-1", "conditions": conditions}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pool single-record AF monitoring workflow reports.")
    parser.add_argument("--record-report", action="append", type=Path, help="repeat for each selected report.json")
    parser.add_argument("--window-support-report", action="append", type=Path)
    parser.add_argument("--temporal-cell-report", action="append", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.record_report and not (args.window_support_report or args.temporal_cell_report):
            result = cohort_report(args.record_report)
        elif args.window_support_report and args.temporal_cell_report and not args.record_report:
            result = compare_aggregation(args.window_support_report, args.temporal_cell_report)
        else:
            parser.error("supply --record-report or both paired aggregation report arguments")
        with args.output.open("x", encoding="utf-8", newline="\n") as output:
            output.write(encode(result) + "\n")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
