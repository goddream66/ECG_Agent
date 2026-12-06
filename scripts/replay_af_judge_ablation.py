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
JUDGE_MODES = ("legacy", "evidence", "always-propose", "conflict-rule")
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
EVIDENCE_PROMPT = (
    "You review three completed ECG windows in an offline AF alert study. Decide whether to add "
    "an internal AF review alert. All cases were selected by a sustained fused screen. Evaluate "
    "the independent ECGFounder and RR outputs, signal quality, and evidence availability. "
    "Heart rate, median RR, and fused positivity alone cannot resolve branch disagreement. "
    "Defer on unresolved conflicts or insufficient evidence. Treat model scores as engineering "
    "scores with the supplied semantics. Do not diagnose, prescribe, or give advice. Return only "
    "a JSON object with decision propose_af_review or defer, reason sustained_support, "
    "conflicting_evidence, or insufficient_evidence, and evidence_ids from the provided windows. "
    "A proposal must use sustained_support and cite all three windows."
)


def rows(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def released_detections(trace, producer):
    observed, releases = {}, {}
    for row in trace:
        if row["type"] == "screening_decision" and row["producer"] == producer:
            observed[row["observation_id"]] = row["window_id"]
        if row["type"] == "monitoring_action" and row["stage"] == "detection":
            releases.setdefault(row["observation_id"], row["released_until_sample"])
    return {window: (oid, releases[oid]) for oid, window in observed.items() if oid in releases}


def positive_release(trace, producer):
    return {window: sample for window, (_, sample) in released_detections(trace, producer).items()}


def _rhythm_evidence(db, window_id, observation_id):
    def read(identifier):
        row = db.execute("SELECT body FROM rhythm_observations WHERE id=? AND window_id=?",
                         (identifier, window_id)).fetchone()
        if row is None:
            raise ValueError("committed Judge observation is missing")
        return json.loads(row[0])

    def evidence(row, label):
        return {field: row.get(field) for field in ("status", "quality", "score", "score_semantics")} | {"label": label}

    fused = read(observation_id)
    provenance = fused.get("provenance") or {}
    branches = provenance.get("branches")
    if branches is None:
        return {"ecgfounder": evidence(fused, fused.get("label")), "branch_disagreement": None}
    rr, model = branches
    rr_row, model_row = read(rr["observation_id"]), read(model["observation_id"])
    features = (rr_row.get("provenance") or {}).get("features") or {}
    return {
        "rr": evidence(rr_row, rr["label"]) | {"features": {
            name: features.get(name) for name in (
                "valid_rr_count", "valid_rr_ratio", "rr_cv", "delta_rr_entropy", "turning_point_ratio",
            )
        }},
        "ecgfounder": evidence(model_row, model["label"]),
        "model_logit_threshold": provenance.get("model_logit_threshold"),
        "branch_disagreement": provenance.get("conflict"),
    }


def committed_evidence(path, release, *, observations=None):
    evidence = {}
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        saved = db.execute(
            "SELECT windows.id, windows.body FROM json_each(?) AS selected "
            "CROSS JOIN windows ON windows.id=selected.value", (encode(list(release)),),
        )
        for window_id, raw in saved:
            window = json.loads(raw)
            measurement = window["measurement"]
            row = {
                "release": release[window_id],
                "window_id": window_id,
                "heart_rate_bpm": measurement["heart_rate_bpm"],
                "median_rr_ms": measurement["median_rr_ms"],
            }
            if observations is not None:
                oid = observations[window_id]
                row["rhythm_observation_id"] = oid
                row["details"] = _rhythm_evidence(db, window_id, oid) | {
                    "signal_quality": measurement.get("raw_quality_status", measurement["quality"]),
                    "measurement_quality": measurement["quality"],
                }
            evidence[window["sample_start"]] = row
    finally:
        db.close()
    return evidence


def deterministic_review(support, *, conflict_rule):
    if conflict_rule and any(item.get("branch_disagreement") for item in support):
        return {"decision": "defer", "reason": "conflicting_evidence", "evidence_ids": [
            item["id"] for item in support if item.get("branch_disagreement")
        ]}
    return {"decision": "propose_af_review", "reason": "sustained_support",
            "evidence_ids": [item["id"] for item in support]}


def paired_first_alerts(off, on):
    counts = Counter(dict.fromkeys(("newly_alerted", "lost_alert", "earlier", "later", "same", "unalerted"), 0))
    pairs = []
    for before, after in zip(off, on, strict=True):
        start, end = before["start_s"], before["end_s"]
        if (start, end) != (after["start_s"], after["end_s"]):
            raise ValueError("Judge comparison changed the reference episodes")
        first_off, first_on = before["first_alert_s"], after["first_alert_s"]
        if first_off is None:
            status = "unalerted" if first_on is None else "newly_alerted"
        elif first_on is None:
            status = "lost_alert"
        elif first_on == first_off:
            status = "same"
        else:
            status = "earlier" if first_on < first_off else "later"
        counts[status] += 1
        pairs.append({"start_s": start, "end_s": end, "off_s": first_off, "on_s": first_on, "status": status})
    return counts, pairs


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
                support = [
                    {"id": f"e{i}", "window_end_relative_seconds": (i - SUPPORT_WINDOWS) * WINDOW_SECONDS,
                     "fused_af_positive": True, "heart_rate_bpm": item["heart_rate_bpm"],
                     "median_rr_ms": item["median_rr_ms"]}
                    | (item["details"] | {"available_relative_to_decision_seconds": item["release"] / FS - edge}
                       if "details" in item else {})
                    for i, item in enumerate(previous, 1)
                ]
                started = perf_counter()
                tally["calls"] += 1
                try:
                    verdict = review(support)
                    decision = valid_verdict(verdict, {item["id"] for item in support})
                except (ValueError, TypeError, RuntimeError, KeyError, TimeoutError, OSError) as exc:
                    decision = "invalid"
                    issue = type(exc).__name__
                    reason = None
                    citations = []
                else:
                    issue = None
                    reason = verdict["reason"]
                    citations = verdict["evidence_ids"]
                elapsed = perf_counter() - started
                tally[decision] += 1
                if decision == "propose_af_review" and not alerted:
                    pending = edge + WINDOW_SECONDS * max(1, ceil(elapsed / WINDOW_SECONDS))
                write_trace({"type": "judge", "release_offset_seconds": edge, "decision": decision,
                             "elapsed_seconds": elapsed, "issue": issue, "reason": reason,
                             "cited_evidence_ids": citations,
                             "support": [
                                 {"id": item["id"], "window_id": source.get("window_id"),
                                  "rhythm_observation_id": source.get("rhythm_observation_id")}
                                 for item, source in zip(support, previous)
                             ]})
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
    mode = getattr(args, "judge_mode", "legacy")
    if mode not in JUDGE_MODES:
        raise ValueError("invalid Judge mode")
    live = mode in ("legacy", "evidence")
    if live and args.endpoint is None:
        raise ValueError("an endpoint is required for a live Judge")
    endpoint = JudgeEndpoint.load(args.endpoint) if live else None
    client = ChatCompletionClient(endpoint) if live else None
    rich = mode in ("evidence", "conflict-rule")
    if mode == "conflict-rule" and args.screening != "fusion":
        raise ValueError("the conflict rule requires two screening branches")

    def review(support):
        if client is None:
            return deterministic_review(support, conflict_rule=mode == "conflict-rule")
        return client.complete_json(EVIDENCE_PROMPT if rich else PROMPT, {"support": support},
                                    schema_name="af_alert_decision", schema=SCHEMA)

    before, after, attempts, first_alerts = Counter(), Counter(), Counter(), Counter()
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
            detections = released_detections(rows(timing), report["producer"])
            evidence = committed_evidence(
                folder / "replay.sqlite3", {window: sample for window, (_, sample) in detections.items()},
                observations={window: oid for window, (oid, _) in detections.items()} if rich else None,
            )
            off_episodes, on_episodes = [], []
            metrics_off = score_alert_windows(windows, episode_alerts=off_episodes)
            if metrics_off["counts"] != source["counts"]:
                raise ValueError(f"baseline scoring differs from the frozen report: {folder}")
            rec = report["record_id"]

            def write(row):
                trace.write(encode({"record": rec, **row}) + "\n")
                trace.flush()

            enabled, calls = replay(windows, evidence, review, max_calls=args.max_calls, write_trace=write)
            metrics_on = score_alert_windows(enabled, episode_alerts=on_episodes)
            first_counts, first_pairs = paired_first_alerts(off_episodes, on_episodes)
            first_alerts.update(first_counts)
            before.update(metrics_off["counts"])
            after.update(metrics_on["counts"])
            attempts.update(calls)
            details.append({"record": rec, "sample_start": report["sample_start"], "sample_end": report["sample_end"],
                            "source_log_sha256": source["window_log_sha256"], "judge": dict(calls),
                            "off": metrics_off, "on": metrics_on, "first_alerts": first_pairs})
            print(encode({"record": rec, "judge": dict(calls)}), flush=True)
    result = {
        "protocol": "af-judge-additive-replay-3", "screening": args.screening, "frozen_config": identity,
        "alert_scoring": PROTOCOL, "runtime_scope": "offline_research_replay",
        "judge_mode": mode, "model": endpoint.model if endpoint else None,
        "model_version": endpoint.model_version if endpoint else None, "judge": dict(attempts),
        "max_calls_per_record": args.max_calls, "records": details, "off": alert_rates(before), "on": alert_rates(after),
        "first_alert_changes": dict(first_alerts),
    }
    if not attempts["calls"] or not (attempts["defer"] or attempts["propose_af_review"]):
        result["status"] = "no_valid_live_judge_comparison" if live else "no_valid_judge_comparison"
    else:
        result["status"] = "complete"
    (args.output / "report.json").write_text(encode(result) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="append", required=True, type=Path)
    parser.add_argument("--endpoint", type=Path)
    parser.add_argument("--judge-mode", choices=JUDGE_MODES, default="legacy")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--screening", choices=("fusion", "ecgfounder"), default="fusion")
    parser.add_argument("--max-calls", type=int)
    args = parser.parse_args()
    if args.max_calls is not None and args.max_calls < 1:
        parser.error("--max-calls must be positive")
    if args.judge_mode in ("legacy", "evidence") and args.endpoint is None:
        parser.error("--endpoint is required for live Judge modes")
    if run(args)["status"] != "complete":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
