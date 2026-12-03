"""Compatibility import for the original aggregate entry point."""
from .proactive.event_aggregator import build_drafts, reconcile
from .proactive.event_lifecycle import evaluate_drafts


def aggregate(assessments, profile, *, step_by_window, watermark, complete=False):
    drafts = build_drafts(assessments, step_by_window=step_by_window, watermark=watermark, complete=complete)
    return evaluate_drafts(drafts, profile, watermark=watermark, complete=complete)
