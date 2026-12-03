"""Five-second evidence cells for the IRIDIA-AF overlap grid."""

from dataclasses import dataclass
from math import isfinite
from statistics import mean

from agent.schema import shift, stable_id


CELL_SECONDS = 5


@dataclass(frozen=True)
class TemporalCellProfile:
    fusion: str = "vote"
    probability_threshold: float | None = None
    calibration_id: str | None = None
    max_bridge_known_negative_seconds: float = 0
    max_bridge_indeterminate_seconds: float = 0

    def __post_init__(self):
        if self.fusion == "calibrated_probability":
            if (type(self.probability_threshold) not in (int, float)
                or not 0 <= self.probability_threshold <= 1
                or not isinstance(self.calibration_id, str) or not self.calibration_id.strip()):
                raise ValueError("calibrated fusion requires a frozen probability threshold and calibration ID")
        elif self.fusion != "vote" or self.probability_threshold is not None or self.calibration_id is not None:
            raise ValueError("vote fusion uses only the window-level evidence labels")
        for kind, bridge in (("known-negative", self.max_bridge_known_negative_seconds),
                             ("indeterminate", self.max_bridge_indeterminate_seconds)):
            if type(bridge) not in (int, float) or not isfinite(bridge) or bridge < 0 or bridge % CELL_SECONDS:
                raise ValueError(f"{kind} bridge duration must be a nonnegative multiple of five seconds")


def fuse_cell(scope, profile, end, covering):
    start = shift(end, -CELL_SECONDS)
    first = covering[0]
    if any(row["stream_key"] != first["stream_key"] for row in covering):
        raise ValueError("a temporal cell cannot combine evidence from separate stream segments")
    votes = [row for row in covering if row["status"] in ("candidate", "not_candidate")]
    probability = None
    settings = profile.temporal_cells
    if votes and settings.fusion == "calibrated_probability":
        probability = mean(row["af_probability"] for row in votes)
        status = "candidate" if probability >= settings.probability_threshold else "not_candidate"
    elif votes:
        positives = sum(row["status"] == "candidate" for row in votes)
        negatives = len(votes) - positives
        status = "candidate" if positives > negatives else "not_candidate" if negatives > positives else "indeterminate"
    elif any(row["status"] == "indeterminate" for row in covering):
        status = "indeterminate"
    else:
        status = "not_evaluable"
    assessment_ids = [row["assessment_id"] for row in covering]
    cell_id = stable_id("af-temporal-cell", scope, profile.key, first["stream_key"], start, end)
    revision_id = stable_id(cell_id, assessment_ids, status, probability)
    return {
        "schema_version": "1.0", "cell_id": cell_id, "revision_id": revision_id,
        "start": start, "end": end, "status": status,
        "state": {"candidate": "positive", "not_candidate": "negative", "indeterminate": "indeterminate",
                  "not_evaluable": "unobservable"}[status],
        "stream_key": first["stream_key"], "reason": "temporal_cell_fusion",
        "sample_start": first["sample_start"] + (first["stride_samples"] if first["start"] < start else 0),
        "stride_samples": first["stride_samples"],
        "source_assessment_ids": assessment_ids,
        "source_window_ids": [row["window_id"] for row in covering],
        "support_window_ids": [row["window_id"] for row in votes],
        "source_candidate_ids": [row["candidate_id"] for row in votes if row["candidate_id"]],
        "probability": probability,
    }


def rebuild_cells(repository, scope, profile, watermark, dirty_windows):
    changed = []
    ends = sorted({end for window_end in dirty_windows for end in (shift(window_end, -CELL_SECONDS), window_end)})
    for end in ends:
        covering = repository.covering_assessments(scope, profile.key, end, watermark)
        cell = fuse_cell(scope, profile, end, covering)
        if repository.append_cell(scope, profile.key, cell, watermark):
            changed.append(end)
    return changed


def aggregation_row(cell):
    return cell | {
        "window_id": cell["cell_id"], "assessment_id": cell["revision_id"],
        "candidate_id": None, "gap": False,
    }
