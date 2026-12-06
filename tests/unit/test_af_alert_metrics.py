import pytest

from agent.data.adapters.iridia_af import FS
from agent.evaluation.af_alert_metrics import detection_confusion, iridia_alert_windows, score_alert_windows


def test_table8_counts_unknown_short_episodes_and_actual_notifications():
    rows = [(0, "AF", True, True, False), (10, "AF", True, True, False),
            (20, "AF", True, True, False), (30, "N", False, False, True),
            (40, "Unknown", True, True, True), (50, "AF", None, None, True),
            (60, "AF", True, False, True), (70, "Other", False, False, False)]
    windows = [
        {"offset_s": offset, "window_duration_s": 10, "truth_label": truth,
         "af_detection_layer": {"raw_positive": raw, "entry_positive": entry},
         "intervene": emitted, "notified_event_types": ["af"]}
        for offset, truth, raw, entry, emitted in rows
    ]
    episode_alerts = []
    score = score_alert_windows(windows, episode_alerts=episode_alerts)
    assert score["counts"]["short_af_episodes"] == 1
    assert score["counts"]["af_notification_unknown_gt_windows"] == 1
    assert score["metrics"] == pytest.approx({
        "window_af_detection_accuracy": 6 / 7, "af_condition_coverage": 0.5,
        "alert_false_positive_rate": 0.5, "alert_false_negative_rate": 0.5,
        "unmatched_af_alerts_per_hour": 3600 / 70, "runtime_confirmation_coverage": 0,
    })
    assert episode_alerts == [
        {"start_s": 0, "end_s": 30, "first_alert_s": None},
        {"start_s": 50, "end_s": 70, "first_alert_s": 60},
    ]
    assert detection_confusion(windows) == {
        "af": {"positive": 4, "negative": 0, "unknown": 1},
        "non_af": {"positive": 0, "negative": 2, "unknown": 0},
        "prediction_coverage": 6 / 7,
    }


def test_iridia_scoring_projects_overlaps_onto_nonoverlapping_windows_and_deduplicates():
    references = [{"duration_audit_status": "within_tolerance", "intervals": [[0, 26], [45, 55]]},
                  {"duration_audit_status": "uncertain", "intervals": [[61, 62]]}]
    evidence = [{"sample_start": t * FS, "monitoring_positive": True} for t in (0, 5, 10, 20)]
    actions = [{"stage": "alert", "released_until_sample": t * FS} for t in (30, 31, 35, 70, 71)]
    windows, outside = iridia_alert_windows(
        evidence, actions, references, [(0, 70)], since=0, until=71 * FS, scope=("p", "r"), mode="fixture",
    )
    assert [window["truth_label"] for window in windows] == ["AF", "AF", "AF", "N", "Unknown", "Unknown", "Unknown"]
    assert [window["window_index"] for window in windows if window["intervene"]] == [2, 3, 6]
    assert outside == {"alert": 1, "confirmation": 0}
    score = score_alert_windows(windows)
    assert score["counts"]["af_notification_non_af_windows"] == 1
    assert score["counts"]["alerted_af_episodes"] == 1
    assert score["counts"]["known_gt_monitoring_seconds"] == 40
