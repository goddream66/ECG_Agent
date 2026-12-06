from copy import deepcopy
from dataclasses import replace
from io import BytesIO
import json
from urllib.error import HTTPError

import pytest

from agent.reviews.rehab_judge import run_rehab_judge
from agent.reviews.judge_endpoint import ChatCompletionReviewer, JudgeEndpoint
from agent.reviews.judge_workflow import execute_rehab_judge
from agent.schema import stable_id


@pytest.fixture
def report():
    body = {
        "schema_version": "hf-rehab-review-1",
        "event": {"event_id": "episode", "event_type": "atrial_fibrillation", "status": "active"},
        "window_evidence": [{"window_id": "window", "observation_id": "measurement"}],
        "context": {"phase": None, "prescription": None, "af_history": None, "observations": {}},
        "guideline_lookup": {"status": "applicable", "references": [{"clause_id": "guideline-1"}]},
        "window_analysis": None, "missing_or_unusable_context": [],
        "prescription_comparison": {"status": "not_assessed"},
        "patient": "private-patient-identifier",
    }
    return {"report_id": stable_id(body), **body}


def _response(request):
    return {
        "report_id": request["report_id"],
        "findings": [{"kind": "check_guideline_scope", "question": "Does this clause apply to this session?",
                      "patient_evidence_ids": ["measurement"], "guideline_clause_ids": ["guideline-1"]}],
    }


def test_shadow_judge_binds_findings_and_model_identity(report):
    result = run_rehab_judge(report, _response, model_id="fixture", model_version="1")
    assert result["status"] == "shadow_review"
    assert result["source_report_id"] == report["report_id"]
    assert result["findings"][0]["guideline_clause_ids"] == ["guideline-1"]
    assert result["human_review_required"]


@pytest.mark.parametrize("key", ["patient_evidence_ids", "guideline_clause_ids"])
def test_shadow_judge_rejects_unverified_references(report, key):
    def unsupported(request):
        result = _response(request)
        result["findings"][0][key] = ["different"]
        return result

    result = run_rehab_judge(report, unsupported, model_id="fixture", model_version="1")
    assert result["status"] == "template_retained"
    assert result["findings"] == []
    assert key in result["issue"]


def test_shadow_judge_timeout_and_changed_input(report):
    def timeout(request):
        raise TimeoutError

    assert run_rehab_judge(report, timeout, model_id="fixture", model_version="1")["status"] == "template_retained"
    changed = deepcopy(report)
    changed["event"]["event_id"] = "different"
    with pytest.raises(ValueError, match="identity"):
        run_rehab_judge(changed, _response, model_id="fixture", model_version="1")


def test_chat_endpoint_sends_minimal_facts_and_remaps_evidence(report, monkeypatch):
    monkeypatch.setenv("JUDGE_FIXTURE_TOKEN", "fixture-token")
    monkeypatch.setattr("agent.reviews.judge_endpoint.sleep", lambda _: None)
    requests = []

    def open_request(request, timeout):
        requests.append(request)
        if len(requests) == 1:
            raise HTTPError(request.full_url, 503, "temporary", None, BytesIO())
        assert request.full_url == "http://127.0.0.1:8000/v1/chat/completions"
        assert request.get_header("Authorization") == "Bearer fixture-token"
        assert 0 < timeout <= 30
        payload = json.loads(request.data)
        assert payload["model"] == "configured-model"
        assert payload["chat_template_kwargs"] == {"enable_thinking": False}
        assert payload["response_format"]["type"] == "json_schema"
        evidence = json.loads(payload["messages"][1]["content"])
        assert "private-patient-identifier" not in str(payload)
        assert report["report_id"] not in str(payload)
        assert "measurement" not in evidence["allowed_patient_evidence_ids"]
        finding = _response(evidence)
        finding["findings"][0]["patient_evidence_ids"] = [evidence["event"]["evidence_id"]]
        return BytesIO(json.dumps({
            "model": "served-model", "usage": {"total_tokens": 19},
            "choices": [{"message": {"content": json.dumps(finding)}}],
        }).encode())

    endpoint = JudgeEndpoint("http://127.0.0.1:8000/v1", "configured-model", "1",
                             api_key_env="JUDGE_FIXTURE_TOKEN", enable_thinking=False)
    reviewer = ChatCompletionReviewer(endpoint, open_request=open_request)
    result = run_rehab_judge(report, reviewer, model_id=endpoint.model, model_version=endpoint.model_version)
    assert result["status"] == "shadow_review"
    assert result["findings"][0]["patient_evidence_ids"] == ["episode"]
    assert reviewer.metadata["attempts"][0]["http_status"] == 503
    assert reviewer.metadata["served_model"] == "served-model"
    assert reviewer.metadata["usage"] == {"total_tokens": 19}


