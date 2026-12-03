"""Fixed-grid windows over the adapter's verified continuity segments."""

from contextlib import nullcontext

from agent.data.adapters.iridia_af import CALIBRATION_SAMPLES, FS, NAMESPACE, STRIDE_SAMPLES, VERSION
from agent.data.adapters.iridia_af import WINDOW_PROFILE, WINDOW_SAMPLES, align, open_waveforms, read_spans
from agent.schema import SignalWindow, stable_id

def iridia_windows(record, *, stream, start, lead, unit, cursor=0, visible_until=None, datasets=None):
    """Read full windows on the fixed record grid, using only released samples."""
    if cursor < 0 or cursor % STRIDE_SAMPLES:
        raise ValueError("IRIDIA-AF checkpoint is off the window grid")
    checksum = record.checksum
    with (open_waveforms(record) if datasets is None else nullcontext(datasets)) as datasets:
        gap_before = {end: (start, end) for start, end in record.gaps}
        for segment_start, segment_end in record.segments:
            segment = stable_id(checksum, segment_start)
            limit = segment_end if visible_until is None else min(segment_end, visible_until)
            aligned_start = align(max(CALIBRATION_SAMPLES, segment_start))
            first = max(aligned_start, cursor)
            for left in range(first, limit - WINDOW_SAMPLES + 1, STRIDE_SAMPLES):
                right = left + WINDOW_SAMPLES
                spans = record.spans(left, right)
                samples = read_spans(datasets, spans, lead)
                identity = {
                    "schema_version": "1.1", "dataset_namespace": NAMESPACE,
                    "dataset_version": VERSION, "source_record_id": record.record_id,
                    "source_manifest_sha256": checksum, "stream_id": stream,
                    "stream_segment_id": segment, "lead_id": lead, "window_profile_id": WINDOW_PROFILE,
                    "window_profile_version": "1.0", "grid_index": left // STRIDE_SAMPLES,
                    "stream_sample_start": left, "stream_sample_end": right,
                }
                yield SignalWindow(
                    record.patient_id, stream, record.record_id, start, "shifted", left, FS, lead, unit,
                    str(record.directory), samples, identity=identity, source_spans=spans,
                    grid_anchor=CALIBRATION_SAMPLES,
                    preceding_gap=gap_before.get(segment_start) if left == aligned_start else None,
                    preceding_gap_basis=("audited" if record.continuity_audit_ref else "unverified_file_boundary")
                    if left == aligned_start and segment_start in gap_before else None,
                ), left + STRIDE_SAMPLES
