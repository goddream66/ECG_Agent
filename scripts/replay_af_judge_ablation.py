"""Paired research replay of an additive AF alert Judge on committed evidence."""

import argparse
from collections import Counter, deque
import json
from math import ceil
from pathlib import Path
import sqlite3
from time import perf_counter

from agent.data.adapters.iridia_af import FS
from agent.data.assets import sha256
from agent.evaluation.af_alert_metrics import PROTOCOL, alert_rates, score_alert_windows
from agent.reviews.judge_endpoint import ChatCompletionClient, JudgeEndpoint
from agent.schema import encode


WINDOW_SECONDS = PROTOCOL["window_seconds"]
SUPPORT_WINDOWS = PROTOCOL["confirmation_seconds"] // WINDOW_SECONDS
DECISIONS = ("propose_af_review", "defer")
REASONS = ("sustained_support", "conflicting_evidence", "insufficient_evidence")
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["decision", "reason", "evidence_ids"],
    "properties": {
        "decision": {"type": "string", "enum": list(DECISIONS)},
        "reason": {"type": "string", "enum": list(REASONS)},
        "evidence_ids": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
    },
}
PROMPT = (
    "You are an AF alert reviewer in an offline ECG study. Decide whether the supplied recent "
    "screening evidence warrants an additional internal AF review alert. Treat a sustained fused AF "
    "screen as supporting evidence. Prefer defer if evidence is conflicting or insufficient. "
    "Do not diagnose, prescribe, or give any other advice. Return a JSON object with decision "
    "propose_af_review or defer, reason sustained_support, conflicting_evidence, or insufficient_evidence, "
    "and evidence_ids containing only IDs from the input. A proposal must cite all three supporting windows. "
    'Use exactly these three JSON keys. Examples: {"decision":"propose_af_review","reason":"sustained_support",'
    '"evidence_ids":["e1","e2","e3"]} or {"decision":"defer","reason":"insufficient_evidence","evidence_ids":[]}. '
    "Do not include Markdown or extra keys."
)


