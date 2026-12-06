"""Compose an offline rehabilitation addendum to a committed AF evidence run."""

from datetime import date
import json
from math import isfinite

from agent.core.contracts import Task
from agent.core.verifier import verify
from agent.guidelines import GuidelineIndex
from agent.guidelines.index import FIELDS
from agent.repositories.af_repository import AFRepository
from agent.repositories.event_repository import EventRepository
from agent.repositories.rehab_context_repository import RehabContextRepository
from agent.repositories.task_repository import TaskRepository
from agent.schema import now, stable_id, timestamp
from agent.tools.ecg_window import get_ecg_window_analysis


OBSERVATION_UNITS = {
    "workload": "W", "borg_rpe": "Borg 6-20", "symptoms": "list",
    "systolic_bp": "mmHg", "diastolic_bp": "mmHg", "spo2": "%",
}
AF_INTENTS = {"review_af_episode", "review_reopened_af_episode", "reconcile_retracted_af_episode"}
REPORT_VERSIONS = ("hf-rehab-review-1", "hf-rehab-review-2")


def _identifier(record, field):
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"rehab context requires {field}")
    return value


def _time(record, field):
    return timestamp(_identifier(record, field))


def _evidence(record):
    if not isinstance(record, dict):
        raise ValueError("rehab evidence rows must be objects")
    _identifier(record, "id")
    _identifier(record, "source")
    _identifier(record, "version")
    return record | {"available_at": _time(record, "available_at")}


def _rows(document, key):
    rows = document.get(key, [])
    if not isinstance(rows, list):
        raise ValueError(f"{key} requires a list")
    return [_evidence(row) for row in rows]


def _observation_rows(document):
    for row in _rows(document, "observations"):
        kind = _identifier(row, "kind")
        if kind not in OBSERVATION_UNITS or row.get("unit") != OBSERVATION_UNITS[kind]:
            raise ValueError("unsupported observation kind or unit")
        if row.get("quality") not in ("usable", "unusable", "unknown"):
            raise ValueError("invalid observation quality")
        observed = _time(row, "observed_at")
        if row["available_at"] < observed:
            raise ValueError("observation availability precedes measurement")
        value = row.get("value")
        if row["quality"] == "usable":
            if kind == "symptoms":
                if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
                    raise ValueError("symptom observations require a list of symptoms")
            elif (type(value) not in (int, float) or not isfinite(value) or value < 0
                  or kind == "borg_rpe" and not 6 <= value <= 20 or kind == "spo2" and value > 100):
                raise ValueError("invalid rehabilitation measurement")
        yield row | {"observed_at": observed, "value": value if row["quality"] == "usable" else None}


def _measurements(observations, phase, event_cutoff, knowledge_cutoff):
    readings = {}
    order = {}
    for row in observations:
        kind, observed = row["kind"], row["observed_at"]
        if (phase is None or not phase["start"] <= observed < phase["end"]
                or observed > event_cutoff or row["available_at"] > knowledge_cutoff):
            continue
        rank = (observed, row["available_at"], row["id"], row["version"])
        if kind not in order or rank > order[kind]:
            order[kind] = rank
            readings[kind] = row
    return readings


def _validate_context(document, scope):
    if not isinstance(document, dict) or (document.get("patient"), document.get("stream")) != scope:
        raise ValueError("rehab session does not match the review scope")
    session_id = _identifier(document, "session_id")
    version = _identifier(document, "version")
    domain = _identifier(document, "time_domain_id")
    scenario = document.get("scenario")
    if scenario not in FIELDS["scenario"]:
        raise ValueError("invalid rehabilitation scenario")
    population = document.get("population")
    if population is not None and population not in FIELDS["population"]:
        raise ValueError("invalid rehabilitation population")

    phases = []
    for row in _rows(document, "phases"):
        start, end = _time(row, "start"), _time(row, "end")
        if end <= start or row.get("phase") not in FIELDS["phase"]:
            raise ValueError("invalid rehabilitation phase")
        phases.append(row | {"start": start, "end": end})

    history = document.get("af_history")
    if history is not None:
        history = _evidence(history)
        _time(history, "effective_from")
        if history.get("status") not in (*FIELDS["af_status"], "unknown"):
            raise ValueError("invalid AF history status")
    prescriptions = []
    for row in _rows(document, "prescriptions"):
        start, end = _time(row, "effective_from"), _time(row, "effective_until")
        ceiling = row.get("max_heart_rate_bpm")
        if (end <= start or row.get("phase") not in FIELDS["phase"] or
                ceiling is not None and (type(ceiling) not in (int, float) or not isfinite(ceiling) or ceiling <= 0)):
            raise ValueError("invalid rehabilitation prescription")
        prescriptions.append(row | {"effective_from": start, "effective_until": end})
    return {
        "session_id": session_id, "session_version": version, "time_domain_id": domain, "scenario": scenario,
        "population": population, "phases": phases, "af_history": history, "prescriptions": prescriptions,
        "observations": list(_observation_rows(document)),
    }


