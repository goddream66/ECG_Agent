import numpy as np
import pytest

from agent.processing.quality import assess_model_input, extrema_plateaus, spectral_metrics


def test_quality_metrics_detect_powerline_and_extrema_plateaus_without_a_composite_score():
    time = np.arange(2000) / 200
    power = spectral_metrics(np.sin(2 * np.pi * 50 * time), 200)
    assert power["powerline_50_hz_fraction"] > 0.99
    assert power["powerline_60_hz_fraction"] < 0.001
    clipped = np.array([0, 1, 2, 2, 2, 1, -1, -1, 0])
    plateau = extrema_plateaus(clipped, 200)
    assert plateau["extrema_plateau_fraction"] == pytest.approx(5 / 9)
    assert plateau["longest_extrema_plateau_seconds"] == pytest.approx(3 / 200)


def test_malformed_processed_input_is_rejected_with_no_raw_quality_assumptions():
    kwargs = dict(window_id="window", producer="model", lead="I", fs=500,
                  expected_shape=(1, 1, 5000), source_interval=(6000, 8000))
    tensor = np.zeros((1, 1, 5000), dtype=np.float32)
    tensor[0, 0, 2] = np.nan
    rejected = assess_model_input(tensor, **kwargs)
    assert not rejected["analysis_allowed"] and rejected["issues"] == ["nonfinite_model_input"]
    assert rejected["usable_intervals"] == [] and rejected["quality_score"] is None
    wrong_shape = assess_model_input(tensor.ravel(), **kwargs)
    assert wrong_shape["issues"] == ["unexpected_model_input_shape_or_dtype"]
