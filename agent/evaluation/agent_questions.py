"""Evaluate scoped ECG Agent questions against a frozen SQLite snapshot."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from hashlib import sha256 as sha256_bytes
import json
from math import isfinite
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic

from agent.data.assets import sha256
from agent.reactive.ask import MODES, ModelRouter, ask
from agent.repositories.sqlite_state_repository import StateStore
from agent.reviews.judge_endpoint import ChatCompletionClient, JudgeEndpoint
from agent.schema import encode


SCHEMA_VERSION = "ecg-agent-qa-1"
SPLITS = ("train", "validation", "test")
EVALUATION_MODES = (*MODES, "no-tools")
_HOST_ARGUMENTS = {
    "until", "available_by", "since", "reference_since", "reference_until", "window_id",
    "alert_id", "alert_version", "guideline_as_of", "guideline_context",
    "reference_available_by",
}
_MISSING = object()


def _field(report, path):
    value = report
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("expected a JSON pointer")
    for part in path[1:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and key.isascii() and key.isdecimal() and int(key) < len(value):
            value = value[int(key)]
        else:
            return _MISSING
    return value


def _matches(value, expected, tolerance):
    if tolerance is not None:
        if (type(tolerance) not in (int, float) or not isfinite(tolerance) or tolerance < 0
                or type(expected) not in (int, float) or not isfinite(expected)):
            raise ValueError("invalid numeric expectation or absolute tolerance")
        return type(value) in (int, float) and abs(value - expected) <= tolerance
    return value is not _MISSING and encode(value) == encode(expected)


def _cases(protocol, split):
    if protocol["schema_version"] != SCHEMA_VERSION or split not in SPLITS:
        raise ValueError("invalid question protocol or split")
    seen_ids = set()
    assignments = {}
    for case in protocol["cases"]:
        identity, patient, group = (case[key] for key in ("case_id", "patient", "question_group"))
        if (case["split"] not in SPLITS or identity in seen_ids
                or any(not isinstance(value, str) or not value.strip() for value in (identity, patient, group))):
            raise ValueError("invalid question identity or split")
        seen_ids.add(identity)
        for key in (("patient", patient), ("question_group", group)):
            if assignments.setdefault(key, case["split"]) != case["split"]:
                raise ValueError("patient or question group spans evaluation splits")
        if not case["facts"] or not {"until", "available_by"} <= case["parameters"].keys() <= _HOST_ARGUMENTS:
            raise ValueError("each case requires expected facts and explicit temporal scope")
    cases = [case for case in protocol["cases"] if case["split"] == split]
    if not cases:
        raise ValueError("evaluation split has no cases")
    return cases


def _score(store, case, report):
    failures = []
    for name in ("intent", "status"):
        if report[name] != case[name]:
            failures.append(name)
    for check in case["facts"]:
        if not _matches(_field(report, check["path"]), check["value"], check.get("absolute_tolerance")):
            failures.append(f"fact:{check['path']}")
    for expected in case.get("required_evidence", ()):
        if not expected or not any(all(key in ref and ref[key] == value for key, value in expected.items())
                                   for ref in report["evidence"]):
            failures.append("required_evidence")
    tools = []
    for run_id in report["task_runs"]:
        row = store.db.execute("SELECT body FROM runs WHERE id=? AND patient=? AND stream=?",
                               (run_id, case["patient"], case["stream"])).fetchone()
        tools.extend(step["tool"] for step in json.loads(row[0])["trace"] if step["calls"])
    if set(tools) - set(case["allowed_tools"]):
        failures.append("tool_scope")
    if set(case.get("required_tools", ())) - set(tools):
        failures.append("required_tool")
    return tools, failures


def _no_tools_control(client, question):
    started = monotonic()
    result = {"intent": "unsupported", "status": "needs_input", "facts": None, "evidence": [], "task_runs": [],
              "routing": {"source": "model_no_tools"}, "stop_reason": "no_tools_control"}
    schema = {
        "type": "object", "additionalProperties": False, "required": ["intent", "status", "facts_json"],
        "properties": {key: {"type": "string"} for key in ("intent", "status", "facts_json")},
    }
    try:
        answer = client.complete_json(
            "Answer the ECG question in plain JSON with intent, status, and facts_json. "
            "facts_json is an encoded JSON value. You have no patient records or tools. "
            "Use null in facts_json when facts cannot be established. Do not fabricate evidence.",
            {"question": question}, schema_name="ecg_no_tools_control", schema=schema,
        )
        if set(answer) != set(schema["required"]) or any(type(value) is not str for value in answer.values()):
            raise ValueError("invalid no-tools control output")
        facts = json.loads(answer["facts_json"])
        encode(facts)
        result.update(intent=answer["intent"], status=answer["status"], facts=facts)
    except (ValueError, TypeError, TimeoutError, OSError, RuntimeError) as exc:
        result.update(stop_reason="model_control_failed")
        result["routing"]["issue"] = type(exc).__name__
    result["routing"]["endpoint"] = client.metadata
    return result, monotonic() - started


def evaluate_questions(snapshot, protocol, *, split, modes=("template",), repetitions=1, router=None, scratch_dir=None,
                       control_client=None):
    snapshot = Path(snapshot).resolve(strict=True)
    if type(repetitions) is not int or repetitions < 1 or not modes or len(modes) != len(set(modes)):
        raise ValueError("provide unique evaluation modes and at least one repetition")
    if (set(modes) - set(EVALUATION_MODES) or {"routed", "bounded"}.intersection(modes) and router is None
            or "no-tools" in modes and control_client is None):
        raise ValueError("model evaluation requires the matching explicit endpoint adapter")
    cases = _cases(protocol, split)
    expected = protocol["snapshot_sha256"]
    if any(Path(str(snapshot) + suffix).exists() for suffix in ("-wal", "-journal")) or sha256(snapshot) != expected:
        raise ValueError("evaluation requires the exact standalone frozen snapshot")
    traces = []
    with TemporaryDirectory(prefix="ecg-agent-qa-", dir=scratch_dir) as temporary:
        copy = Path(temporary) / "snapshot.sqlite3"
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
            with closing(sqlite3.connect(copy)) as destination:
                source.backup(destination)
        if sha256(snapshot) != expected:
            raise ValueError("evaluation snapshot changed while loading")
        with StateStore(copy) as store:
            for mode in modes:
                for case in cases:
                    params = dict(case["parameters"])
                    if "guideline_as_of" in params:
                        params["guideline_as_of"] = date.fromisoformat(params["guideline_as_of"])
                    for index in range(repetitions):
                        before = store.db.total_changes
                        if mode == "no-tools":
                            report, elapsed = _no_tools_control(control_client, case["question"])
                            expected_writes = 0
                        else:
                            started = monotonic()
                            report = ask(store, (case["patient"], case["stream"]), case["question"],
                                         mode=mode, router=router, **params)
                            elapsed = monotonic() - started
                            expected_writes = 1 + len(report["task_runs"])
                        tools, failures = _score(store, case, report)
                        if report["stop_reason"] == "model_control_failed":
                            failures.append("model_control_failed")
                        if store.db.total_changes - before != expected_writes:
                            failures.append("unexpected_storage_write")
                        traces.append({
                            "case_id": case["case_id"], "mode": mode, "attempt": index + 1,
                            "intent": report["intent"], "status": report["status"], "routing": report["routing"],
                            "stop_reason": report["stop_reason"], "tools": tools, "failures": failures,
                            "elapsed_seconds": elapsed, "evidence_count": len(report["evidence"]),
                        })
    metrics = {}
    for mode in modes:
        grouped = defaultdict(list)
        failures = Counter()
        rows = [item for item in traces if item["mode"] == mode]
        for item in rows:
            grouped[item["case_id"]].append(not item["failures"])
            failures.update(item["failures"])
        ordered = sorted(item["elapsed_seconds"] for item in rows)
        metrics[mode] = {
            "questions": len(grouped), "attempts": len(rows),
            "intent_accuracy": sum("intent" not in item["failures"] for item in rows) / len(rows),
            "fact_pass_rate": sum(not any(failure.startswith("fact:") for failure in item["failures"])
                                  for item in rows) / len(rows),
            "attempt_pass_rate": sum(sum(passes) for passes in grouped.values()) / len(rows),
            "all_repetitions_pass_rate": sum(all(passes) for passes in grouped.values()) / len(grouped),
            "failure_counts": dict(failures),
            "p50_seconds": ordered[round(0.50 * (len(ordered) - 1))],
            "p95_seconds": ordered[round(0.95 * (len(ordered) - 1))],
        }
    return metrics, traces


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--split", choices=SPLITS, required=True)
    parser.add_argument("--mode", choices=EVALUATION_MODES, action="append")
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--endpoint-profile", type=Path)
    parser.add_argument("--scratch-dir", type=Path, help="directory for the temporary writable snapshot copy")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        raw = args.protocol.read_bytes()
        protocol = json.loads(raw.decode("utf-8-sig"))
        client = ChatCompletionClient(JudgeEndpoint.load(args.endpoint_profile)) if args.endpoint_profile else None
        modes = args.mode or ["template"]
        metrics, traces = evaluate_questions(
            args.snapshot, protocol, split=args.split, modes=modes, repetitions=args.repetitions,
            router=ModelRouter(client) if client else None, scratch_dir=args.scratch_dir, control_client=client,
        )
        args.output_dir.mkdir(parents=True)
        outputs = {
            "manifest.json": encode({"schema_version": SCHEMA_VERSION, "snapshot_sha256": protocol["snapshot_sha256"],
                                     "protocol_sha256": sha256_bytes(raw).hexdigest(), "split": args.split, "modes": modes,
                                     "repetitions": args.repetitions, "endpoint_profile_id": client.profile_id if client else None}),
            "metrics.json": encode(metrics),
            "traces.jsonl": "\n".join(map(encode, traces)),
            "failures.jsonl": "\n".join(encode(item) for item in traces if item["failures"]),
            "summary.md": "\n".join(["# ECG Agent question evaluation", "", *(
                f"- {mode} · {stats['attempt_pass_rate']:.1%} attempt pass rate across {stats['attempts']} attempts"
                for mode, stats in metrics.items()
            )]),
        }
        for name, content in outputs.items():
            with (args.output_dir / name).open("x", encoding="utf-8", newline="\n") as file:
                file.write(content + "\n" if content else "")
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
