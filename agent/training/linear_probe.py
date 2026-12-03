"""Fit an AF logit head and select a window threshold on validation only."""

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit


def fit_probe(features, labels, l2):
    features, labels = np.asarray(features, dtype=np.float64), np.asarray(labels, dtype=np.int64)
    check_arrays(features, labels)
    if not np.isfinite(l2) or l2 <= 0:
        raise ValueError("linear probe L2 must be finite and positive")
    mean, scale = features.mean(axis=0), features.std(axis=0)
    scale[scale < 1e-8] = 1
    normalized = (features - mean) / scale
    counts = np.bincount(labels)
    weights = 0.5 / counts[labels]

    def loss(parameters):
        coefficient, intercept = parameters[:-1], parameters[-1]
        score = normalized @ coefficient + intercept
        error = weights * (expit(score) - labels)
        value = weights @ (np.logaddexp(0, score) - labels * score) + l2 * (coefficient @ coefficient) / 2
        gradient = np.append(normalized.T @ error + l2 * coefficient, error.sum())
        return value, gradient

    result = minimize(loss, np.zeros(features.shape[1] + 1), jac=True, method="L-BFGS-B")
    if not result.success:
        raise ValueError(f"linear probe failed to converge: {result.message}")
    coefficient = result.x[:-1] / scale
    intercept = result.x[-1] - mean @ coefficient
    return coefficient, float(intercept)


def select_threshold(scores, labels):
    scores, labels = np.asarray(scores, dtype=np.float64), np.asarray(labels, dtype=np.int64)
    check_arrays(scores, labels)
    order = np.argsort(-scores, kind="stable")
    scores, actual = scores[order], labels[order]
    end = np.flatnonzero(np.r_[scores[1:] != scores[:-1], True])
    tp = np.cumsum(actual)[end]
    positive = int(actual.sum())
    values = (2 * tp) / (end + 1 + positive)
    best = int(np.argmax(values))  # Descending order resolves exact ties toward the higher threshold.
    count = int(end[best] + 1)
    true_positive = int(tp[best])
    threshold = float(scores[end[best]])
    if count < len(scores):
        threshold = (threshold + float(scores[count])) / 2
    return {
        "threshold": threshold, "criterion": "max_window_f1_then_higher_threshold_midpoint",
        "window_f1": float(values[best]), "window_sensitivity": true_positive / positive,
        "window_ppv": true_positive / count, "tp": true_positive,
        "fp": count - true_positive, "fn": positive - true_positive, "validation_windows": len(labels),
    }


def check_arrays(features, labels):
    if (labels.ndim != 1 or len(features) != len(labels) or features.size == 0
        or set(labels) != {0, 1} or not np.isfinite(features).all()):
        raise ValueError("both classes and finite, aligned scores or features are required")