def _context(document, scope, episode, event_cutoff, knowledge_cutoff):
    validated = _validate_context(document, scope)
    if validated["time_domain_id"] != episode["time_domain_id"]:
        raise ValueError("rehab session and review have different time domains")
    origin = episode["event_time_start"]
    phases = [row for row in validated.pop("phases")
              if row["available_at"] <= knowledge_cutoff and row["start"] <= origin < row["end"]]
    if len(phases) > 1:
        raise ValueError("rehab phases overlap at the event origin")
    phase = phases[0] if phases else None
    history = validated["af_history"]
    if history and (history["available_at"] > knowledge_cutoff or _time(history, "effective_from") > origin):
        history = None
    prescriptions = [
        row for row in validated.pop("prescriptions") if phase and row["phase"] == phase["phase"]
        and row["effective_from"] <= origin < row["effective_until"] and row["available_at"] <= knowledge_cutoff
    ]
    if len(prescriptions) > 1:
        raise ValueError("multiple available prescriptions apply to the event")
    return validated | {
        "phase": phase, "af_history": history,
        "prescription": prescriptions[0] if prescriptions else None,
        "observations": _measurements(validated["observations"], phase, event_cutoff, knowledge_cutoff),
    }


def _prescription_comparison(context, window):
    phase, prescription = context["phase"], context["prescription"]
    upper = prescription.get("max_heart_rate_bpm") if prescription else None
    if not window or upper is None or not phase or window["measurement"]["quality"] != "usable":
        return {"status": "not_assessed"}
    start, end = window["source"]["start"], window["source"]["end"]
    if (start < max(phase["start"], prescription["effective_from"])
            or end > min(phase["end"], prescription["effective_until"])):
        return {"status": "window_crosses_context_boundary"}
    return {
        "status": "compared", "above_recorded_ceiling": window["measurement"]["heart_rate_bpm"] > upper,
        "prescription_id": prescription["id"], "prescription_version": prescription["version"],
        "measurement_observation_id": window["measurement"]["observation_id"],
        "window_id": window["window_id"],
    }


def _verified_window(store, scope, window_id, until, cutoff, time_domain):
    task = Task(*scope, "ecg-window-analysis", until, available_by=cutoff, window_id=window_id)
    result = get_ecg_window_analysis(store, task)
    issues, evidence = verify(store, task, "get_ecg_window_analysis", result)
    if not issues and result.data["source"]["time_basis"] != time_domain:
        issues = ["window_time_domain_mismatch"]
    return (None, [], issues) if issues else (result.data, evidence, [])


def _representative_windows(store, scope, episode, anchor, until, cutoff, anchor_view):
    payload = episode["payload"]
    termination = payload.get("termination_assessment", {})
    termination_ids = set(termination.get("assessment_ids", ()))
    assessments = AFRepository(store).pinned_assessments(
        scope, set(payload.get("assessment_ids", ())) | termination_ids, until, cutoff,
    )
    views = {anchor: anchor_view}

    def read(window_id):
        return views.get(window_id) or _verified_window(
            store, scope, window_id, until, cutoff, episode["time_domain_id"],
        )

    def supporting(assessment):
        window_id = assessment["window_id"]
        view = read(window_id)
        window = view[0]
        if not window:
            return False
        if not set(assessment["observation_ids"]) <= {row["observation_id"] for row in window["rhythm"]}:
            return False
        views[window_id] = view
        return True

    # Member windows are pinned to the episode. A conflict in another producer may
    # be visible at the same cutoff even when it played no role in that decision.
    members = episode["source_window_refs"]
    member_ids = set(members)
    positive = next((row for row in assessments if row["window_id"] in member_ids
                     and row["status"] == "candidate" and supporting(row)), None)
    conflict = stale = None
    for window_id in members:
        view = read(window_id)
        window = view[0]
        if not window:
            continue
        if window["branch_disagreement"]:
            conflict = window_id
            views[window_id] = view
            break
        if stale is None and any(row.get("uses_current_measurement") is False for row in window["rhythm"]):
            stale = window_id
            views[window_id] = view
    closed = episode["status"] == "closed" and termination.get("status") == "satisfied"
    negative = next((row for row in reversed(assessments) if row["assessment_id"] in termination_ids
                     and row["status"] == "not_candidate" and supporting(row)), None) if closed else None

    selected = {}
    omissions = {}
    for role, window_id, assessment, issue in (
        ("anchor", anchor if anchor_view[0] else None, None, anchor_view[2]),
        ("first_positive", positive["window_id"] if positive else None, positive, ["pinned_positive_unavailable"]),
        ("disagreement", conflict or stale, None, ["no_verified_disagreement_or_stale_measurement"]),
        ("termination", negative["window_id"] if negative else None, negative,
         ["pinned_termination_unavailable" if closed else "episode_not_closed_by_verified_recovery"]),
    ):
        if window_id is None:
            omissions[role] = issue
            continue
        window, evidence, _ = views[window_id]
        entry = selected.setdefault(window_id, {"roles": [], "analysis": window, "evidence": evidence, "assessments": {}})
        entry["roles"].append(role)
        if assessment:
            entry["assessments"][role] = {key: assessment[key] for key in (
                "assessment_id", "available_at", "observation_ids", "status",
            )}
    return list(selected.values()), omissions


