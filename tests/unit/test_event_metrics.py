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
