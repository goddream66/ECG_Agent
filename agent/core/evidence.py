"""Preserve which execution step established each verified source reference."""


def aggregate_evidence(attempts):
    return [
        {"step_id": attempt["step_id"], "reference": reference}
        for attempt in attempts
        for reference in attempt["evidence"]
    ]
