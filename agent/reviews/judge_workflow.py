"""Gate and optionally reuse completed rehabilitation shadow Judge runs."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from agent.schema import encode, stable_id
from .judge_endpoint import ChatCompletionReviewer
from .rehab_judge import prompt_version, run_rehab_judge, validate_rehab_report


GATE_VERSION = "hf-rehab-gate-1"
GATE_MODES = ("manual", "targeted")
REVIEWABLE_EVENTS = {"active", "closed", "interrupted", "censored"}


def judge_gate(report, mode):
    if mode not in GATE_MODES:
        raise ValueError("invalid Judge gate mode")
    event = report.get("event")
    if (not isinstance(event, dict) or event.get("event_type") != "atrial_fibrillation"
            or event.get("status") not in REVIEWABLE_EVENTS):
        return {"invoke": False, "reasons": ["event_outside_review_scope"]}

    if mode == "manual":
        return {"invoke": True, "reasons": ["explicit_request"]}

    if "evidence_windows" in report:
        windows = [entry["analysis"] for entry in report["evidence_windows"]]
    else:
        window = report.get("window_analysis")
        windows = [window] if window and report.get("window_evidence") else []
    if not windows:
        return {"invoke": False, "reasons": ["verified_ecg_window_unavailable"]}

    conditions = {
        "rhythm_evidence_conflict": any(window["branch_disagreement"] is True for window in windows),
        "stale_rhythm_measurement": any(
            item.get("uses_current_measurement") is False for window in windows for item in window["rhythm"]
        ),
        "above_recorded_prescription_ceiling": (
            report["prescription_comparison"].get("above_recorded_ceiling") is True
        ),
        "missing_or_unusable_context": bool(report["missing_or_unusable_context"]),
        "guideline_sources_conflict": report["guideline_lookup"]["status"] == "source_conflict",
        "guideline_context_missing": report["guideline_lookup"]["status"] == "context_missing",
    }
    reasons = [reason for reason, applicable in conditions.items() if applicable]
    return {"invoke": bool(reasons), "reasons": reasons or ["no_targeted_review_condition"]}


def _cached_run(path, report, endpoint, request_key, profile_id):
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(cached, dict) or cached.get("request_key") != request_key:
            return None
        metadata = cached.get("endpoint")
        if not isinstance(metadata, dict) or metadata.get("endpoint_profile_id") != profile_id:
            return None
        result = run_rehab_judge(
            report, lambda _: {"report_id": cached.get("source_report_id"), "findings": cached.get("findings")},
            model_id=endpoint.model, model_version=endpoint.model_version,
        )
        if (result["status"] == "shadow_review"
                and all(cached.get(key) == value for key, value in result.items())):
            return cached
    except (OSError, ValueError, TypeError):
        return None
    return None


def _store_result(path, result):
    file = NamedTemporaryFile(dir=path.parent, prefix=".judge-", suffix=".tmp",
                              delete=False, mode="w", encoding="utf-8", newline="\n")
    pending = Path(file.name)
    try:
        with file:
            file.write(encode(result) + "\n")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def execute_rehab_judge(report, endpoint, *, mode="manual", cache_dir=None, reviewer=None):
    """Run one explicit shadow review with a versioned gate and optional local result reuse."""
    report_id = validate_rehab_report(report)
    version = prompt_version(report)
    gate_version = "hf-rehab-gate-2" if "evidence_windows" in report else GATE_VERSION
    gate = judge_gate(report, mode) | {"mode": mode, "version": gate_version}
    reviewer = ChatCompletionReviewer(endpoint) if reviewer is None else reviewer
    profile_id = reviewer.metadata["endpoint_profile_id"]
    request_key = stable_id(report_id, version, gate_version, mode, profile_id)
    identity = {
        "source_report_id": report_id, "model_id": endpoint.model, "model_version": endpoint.model_version,
        "prompt_version": version, "request_key": request_key, "gate": gate,
    }
    if not gate["invoke"]:
        result = identity | {
            "status": "skipped", "issue": None, "findings": [], "human_review_required": True,
        }
        return {"judge_run_id": stable_id(result), **result, "cache_hit": False, "model_invoked": False,
                "endpoint": {"endpoint_profile_id": profile_id, "attempts": []}}

    path = Path(cache_dir) / f"{request_key}.json" if cache_dir is not None else None
    if path is not None:
        cached = _cached_run(path, report, endpoint, request_key, profile_id)
        if cached is not None:
            return cached | identity | {"cache_hit": True, "model_invoked": False}

    result = run_rehab_judge(report, reviewer, model_id=endpoint.model, model_version=endpoint.model_version)
    result |= identity | {"cache_hit": False, "endpoint": reviewer.metadata,
                          "model_invoked": bool(reviewer.metadata["attempts"])}
    if path is not None and result["status"] == "shadow_review":
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _store_result(path, result)
        except OSError as exc:
            result["cache_issue"] = type(exc).__name__
    return result
