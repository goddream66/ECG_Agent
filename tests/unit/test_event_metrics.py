from agent.evaluation.event_metrics import score_episodes


def episode(identity, start, end):
    return {"id": identity, "intervals": [[start, end]]}


def test_split_and_merge_are_scored_only_once():
    mask = [[0, 60]]
    reference = [episode("r1", 0, 20)]
    predicted = [episode("p1", 0, 10), episode("p2", 10, 20)]
    split = score_episodes(predicted, reference, mask, 0.5)
    assert (split["tp"], split["fp"], split["fn"]) == (1, 1, 0)
    merge = score_episodes(reference, predicted, mask, 0.5)
    assert (merge["tp"], merge["fp"], merge["fn"]) == (1, 0, 1)
    assert merge["reference_af_seconds"] == 20


def test_cardinality_is_prioritized_over_a_single_best_overlap():
    reference = [episode("r1", 0, 10), episode("r2", 10, 20)]
    predictions = [episode("p1", 0, 15), episode("p2", 0, 6)]
    result = score_episodes(predictions, reference, [[0, 20]], 0.25)
    assert {(p["prediction_id"], p["reference_id"]) for p in result["matches"]} == {
        ("p1", "r2"), ("p2", "r1"),
    }


def test_burden_and_coverage_use_fixed_mask_and_keep_observable_censored_support():
    result = score_episodes(
        [dict(episode("partial", 0, 20), censored=True), episode("p2", 40, 55)],
        [dict(episode("r1", 0, 30), censored=True), episode("r2", 50, 60)],
        [[0, 10], [20, 60]], 0.3, system_eligible=[[0, 10], [40, 55]],
    )
    assert result["benchmark_scored_seconds"] == 50
    assert result["system_coverage"] == result["predicted_benchmark_af_burden"] == 0.5
    assert result["reference_benchmark_af_burden"] == 0.6
    assert result["benchmark_af_burden_signed_error"] == -0.1
    assert result["matched_duration_seconds"] == 15
    assert result["duration_sensitivity"] == 0.5 and result["duration_ppv"] == 0.6
    assert result["censored_reference_ids"] == ["r1"]
    assert result["excluded_prediction_ids"] == ["partial"]


def test_boundary_error_requires_observed_matched_points():
    reference = dict(episode("ref", 2, 18), boundary_points_seconds={"onset": 2, "termination": 18})
    prediction = dict(episode("pred", 4, 20), boundary_points_seconds={"onset": 4, "termination": 20})
    report = score_episodes([prediction], [reference], [[0, 19]], 0.5)
    assert report["matches"][0]["onset_support_error_seconds"] == 2
    assert "termination_support_error_seconds" not in report["matches"][0]
    assert report["boundary_support_errors"]["onset"]["mae"] == 2
    assert report["boundary_support_errors"]["termination"]["count"] == 0

def test_unmatched_predictions_distinguish_overlap_competition_and_censoring():
    predictions = [
        episode("match", 0, 10), episode("competitor", 1, 10), episode("weak", 8, 12),
        episode("partial", 40, 51), episode("no_annotation", 70, 80),
    ]
    references = [episode("scored", 0, 10), dict(episode("censored", 40, 60), censored=True)]
    result = score_episodes(predictions, references, [[0, 100]], 0.5)
    assert (result["tp"], result["fp"], result["fn"]) == (1, 4, 0)
    assert result["unmatched_prediction_reasons"] == {
        "competing_eligible_match": 1, "overlap_below_match_iou": 1,
        "only_censored_reference_overlap": 1, "no_reference_overlap": 1,
    }
    assert result["duplicate_event_rate"] == 0.2


def test_alert_monitoring_counts_decision_time_and_separates_reference_uncertainty():
    from agent.evaluation.af_monitoring import summarize_monitoring

    def action(stage, at, report=None):
        return dict(stage=stage, event_equivalent_seconds=at, replay_seconds=at, report=report)

    result = summarize_monitoring([
        action("detection", 19), action("confirmation", 20),
        action("alert", 20, {"status": "evidence_available", "replay_seconds": 21}),
        action("alert", 35), action("alert", 45), action("alert", 52),
    ], [
        {"id": "a", "intervals": [[10, 20]], "censored": True, "duration_audit_status": "within_tolerance",
         "boundary_points_seconds": {"onset": 5}},
        {"id": "b", "intervals": [[20, 30]], "censored": False, "duration_audit_status": "within_tolerance",
         "boundary_points_seconds": {"onset": 20}},
        {"id": "uncertain", "intervals": [[40, 50]], "censored": True, "duration_audit_status": "outside_tolerance"},
    ], [[10, 50]])

    assert result["known_reference_seconds"] == 30
    assert result["covered_reference_by_stage"] == {"detection": 1, "confirmation": 1, "alert": 1}
    assert result["uncertain_reference_episodes"] == 1
    assert result["alert_outcomes"] == {"in_reference_af": 1, "unmatched": 1, "unknown_reference": 2}
    assert result["unmatched_alerts_per_known_monitoring_hour"] == 120
    first, second = result["reference_outcomes"]
    assert first["alert"] is None and "detection_latency_seconds" not in first
    assert second["alert_latency_seconds"] == 0
    assert result["report_evidence_available_rate"] == 0.25
