import numpy as np
import pytest

from agent.evaluation.peak_comparison import PeakComparison
from agent.processing.rr_rhythm import RRProfile, classify, interval_metrics
from agent.schema import SignalWindow
from agent.streaming.rr_screening import fuse_labels, fusion_identity, fusion_label


def classify_intervals(rr, profile):
    peaks = np.r_[0, np.cumsum(rr)].astype(int).tolist()
    return classify({"sample_start": 0, "sample_end": 10001, "sampling_rate_hz": 1000},
                    {"quality": "usable", "stream_rpeak_sample_indices": peaks}, profile)


def test_vitalagent_rr_gates_and_gap_aware_minimum_evidence():
    baseline = RRProfile()
    improved = RRProfile(method="gap_aware")
    assert classify_intervals([700] * 7, baseline)[0:2] == ("non_AF_or_other", "regular_rr")
    assert classify_intervals([955, 547, 628, 832, 629, 1084, 455, 673, 571, 640, 702], baseline)[0] == "AF_suspected"
    label, _, features, gates, _ = classify_intervals([550, 1100] * 4, baseline)
    assert label == "indeterminate" and features["turning_point_ratio"] == 1
    assert not gates["af_turning_point_ratio"]
    assert classify_intervals([720, 1080, 650, 880, 560], improved)[0:2] == (
        "analysis_unavailable", "insufficient_contiguous_rr_evidence",
    )
    rr = np.array([700, 900, 2600, 500, 750, 720, 650])
    original, separated = (interval_metrics(rr, profile) for profile in (baseline, improved))
    assert separated["valid_rr_mask"] == [True, True, False, True, True, True, True]
    assert original["adjacent_difference_count"] == 5
    assert separated["adjacent_difference_count"] == 4
    assert separated["eligible_turning_point_count"] == 2
    assert separated["delta_rr_entropy_max"] == 0.5
    with pytest.raises(ValueError, match="original frozen thresholds"):
        RRProfile(af_cv=0.1)


def test_or_fusion_preserves_unknown_and_explicit_conflicts():
    assert fuse_labels("AF_suspected", "non_AF_or_other") == "AF_suspected"
    assert fuse_labels("indeterminate", "non_AF_or_other") == "indeterminate"
    assert fuse_labels("analysis_unavailable", "non_AF_or_other") == "non_AF_or_other"
    assert fuse_labels("analysis_unavailable", "analysis_unavailable") == "analysis_unavailable"


def test_experimental_fusion_distinguishes_explicit_negative_and_unavailable():
    af, negative, uncertain, unavailable = "AF_suspected", "non_AF_or_other", "indeterminate", "analysis_unavailable"
    assert fusion_label(uncertain, negative, "or-valid-negative") == negative
    assert fusion_label(af, negative, "or-valid-negative") == af
    assert fusion_label(af, unavailable, "and") == uncertain
    assert fusion_label(af, negative, "and") == negative
    assert fusion_label(af, af, "and") == af
    assert fusion_label(unavailable, unavailable, "and") == unavailable
    assert fusion_label(af, negative, "model-first") == negative
    assert fusion_label(negative, af, "model-first") == af
    assert fusion_label(af, unavailable, "model-first") == af
    assert fusion_identity("rr", "ecg", "1", 0) == fusion_identity("rr", "ecg", "1", 0, "or")
    assert fusion_identity("rr", "ecg", "1", 0) != fusion_identity("rr", "ecg", "1", 0, "model-first")


def test_peak_policies_keep_the_median_rr_contract_and_record_disagreement(monkeypatch):
    import agent.evaluation.peak_comparison as module

    fs = 125
    time = np.arange(10 * fs) / fs
    values = np.exp(-0.5 * ((((time + 0.5) % 1 - 0.5) / 0.025) ** 2))
    window = SignalWindow("p", "s", "r", "2025-01-01T00:00:00Z", "replay", 1250, fs, "I", "mV", "test", values)
    monkeypatch.setattr(module, "neurokit_peaks", lambda *_: np.arange(62, 1200, fs))
    candidate = PeakComparison("neurokit2").measure(window)
    assert candidate["heart_rate_bpm"] == 60
    assert candidate["stream_rpeak_sample_indices"][0] == 1312
    withheld = PeakComparison("agreement", minimum_agreement=0.8).measure(window)
    assert withheld["reason"] == "peak_detectors_disagree"
    assert withheld["heart_rate_bpm"] is None
    assert withheld["peak_comparison"]["peak_agreement"] == 0
    assert PeakComparison("fallback").measure(window)["peak_comparison"]["selected_method"] == "qrs-bandpass-1"