def test_api_profile_does_not_send_vllm_options_and_rejects_truncated_output(report):
    calls = []

    def open_request(request, timeout):
        calls.append(request)
        payload = json.loads(request.data)
        assert "chat_template_kwargs" not in payload
        assert "response_format" not in payload
        assert payload["max_completion_tokens"] == 1024
        return BytesIO(b'{"choices":[{"finish_reason":"length","message":{"content":"{"}}]}')

    endpoint = JudgeEndpoint("https://example.org/api/v1", "api-model", "fixed-version",
                             response_format="prompt", token_parameter="max_completion_tokens")
    reviewer = ChatCompletionReviewer(endpoint, open_request=open_request)
    result = run_rehab_judge(report, reviewer, model_id=endpoint.model, model_version=endpoint.model_version)
    assert result["status"] == "template_retained"
    assert len(calls) == 1


def _seal(report, **overrides):
    body = {key: value for key, value in report.items() if key != "report_id"} | overrides
    return {"report_id": stable_id(body), **body}


def _http_answer(request):
    payload = json.loads(request.data)
    evidence = json.loads(payload["messages"][1]["content"])
    result = _response(evidence)
    result["findings"][0]["patient_evidence_ids"] = [evidence["event"]["evidence_id"]]
    envelope = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}]}
    return BytesIO(json.dumps(envelope).encode())


def test_targeted_gate_skips_without_verified_ecg_or_review_condition(report, tmp_path):
    def unexpected_call(*args, **kwargs):
        pytest.fail("skipped review called the endpoint")

    endpoint = JudgeEndpoint("http://127.0.0.1:8000/v1", "fixture", "1")
    reviewer = ChatCompletionReviewer(endpoint, open_request=unexpected_call)
    ready = _seal(report, window_analysis={"rhythm": [], "branch_disagreement": False})
    retracted = _seal(ready, event=ready["event"] | {"status": "retracted"})
    for case, mode, reason in (
        (report, "targeted", "verified_ecg_window_unavailable"),
        (ready, "targeted", "no_targeted_review_condition"),
        (retracted, "manual", "event_outside_review_scope"),
    ):
        result = execute_rehab_judge(case, endpoint, mode=mode, cache_dir=tmp_path, reviewer=reviewer)
        assert result["status"] == "skipped"
        assert result["gate"]["reasons"] == [reason]
        assert result["endpoint"]["attempts"] == []
    assert not list(tmp_path.iterdir())


def test_targeted_review_reuses_only_valid_same_report_and_endpoint(report, tmp_path):
    calls = []

    def open_request(request, timeout):
        calls.append(request)
        return _http_answer(request)

    endpoint = JudgeEndpoint("http://127.0.0.1:8000/v1", "fixture", "1")
    review = _seal(report, window_analysis={"rhythm": [], "branch_disagreement": True})

    def run(case, profile=endpoint):
        return execute_rehab_judge(case, profile, mode="targeted", cache_dir=tmp_path,
                                   reviewer=ChatCompletionReviewer(profile, open_request=open_request))

    first = run(review)
    assert first["status"] == "shadow_review"
    assert first["gate"]["reasons"] == ["rhythm_evidence_conflict"]
    assert first["model_invoked"] is True
    assert run(review) == first | {"cache_hit": True, "model_invoked": False}
    assert len(calls) == 1
    path = tmp_path / (first["request_key"] + ".json")
    path.write_text(json.dumps(first | {"findings": []}), encoding="utf-8")
    assert run(review)["cache_hit"] is False
    assert run(_seal(review, missing_or_unusable_context=["systolic_bp"]))["request_key"] != first["request_key"]
    assert run(review, replace(endpoint, model_version="2"))["request_key"] != first["request_key"]
    assert len(calls) == 4


def test_live_cli_preserves_template_and_retries_after_failure(report, tmp_path, monkeypatch, capsys):
    from agent.cli import main

    report_path, profile_path = tmp_path / "report.json", tmp_path / "profile.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    profile_path.write_text(json.dumps({"base_url": "http://127.0.0.1:8000/v1", "model": "fixture",
                                       "model_version": "1", "retries": 0}), encoding="utf-8")
    calls = []

    def open_request(request, timeout):
        calls.append(request)
        if len(calls) == 1:
            raise TimeoutError
        return _http_answer(request)

    monkeypatch.setattr("agent.reviews.judge_workflow.ChatCompletionReviewer",
                        lambda endpoint: ChatCompletionReviewer(endpoint, open_request=open_request))
    cache = tmp_path / "cache"
    database = tmp_path / "unused.sqlite3"
    args = ["--db", str(database), "rehab-judge-run", "--report", str(report_path),
            "--endpoint-profile", str(profile_path), "--cache-dir", str(cache)]
    assert main(args) == 0
    failed = json.loads(capsys.readouterr().out)
    assert failed["status"] == "template_retained"
    assert not cache.exists()
    assert main(args) == 0
    success = json.loads(capsys.readouterr().out)
    assert success["status"] == "shadow_review"
    assert success["source_report_id"] == report["report_id"]
    assert len(calls) == 2
    assert not database.exists()
    assert json.loads(report_path.read_text(encoding="utf-8")) == report

