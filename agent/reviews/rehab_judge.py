"""Validate shadow Judge findings against a sealed rehabilitation review report."""

from agent.schema import stable_id
from .rehab import REPORT_VERSIONS


PROMPT_VERSION = "hf-rehab-judge-1"
REPRESENTATIVE_WINDOW_PROMPT_VERSION = "hf-rehab-judge-2.1"
FINDING_TYPES = frozenset({
    "context_missing", "evidence_conflict", "check_measurement", "check_guideline_scope",
})


def _allowed_references(report):
    event = report["event"]
    patient_ids = {event["event_id"]}
    bundle = [*report["window_evidence"]]
    for entry in report.get("evidence_windows", ()):
        bundle.extend(entry["evidence"])
    for item in bundle:
        patient_ids.update(item[key] for key in ("window_id", "observation_id") if item.get(key))
    context = report["context"]
    patient_ids.update(item["id"] for item in context["observations"].values())
    patient_ids.update(context[key]["id"] for key in ("phase", "prescription", "af_history") if context[key])
    guidelines = report["guideline_lookup"]
    clauses = {row["clause_id"] for row in guidelines["references"]}
    clauses.update(row["clause_id"] for pair in guidelines.get("conflicts", []) for row in pair)
    return patient_ids, clauses


def _refs(finding, key, allowed):
    values = finding[key]
    if not isinstance(values, list) or any(type(value) is not str or value not in allowed for value in values):
        raise ValueError(f"unverified {key}")
    if len(values) != len(set(values)):
        raise ValueError(f"duplicate {key}")
    return values


def _validate_findings(response, report_id, patient_ids, clauses):
    if (not isinstance(response, dict) or set(response) != {"report_id", "findings"}
            or response["report_id"] != report_id):
        raise ValueError("Judge response must reference the supplied report")
    findings = response["findings"]
    if not isinstance(findings, list) or len(findings) > 10:
        raise ValueError("Judge response must contain at most ten findings")
    required = {"kind", "question", "patient_evidence_ids", "guideline_clause_ids"}
    for item in findings:
        if (not isinstance(item, dict) or set(item) != required or type(item["kind"]) is not str
                or item["kind"] not in FINDING_TYPES):
            raise ValueError("invalid Judge finding")
        question = item["question"]
        if not isinstance(question, str) or not question.strip() or len(question) > 300:
            raise ValueError("Judge finding requires a concise review question")
        if not _refs(item, "patient_evidence_ids", patient_ids):
            raise ValueError("Judge finding requires patient evidence")
        cites = _refs(item, "guideline_clause_ids", clauses)
        if item["kind"] == "check_guideline_scope" and not cites:
            raise ValueError("guideline finding requires a clause citation")
    return findings


def validate_rehab_report(report):
    if not isinstance(report, dict) or report.get("schema_version") not in REPORT_VERSIONS:
        raise ValueError("expected a rehabilitation review report")
    report_id = report.get("report_id")
    if report_id != stable_id({key: value for key, value in report.items() if key != "report_id"}):
        raise ValueError("review report identity does not match its contents")
    if report["schema_version"] == REPORT_VERSIONS[1]:
        entries = report.get("evidence_windows")
        if not isinstance(entries, list) or len(entries) > 4:
            raise ValueError("invalid representative window bundle")
        roles, windows = set(), set()
        valid_roles = {"anchor", "first_positive", "disagreement", "termination"}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("invalid representative window entry")
            analysis, evidence, assigned = (entry.get(key) for key in ("analysis", "evidence", "roles"))
            window_id = analysis.get("window_id") if isinstance(analysis, dict) else None
            if (not isinstance(window_id, str) or window_id in windows or not isinstance(evidence, list)
                    or not evidence or not isinstance(assigned, list) or not assigned
                    or any(type(role) is not str or role not in valid_roles for role in assigned)
                    or len(assigned) != len(set(assigned)) or roles.intersection(assigned)
                    or any(not isinstance(reference, dict) or reference.get("window_id") != window_id
                           for reference in evidence)):
                raise ValueError("invalid representative window references")
            source = analysis.get("source")
            cutoff, until = report["ecg_knowledge_cutoff"], report["event_time_cutoff"]
            if (not isinstance(source, dict)
                    or (source.get("patient_id"), source.get("stream_id")) != (report["patient"], report["stream"])
                    or source.get("time_basis") != report["context"]["time_domain_id"]
                    or not isinstance(source.get("end"), str) or source["end"] > until
                    or any(not isinstance(ref.get("available_at", ref.get("processed_at")), str)
                           or ref.get("available_at", ref.get("processed_at")) > cutoff for ref in evidence)):
                raise ValueError("representative window exceeds report scope or time cutoff")
            roles.update(assigned)
            windows.add(window_id)
    return report_id


def prompt_version(report):
    return REPRESENTATIVE_WINDOW_PROMPT_VERSION if report["schema_version"] == REPORT_VERSIONS[1] else PROMPT_VERSION


def run_rehab_judge(report, reviewer, *, model_id, model_version):
    """Run a supplied reviewer outside storage transactions and retain the template on failure."""
    report_id = validate_rehab_report(report)
    if any(not isinstance(value, str) or not value.strip() for value in (model_id, model_version)):
        raise ValueError("Judge model identity and version are required")
    patient_ids, clauses = _allowed_references(report)
    version = prompt_version(report)
    request = {
        "prompt_version": version, "report_id": report_id,
        "task": "Ask evidence-linked questions for human review. Use only supplied evidence and no clinical actions.",
        "finding_types": sorted(FINDING_TYPES),
        "allowed_patient_evidence_ids": sorted(patient_ids), "allowed_guideline_clause_ids": sorted(clauses),
        "review": report,
    }
    findings = []
    try:
        response = reviewer(request)
    except (TimeoutError, OSError, RuntimeError, ValueError, TypeError) as exc:
        status, issue = "template_retained", type(exc).__name__
    else:
        try:
            findings = _validate_findings(response, report_id, patient_ids, clauses)
        except ValueError as exc:
            status, issue = "template_retained", str(exc)
        else:
            status, issue = "shadow_review", None
    result = {
        "source_report_id": report_id, "model_id": model_id, "model_version": model_version,
        "prompt_version": version, "status": status, "issue": issue,
        "findings": findings, "human_review_required": True,
    }
    return {"judge_run_id": stable_id(result), **result}
