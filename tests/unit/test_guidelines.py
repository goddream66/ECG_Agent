from datetime import date
import json

import pytest

from agent.cli import main
from agent.guidelines import GuidelineIndex


AS_OF = date(2026, 12, 3)
PRETRAINING = {
    "scenario": "supervised_training", "phase": "pre_session", "population": "heart_failure",
    "af_status": "confirmed_new_onset",
}
ESC_TRAINING = "esc-cr-2026-af-before-training"
JCS_TRAINING = "jcs-jacr-cr-2021-new-arrhythmia-exercise"
ESC_DIAGNOSIS = "esc-af-2024-ecg-confirmation"


def applicable(report):
    return {ref["clause_id"] for ref in report["references"] if ref["status"] == "applicable"}


@pytest.mark.parametrize(("changes", "expected", "excluded"), [
    ({}, {ESC_TRAINING, "cn-hf-cr-2020-new-af-eligibility", ESC_DIAGNOSIS}, {JCS_TRAINING}),
    ({"phase": "exercise"}, {JCS_TRAINING, ESC_DIAGNOSIS}, {ESC_TRAINING}),
    ({"phase": "exercise", "scenario": "home_training"}, {ESC_DIAGNOSIS}, {JCS_TRAINING, ESC_TRAINING}),
    ({"phase": "exercise", "scenario": "exercise_testing"}, {ESC_DIAGNOSIS}, {JCS_TRAINING, ESC_TRAINING}),
    ({"af_status": "first_observed"}, {ESC_DIAGNOSIS}, {ESC_TRAINING, JCS_TRAINING}),
    ({"af_status": "known_af"}, {ESC_DIAGNOSIS, "jcs-jacr-cr-2021-af-exercise-intensity"}, {ESC_TRAINING}),
])
def test_gold_reference_sets_and_scope_exclusions(changes, expected, excluded):
    report = GuidelineIndex.load().lookup(as_of=AS_OF, query="房颤", **(PRETRAINING | changes))
    assert applicable(report) == expected
    assert excluded.isdisjoint(ref["clause_id"] for ref in report["references"])
    for ref in report["references"]:
        assert ref["url"].startswith("https://") and ref["locator"] and ref["source_version"]


def test_missing_context_and_synonyms():
    index = GuidelineIndex.load()
    report = index.lookup(as_of=AS_OF, query="AFL")
    assert report["status"] == "context_missing"
    assert not applicable(report)
    assert {"scenario", "phase", "af_status"} <= set(report["references"][0]["missing_context"])
    assert index.lookup(as_of=AS_OF, query="safety", scenario="supervised_training")["status"] == "no_match"
    assert index.lookup(as_of=AS_OF, query="AF")["event_types"] == ["af_suspected"]
    assert index.lookup(as_of=AS_OF, query="房扑")["event_types"] == ["afl_suspected"]


def test_date_and_version_are_pinned():
    index = GuidelineIndex.load()
    options = {"event_type": "af_suspected", **PRETRAINING}
    earlier = index.lookup(as_of=date(2026, 8, 27), **options)
    current = index.lookup(as_of=AS_OF, **options)
    assert ESC_TRAINING not in applicable(earlier)
    assert ESC_TRAINING in applicable(current)
    assert current == GuidelineIndex.load().lookup(  # loading the same release is deterministic
        as_of=AS_OF, corpus_version=current["corpus_version"], **options,
    )
    with pytest.raises(ValueError, match="version"):
        index.lookup(as_of=AS_OF, corpus_version="other-version", **options)


def test_source_replacement_and_effective_period_preserve_historical_lookup():
    source = {"title": "Fixture", "publisher": "Fixture publisher", "document_type": "guideline",
              "published_on": "2026-01-01", "url": "https://example.org"}
    clause = {"locator": "Fixture row", "summary": "Fixture", "event_types": ["af_suspected"],
              "scope": {}, "review_status": "approved"}
    catalog = {
        "corpus_version": "fixture-lineage",
        "sources": [
            source | {"guideline_id": "old", "version": "1"},
            source | {"guideline_id": "new", "version": "2", "effective_from": "2026-04-01",
                      "effective_until": "2026-12-01", "supersedes": "old"},
        ],
        "clauses": [clause | {"guideline_id": key, "clause_id": key} for key in ("old", "new")],
    }
    index = GuidelineIndex(catalog)
    assert applicable(index.lookup(as_of=date(2026, 3, 31), event_type="af_suspected")) == {"old"}
    current = index.lookup(as_of=date(2026, 4, 1), event_type="af_suspected")
    assert applicable(current) == {"new"}
    assert current["references"][0]["supersedes_guideline_id"] == "old"
    assert current["retrieval_version"] == "hf-rehab-lookup-2"
    expired = index.lookup(as_of=date(2026, 12, 1), event_type="af_suspected")
    assert expired["status"] == "no_match"
    catalog["clauses"][1]["review_status"] = "draft"
    assert applicable(GuidelineIndex(catalog).lookup(as_of=AS_OF, event_type="af_suspected")) == {"old"}


def test_explicit_conflicts_and_drafts(tmp_path):
    source = {
        "title": "Test fixture", "publisher": "Fixture publisher", "document_type": "guideline",
        "version": "test", "published_on": "2026-01-01", "url": "https://example.org/test",
    }
    clause = {
        "locator": "Test row", "summary": "Synthetic reference", "event_types": ["af_suspected"],
        "scope": {}, "review_status": "approved",
    }
    corpus = {
        "corpus_version": "test-1",
        "sources": [source | {"guideline_id": key} for key in ("source-a", "source-b")],
        "clauses": [
            clause | {"clause_id": "a", "guideline_id": "source-a", "conflicts_with": ["b"]},
            clause | {"clause_id": "b", "guideline_id": "source-b"},
            clause | {"clause_id": "draft", "guideline_id": "source-a", "review_status": "draft"},
        ],
    }
    path = tmp_path / "index.json"
    path.write_text(json.dumps(corpus), encoding="utf-8")
    result = GuidelineIndex.load(path).lookup(as_of=AS_OF, query="AF", limit=1)
    assert result["status"] == "source_conflict"
    assert result["match_count"] == 2
    assert [[ref["clause_id"] for ref in pair] for pair in result["conflicts"]] == [["a", "b"]]
    corpus["clauses"][0]["conflicts_with"] = ["missing"]
    path.write_text(json.dumps(corpus), encoding="utf-8")
    with pytest.raises(ValueError, match="conflict"):
        GuidelineIndex.load(path)


def test_reference_result_has_no_mutable_link_to_corpus():
    index = GuidelineIndex.load()
    result = index.lookup(as_of=AS_OF, query="AF", **PRETRAINING)
    assert result["references"][0]["scope"]
    result["references"][0]["scope"].clear()
    assert index.lookup(as_of=AS_OF, query="AF", **PRETRAINING)["references"][0]["scope"]


def test_cli_uses_no_patient_database(tmp_path, capsys):
    path = tmp_path / "state.sqlite3"
    result = main([
        "--db", str(path), "guideline-lookup", "--as-of", "2026-12-03", "--query", "房颤",
        "--scenario", "supervised_training", "--phase", "pre_session",
        "--population", "heart_failure", "--af-status", "confirmed_new_onset",
    ])
    assert result == 0
    report = json.loads(capsys.readouterr().out)
    assert ESC_TRAINING in applicable(report)
    assert not path.exists()