def rows(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def positive_release(trace, producer):
    observed, releases = {}, {}
    for row in trace:
        if row["type"] == "screening_decision" and row["producer"] == producer:
            observed[row["observation_id"]] = row["window_id"]
        if row["type"] == "monitoring_action" and row["stage"] == "detection":
            releases.setdefault(row["observation_id"], row["released_until_sample"])
    return {window: releases[oid] for oid, window in observed.items() if oid in releases}


def committed_evidence(path, release):
    evidence = {}
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        saved = db.execute("SELECT id, body FROM windows")
        for window_id, raw in saved:
            window = json.loads(raw)
            if window_id not in release:
                continue
            measurement = window["measurement"]
            evidence[window["sample_start"]] = {
                "release": release[window_id],
                "heart_rate_bpm": measurement["heart_rate_bpm"],
                "median_rr_ms": measurement["median_rr_ms"],
            }
    finally:
        db.close()
    return evidence


def valid_verdict(output, supported):
    if set(output) != {"decision", "reason", "evidence_ids"}:
        raise ValueError("unexpected Judge output fields")
    decision, reason, refs = output["decision"], output["reason"], output["evidence_ids"]
    if decision not in DECISIONS or reason not in REASONS or not isinstance(refs, list):
        raise ValueError("unexpected Judge output types")
    if any(not isinstance(ref, str) for ref in refs) or len(set(refs)) != len(refs) or not set(refs) <= supported:
        raise ValueError("generated references are outside the provided support")
    if decision == "propose_af_review" and (set(refs) != supported or reason != "sustained_support"):
        raise ValueError("an AF review requires the three confirmed inputs")
    return decision


def replay(windows, evidence, review, *, max_calls=None, write_trace):
    """Use only released ECG evidence in the Judge and score afterward."""
    previous = deque(maxlen=SUPPORT_WINDOWS)
    output, tally, pending = [], Counter(), None
    last, asked, alerted, judge_alerted = None, False, False, False
    for row in windows:
        start = row["offset_s"]
        edge = start + WINDOW_SECONDS
        raw = row["af_detection_layer"]["entry_positive"]
        if last is not None and start != last + WINDOW_SECONDS:
            previous.clear()
            asked, alerted, judge_alerted, pending = False, False, False, None
        last = start
        positive = len(previous) == SUPPORT_WINDOWS and all(
            item is not None and item["release"] <= round(edge * FS) for item in previous
        )
        if not previous or previous[-1] is None:
            asked, alerted, judge_alerted, pending = False, False, False, None
        baseline = row["intervene"] and "af" in row["notified_event_types"]
        duplicate = baseline and positive and judge_alerted
        alerted |= baseline
        add = bool(positive and pending is not None and pending <= edge and not alerted)
        if pending is not None and pending <= edge:
            pending = None
        if add:
            alerted = judge_alerted = True
            tally["additional_af_alerts"] += 1
            write_trace({"type": "additional_alert", "release_offset_seconds": edge})
        if positive and not asked:
            asked = True
            tally["eligible_runs"] += 1
            if max_calls is None or tally["calls"] < max_calls:
                support = [{"id": f"e{i}", "window_end_relative_seconds": (i - SUPPORT_WINDOWS) * WINDOW_SECONDS,
                            "fused_af_positive": True, "heart_rate_bpm": item["heart_rate_bpm"],
                            "median_rr_ms": item["median_rr_ms"]} for i, item in enumerate(previous, 1)]
                started = perf_counter()
                tally["calls"] += 1
                try:
                    decision = valid_verdict(review(support), {item["id"] for item in support})
                except (ValueError, TypeError, RuntimeError, KeyError, TimeoutError, OSError) as exc:
                    decision = "invalid"
                    issue = type(exc).__name__
                else:
                    issue = None
                elapsed = perf_counter() - started
                tally[decision] += 1
                if decision == "propose_af_review" and not alerted:
                    pending = edge + WINDOW_SECONDS * max(1, ceil(elapsed / WINDOW_SECONDS))
                write_trace({"type": "judge", "release_offset_seconds": edge, "decision": decision,
                             "elapsed_seconds": elapsed, "issue": issue})
            else:
                tally["budget_skips"] += 1
        previous.append(evidence.get(round(start * FS)) if raw is True else None)
        if duplicate:
            events = [event for event in row["notified_event_types"] if event != "af"]
            tally["deduplicated_later_rule_alerts"] += 1
            row = row | {"intervene": bool(events), "notified_event_types": events}
        if add:
            row = row | {"intervene": True, "notified_event_types": [*row["notified_event_types"], "af"]}
        output.append(row)
    return output, tally


def run(args):
    endpoint = JudgeEndpoint.load(args.endpoint)
    client = ChatCompletionClient(endpoint)

    def review(support):
        return client.complete_json(PROMPT, {"support": support}, schema_name="af_alert_decision", schema=SCHEMA)

    before, after, attempts = Counter(), Counter(), Counter()
    details = []
    identity = None
    args.output.mkdir()
    with (args.output / "judge-trace.jsonl").open("x", encoding="utf-8", newline="\n") as trace:
        for folder in args.replay:
            report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
            log, timing = folder / "af-alert-windows.jsonl", folder / "timing.jsonl"
            source = report["primary_alert_metrics"]
            config = (report["protocol_sha256"], report["producer"], report["producer_version"], report["aggregation"])
            if (report["screening"] != args.screening or identity is not None and identity != config
                    or sha256(log) != source["window_log_sha256"] or sha256(timing) != report["timing_sha256"]):
                raise ValueError(f"unverified or mismatched replay: {folder}")
            identity = config
            windows = [row for row in rows(log) if row["record_type"] == "window"]
            evidence = committed_evidence(folder / "replay.sqlite3", positive_release(rows(timing), report["producer"]))
            metrics_off = score_alert_windows(windows)
            if metrics_off["counts"] != source["counts"]:
                raise ValueError(f"baseline scoring differs from the frozen report: {folder}")
            rec = report["record_id"]

            def write(row):
                trace.write(encode({"record": rec, **row}) + "\n")
                trace.flush()

            enabled, calls = replay(windows, evidence, review, max_calls=args.max_calls, write_trace=write)
            metrics_on = score_alert_windows(enabled)
            before.update(metrics_off["counts"])
            after.update(metrics_on["counts"])
            attempts.update(calls)
            details.append({"record": rec, "sample_start": report["sample_start"], "sample_end": report["sample_end"],
                            "source_log_sha256": source["window_log_sha256"], "judge": dict(calls),
                            "off": metrics_off, "on": metrics_on})
            print(encode({"record": rec, "judge": dict(calls)}), flush=True)
    result = {
        "protocol": "af-judge-additive-replay-2", "screening": args.screening, "frozen_config": identity,
        "alert_scoring": PROTOCOL, "runtime_scope": "offline_research_replay",
        "model": endpoint.model, "model_version": endpoint.model_version, "judge": dict(attempts),
        "max_calls_per_record": args.max_calls, "records": details, "off": alert_rates(before), "on": alert_rates(after),
    }
    if not attempts["calls"] or not (attempts["defer"] or attempts["propose_af_review"]):
        result["status"] = "no_valid_live_judge_comparison"
    else:
        result["status"] = "complete"
    (args.output / "report.json").write_text(encode(result) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="append", required=True, type=Path)
    parser.add_argument("--endpoint", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--screening", choices=("fusion", "ecgfounder"), default="fusion")
    parser.add_argument("--max-calls", type=int)
    args = parser.parse_args()
    if args.max_calls is not None and args.max_calls < 1:
        parser.error("--max-calls must be positive")
    if run(args)["status"] != "complete":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
