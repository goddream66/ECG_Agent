"""Compare guideline retrieval and shadow reviewers on sealed rehab reports."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from time import monotonic

from agent.reviews.judge_endpoint import JudgeEndpoint
from agent.reviews.judge_workflow import GATE_MODES, execute_rehab_judge
from agent.reviews.rehab_judge import validate_rehab_report
from agent.schema import encode, stable_id


SCHEMA_VERSION = "hf-rehab-evaluation-1"


def _template(report):
    questions = {
        "verify_af_episode_and_strip": "请核对心电条带和房颤事件的证据。",
        "resolve_branch_disagreement": "RR 与模型节律证据的分歧能否由条带核实？",
        "check_current_measurement": "节律筛查是否需要使用当前版本的测量重新核对？",
        "complete_missing_context": "能否补齐报告列出的康复会话证据？",
    }
    refs = [report["event"]["event_id"]]
    if report["window_analysis"]:
        refs.append(report["window_analysis"]["window_id"])
    return [{"question": text, "patient_evidence_ids": refs, "guideline_clause_ids": []}
            for key, text in questions.items() if report["review_questions"][key]]


def _retrieval(report, case):
    lookup = report["guideline_lookup"]
    references = lookup["references"][:case["top_k"]]
    expected = set(case["expected_applicable_clause_ids"])
    permitted = set(case["allowed_applicable_clause_ids"])
    if not expected <= permitted:
        raise ValueError("expected clauses must be within the annotated applicable set")
    returned = {row["clause_id"] for row in references}
    applicable = {row["clause_id"] for row in references if row["status"] == "applicable"}
    traceable = sum(bool(row.get("locator") and row.get("source_version") and row.get("clause_hash"))
                    for row in references)
    return {
        "expected": len(expected), "retrieved_expected": len(expected & applicable),
        "returned": len(returned), "traceable": traceable, "returned_applicable": len(applicable),
        "out_of_scope": len(applicable - permitted), "lookup_status": lookup["status"],
        "status_matches": lookup["status"] == case["expected_lookup_status"],
    }


def evaluate_reviews(cases, endpoints=(), *, gate="manual", seed=0, execute=execute_rehab_judge):
    """Score retrieval, log running behavior and prepare candidates for blinded review."""
    if not cases or gate not in GATE_MODES:
        raise ValueError("a nonempty review protocol and valid gate are required")
    endpoint_names = {name for name, _ in endpoints}
    if "template" in endpoint_names or len(endpoint_names) != len(endpoints):
        raise ValueError("endpoint condition names must be unique")
    ids = set()
    retrieval = []
    for case, report in cases:
        report_id = validate_rehab_report(report)
        case_id = case["case_id"]
        if not isinstance(case_id, str) or not case_id or case_id in ids or report_id != case["report_id"]:
            raise ValueError("missing or duplicate case ID or report binding mismatch")
        ids.add(case_id)
        if type(case["top_k"]) is not int or not 1 <= case["top_k"] <= 25:
            raise ValueError("top_k must be between 1 and 25")
        retrieval.append({"case_id": case_id, "top_k": case["top_k"], **_retrieval(report, case)})

    candidates, key, traces = [], [], []
    for case, report in cases:
        case_id = case["case_id"]
        conditions = [("template", "template", _template(report))]
        for name, endpoint in endpoints:
            started = monotonic()
            output = execute(report, endpoint, mode=gate)
            traces.append({
                "case_id": case_id, "condition": name, "status": output["status"], "elapsed_seconds": monotonic() - started,
                "issue": output["issue"], "gate": output["gate"], "model_invoked": output["model_invoked"],
                "endpoint": output["endpoint"],
            })
            questions = [{key: finding[key] for key in ("question", "patient_evidence_ids", "guideline_clause_ids")}
                         for finding in output["findings"]]
            if output["status"] != "shadow_review":
                questions = _template(report)
            conditions.append((name, output["status"], questions))
        for name, status, questions in conditions:
            candidate_id = stable_id("blinded-rehab", seed, case_id, name)
            candidates.append({"candidate_id": candidate_id, "case_id": case_id, "questions": questions})
            key.append({"candidate_id": candidate_id, "case_id": case_id, "condition": name, "status": status})
    Random(seed).shuffle(candidates)

    def rate(count, total):
        return count / total if total else None

    by_k = defaultdict(list)
    for row in retrieval:
        by_k[row["top_k"]].append(row)
    retrieval_metrics = {
        str(k): {
            "cases": len(rows), "status_accuracy": rate(sum(row["status_matches"] for row in rows), len(rows)),
            "applicable_recall": rate(sum(row["retrieved_expected"] for row in rows), sum(row["expected"] for row in rows)),
            "traceable_reference_rate": rate(sum(row["traceable"] for row in rows), sum(row["returned"] for row in rows)),
            "scope_mismatch_rate": rate(sum(row["out_of_scope"] for row in rows),
                                        sum(row["returned_applicable"] for row in rows)),
        } for k, rows in by_k.items()
    }
    conditions = defaultdict(Counter)
    for row in traces:
        conditions[row["condition"]][row["status"]] += 1
    return {"retrieval_metrics": retrieval_metrics, "retrieval": retrieval, "conditions": dict(conditions),
            "traces": traces, "candidates": candidates, "blind_key": key}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--endpoint", nargs=2, action="append", metavar=("CONDITION", "PROFILE"))
    parser.add_argument("--gate", choices=GATE_MODES, default="manual")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        raw = args.protocol.read_bytes()
        protocol = json.loads(raw.decode("utf-8-sig"))
        if protocol["schema_version"] != SCHEMA_VERSION:
            raise ValueError("unsupported review protocol")
        cases = [(case, json.loads((args.protocol.parent / case["report"]).read_text(encoding="utf-8-sig")))
                 for case in protocol["cases"]]
        endpoints = [(name, JudgeEndpoint.load(Path(path))) for name, path in args.endpoint or ()]
        result = evaluate_reviews(cases, endpoints, gate=args.gate, seed=args.seed)
        args.output_dir.mkdir(parents=True)
        outputs = {
            "manifest.json": encode({"schema_version": SCHEMA_VERSION, "protocol_sha256": sha256(raw).hexdigest(),
                                     "conditions": [name for name, _ in endpoints], "gate": args.gate, "seed": args.seed}),
            "metrics.json": encode({"retrieval": result["retrieval_metrics"], "conditions": result["conditions"]}),
            "retrieval.jsonl": "\n".join(map(encode, result["retrieval"])),
            "traces.jsonl": "\n".join(map(encode, result["traces"])),
            "blind_candidates.jsonl": "\n".join(map(encode, result["candidates"])),
            "blind_key.jsonl": "\n".join(map(encode, result["blind_key"])),
        }
        for name, content in outputs.items():
            with (args.output_dir / name).open("x", encoding="utf-8", newline="\n") as file:
                file.write(content + "\n" if content else "")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
