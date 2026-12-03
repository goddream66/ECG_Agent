"""Generate guarded ECGFounder inputs on the original IRIDIA window grid."""

from agent.data.adapters import iridia_af as iridia
from .ecgfounder_preprocessing import prepare_input
from .quality import qualify


def window_inputs(record, datasets, prep, visible, unit, *, since=0):
    for segment_start, segment_end in record.segments:
        context_start = max(segment_start, iridia.CALIBRATION_SAMPLES, since)
        first = iridia.align(context_start)
        limit = min(visible, segment_end)
        starts = range(first, limit - iridia.WINDOW_SAMPLES + 1, iridia.STRIDE_SAMPLES)
        for offset in range(0, len(starts), 256):
            block = starts[offset:offset + 256]
            # Read overlapping windows and their guards from one bounded source block.
            block_start = max(context_start, prep.input_range(block[0])[0])
            block_end = min(limit, prep.input_range(block[-1])[1])
            values = iridia.read_spans(datasets, record.spans(block_start, block_end), "I")
            for start in block:
                end = start + iridia.WINDOW_SAMPLES
                left, right = prep.input_range(start)
                ready = left >= context_start and right <= limit
                core = values[start - block_start:end - block_start]
                _, issue = qualify(core, unit)
                row = {"sample_start": start, "segment": segment_start, "score": None,
                       "required_input_end_sample": right, "raw_quality": "usable" if issue is None else "unusable"}
                if issue is not None or not ready:
                    row["abstention_reason"] = issue or "unavailable_guard"
                    yield row, None
                    continue
                calibrated, reason = qualify(values[left - block_start:right - block_start], unit)
                if reason is not None:
                    row["abstention_reason"] = reason
                    yield row, None
                    continue
                yield row, prepare_input(calibrated, prep)[0]