def compose_rehab_review(store, scope, task_id, document=None, *, guideline_as_of, available_by=None, index=None,
                         schema_version=REPORT_VERSIONS[0], session_id=None):
    """Read committed patient evidence and return a deterministic report for internal review."""
    if type(guideline_as_of) is not date:
        raise ValueError("guideline_as_of must be a date")
    if schema_version not in REPORT_VERSIONS:
        raise ValueError("unsupported rehabilitation report version")
    if (document is None) == (session_id is None):
        raise ValueError("provide one rehabilitation documentation source")
    evidence = TaskRepository(store).evidence_run(scope, task_id)
    if evidence is None:
        raise ValueError("review task and committed run are unavailable in this scope")
    _, pinned, run = evidence
    episode = run["result"]
    if (pinned["intent"] not in AF_INTENTS or run["status"] != "evidence_available"
            or not isinstance(episode, dict) or episode.get("event_type") != "atrial_fibrillation"
            or (episode["event_id"], episode["event_version"]) != (pinned["event_id"], pinned["event_version"])):
        raise ValueError("rehab review requires a verified pinned AF episode")
    original_cutoff = run["knowledge_cutoff"]
    context_cutoff = timestamp(available_by) if available_by else original_cutoff
    if not original_cutoff <= context_cutoff <= now():
        raise ValueError("context cutoff must be between the committed run cutoff and now")
    if session_id is not None:
        _identifier({"session_id": session_id}, "session_id")
        document = RehabContextRepository(store).as_of(scope, session_id, context_cutoff)
        if document is None:
            raise ValueError("no registered rehabilitation context was available at the requested cutoff")
    context = _context(document, scope, episode, pinned["until"], context_cutoff)
    anchor = episode["payload"].get("anchor_window_id")
    members = episode["source_window_refs"]
    if anchor not in members:
        anchor = members[-1]
    anchor_view = _verified_window(store, scope, anchor, pinned["until"], original_cutoff, episode["time_domain_id"])
    window, window_evidence, issues = anchor_view
    representatives = None
    if schema_version == REPORT_VERSIONS[1]:
        representatives, omissions = _representative_windows(
            store, scope, episode, anchor, pinned["until"], original_cutoff, anchor_view,
        )
    analyses = ([entry["analysis"] for entry in representatives] if representatives is not None
                else [window] if window else [])

    history, phase = context["af_history"], context["phase"]
    try:
        guidelines = (index if index is not None else GuidelineIndex.load()).lookup(
            as_of=guideline_as_of, event_type="af_suspected",
            scenario=context["scenario"], population=context["population"],
            phase=phase["phase"] if phase else None, af_status=history["status"] if history else None,
        )
    except (OSError, ValueError, TypeError) as exc:
        guidelines = {"status": "unavailable", "as_of": guideline_as_of.isoformat(),
                      "issue": type(exc).__name__, "references": []}
    missing = [key for key in ("phase", "af_history", "prescription") if context[key] is None]
    missing.extend(key for key in ("symptoms", "systolic_bp", "diastolic_bp", "spo2")
                   if context["observations"].get(key, {}).get("quality") != "usable")
    if not any(context["observations"].get(key, {}).get("quality") == "usable" for key in ("workload", "borg_rpe")):
        missing.append("exercise_intensity")
    if not analyses:
        missing.append("verified_ecg_window")
    if history and history["status"] == "unknown":
        missing.append("af_history")

    report = {
        "schema_version": schema_version,
        "task_id": task_id, "run_id": run["run_id"], "patient": scope[0], "stream": scope[1],
        "event": {key: episode[key] for key in ("event_id", "event_version", "event_type", "status",
                                                "event_time_start", "event_time_end", "source_window_refs")},
        "event_time_cutoff": pinned["until"], "ecg_knowledge_cutoff": original_cutoff,
        "context_knowledge_cutoff": context_cutoff, "context": context,
        "window_analysis": window, "window_evidence": window_evidence, "window_issues": issues,
        "missing_or_unusable_context": missing, "guideline_lookup": guidelines,
        "prescription_comparison": _prescription_comparison(context, window),
        "review_questions": {
            "verify_af_episode_and_strip": True,
            "resolve_branch_disagreement": any(item["branch_disagreement"] for item in analyses),
            "check_current_measurement": any(
                item.get("uses_current_measurement") is False for analysis in analyses for item in analysis["rhythm"]
            ),
            "complete_missing_context": bool(missing),
        },
        "human_review_required": True,
    }
    if representatives is not None:
        report.update(evidence_windows=representatives, window_role_omissions=omissions,
                      window_selection_version="af-representative-windows-1")
    return {"report_id": stable_id(report), **report}


def read_rehab_context(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def register_rehab_context(store, scope, document):
    validated = _validate_context(document, scope)
    with store.transaction(write=True):
        bound_domain = EventRepository(store).time_domain(scope)
        if bound_domain is not None and bound_domain != validated["time_domain_id"]:
            raise ValueError("rehab session and monitoring stream have different time domains")
        return RehabContextRepository(store).add(scope, validated["session_id"], validated["session_version"], document)
