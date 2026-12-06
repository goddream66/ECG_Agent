import json
import sqlite3

from scripts.replay_af_judge_ablation import (
    committed_evidence, deterministic_review, paired_first_alerts, released_detections, replay,
)


def windows(size, *, baseline_at=None):
    return [{"offset_s": i * 10, "truth_label": "AF", "af_detection_layer": {"entry_positive": True},
             "intervene": i == baseline_at, "notified_event_types": ["af"] if i == baseline_at else []}
            for i in range(size)]


def support(size):
    return {i * 2000: {"release": (i + 1) * 2000 + 100, "heart_rate_bpm": 75, "median_rr_ms": 800}
            for i in range(size)}


def test_judge_replay_only_sees_available_cited_evidence_and_keeps_rule_alerts():
    trace = []

    def review(evidence):
        assert [item["id"] for item in evidence] == ["e1", "e2", "e3"]
        assert all("truth_label" not in item for item in evidence)
        return {"decision": "propose_af_review", "reason": "sustained_support", "evidence_ids": ["e1", "e2", "e3"]}

    output, tally = replay(windows(7, baseline_at=6), support(7), review, write_trace=trace.append)
    assert tally["calls"] == tally["additional_af_alerts"] == 1
    assert trace[0]["release_offset_seconds"] == 40
    assert [row["offset_s"] for row in output if row["intervene"]] == [40]
    assert tally["deduplicated_later_rule_alerts"] == 1


def test_an_earlier_rule_alert_remains_and_blocks_repeated_judge_alert():
    verdict = {"decision": "propose_af_review", "reason": "sustained_support", "evidence_ids": ["e1", "e2", "e3"]}
    output, tally = replay(windows(7, baseline_at=1), support(7), lambda _: verdict, write_trace=lambda _: None)
    assert tally["calls"] == 1
    assert tally["additional_af_alerts"] == 0
    assert [row["offset_s"] for row in output if row["intervene"]] == [10]


def test_late_source_blocks_call_and_hallucinated_evidence_rejects_verdict():
    verdict = {"decision": "propose_af_review", "reason": "sustained_support", "evidence_ids": ["e10"]}
    trace = []
    evidence = support(7)
    evidence[4000]["release"] = 12000
    output, tally = replay(windows(7), evidence, lambda _: verdict, write_trace=trace.append)
    assert trace[0]["release_offset_seconds"] == 60
    assert tally["invalid"] == 1
    assert not any(row["intervene"] for row in output)


def test_rich_judge_uses_pinned_branch_versions_and_conflict_control(tmp_path):
    path = tmp_path / "replay.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE windows(id TEXT PRIMARY KEY, body TEXT)")
        db.execute("CREATE TABLE rhythm_observations(id TEXT PRIMARY KEY, window_id TEXT, body TEXT)")
        trace = []
        for i in range(3):
            w = f"w{i}"
            db.execute("INSERT INTO windows VALUES (?, ?)", (w, json.dumps({
                "sample_start": i * 2000,
                "measurement": {"heart_rate_bpm": 75, "median_rr_ms": 800, "quality": "usable"},
            })))
            rr, fm, fused = (f"{source}{i}" for source in ("rr", "fm", "fused"))
            db.executemany("INSERT INTO rhythm_observations VALUES (?, ?, ?)", [
                (rr, w, json.dumps({"status": "success", "provenance": {"features": {"rr_cv": 0.1}}})),
                (fm, w, json.dumps({"status": "success", "score": -1, "score_semantics": "af_logit"})),
                (fused, w, json.dumps({"provenance": {"conflict": True, "branches": [
                    {"observation_id": rr, "label": "AF_suspected"},
                    {"observation_id": fm, "label": "non_AF_or_other"},
                ]}})),
                (f"{fm}-revision", w, json.dumps({"score": 8, "score_semantics": "af_logit"})),
            ])
            trace += [
                {"type": "screening_decision", "producer": "fusion", "observation_id": fused, "window_id": w},
                {"type": "monitoring_action", "stage": "detection", "observation_id": fused,
                 "released_until_sample": (i + 1) * 2000 + 100},
            ]
    detections = released_detections(trace, "fusion")
    evidence = committed_evidence(path, {w: sample for w, (_, sample) in detections.items()},
                                  observations={w: oid for w, (oid, _) in detections.items()})
    decisions = []

    def review(payload):
        assert len(payload) == 3
        assert all(item["ecgfounder"]["score"] == -1 and item["rr"]["features"]["rr_cv"] == 0.1 for item in payload)
        assert all(item["available_relative_to_decision_seconds"] <= 0 for item in payload)
        assert all("window_id" not in item and "truth_label" not in item for item in payload)
        return deterministic_review(payload, conflict_rule=True)

    output, tally = replay(windows(6), evidence, review, write_trace=decisions.append)
    assert tally["defer"] == 1
    assert not any(row["intervene"] for row in output)
    assert decisions[0]["cited_evidence_ids"] == ["e1", "e2", "e3"]
    assert decisions[0]["support"][0]["rhythm_observation_id"] == "fused0"


def test_paired_first_alerts_distinguishes_earlier_and_newly_covered():
    before = [{"start_s": 0, "end_s": 70, "first_alert_s": 50},
              {"start_s": 80, "end_s": 180, "first_alert_s": None}]
    after = [{"start_s": 0, "end_s": 70, "first_alert_s": 40},
             {"start_s": 80, "end_s": 180, "first_alert_s": 100}]
    counts, pairs = paired_first_alerts(before, after)
    assert counts["earlier"] == counts["newly_alerted"] == 1
    assert [pair["status"] for pair in pairs] == ["earlier", "newly_alerted"]
