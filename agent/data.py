"""Adapters for local WFDB recordings and append-only ECG window journals."""

from pathlib import Path
import json
import time

import wfdb

from .schema import SignalWindow


def replay_wfdb(path, *, patient, stream, record, start, time_basis, lead, seconds, stride=None, resume_sample=0):
    path = Path(path).resolve()
    if path.suffix.lower() == ".hea":
        path = path.with_suffix("")
    header = wfdb.rdheader(str(path))
    if not isinstance(header, wfdb.Record) or not header.sig_name:
        raise ValueError("expected a single-segment WFDB record with at least one lead")
    index = header.sig_name.index(lead) if lead is not None else 0
    fs = float(header.fs)
    if not 80 <= fs <= 4000:
        raise ValueError("WFDB sampling rate must be between 80 and 4000 Hz")
    width = round(seconds * fs)
    step = width if stride is None else round(stride * fs)
    if resume_sample > header.sig_len or resume_sample % step:
        raise ValueError("WFDB checkpoint does not match the recording or window size")
    stop = max(0, header.sig_len - width + 1)
    block_size = max(1, 300 // seconds) * step
    for block_start in range(resume_sample, stop, block_size):
        offsets = range(0, min(block_size, stop - block_start), step)
        block_end = block_start + offsets[-1] + width
        block = wfdb.rdrecord(str(path), sampfrom=block_start, sampto=block_end, channels=[index])
        for offset in offsets:
            yield SignalWindow(
                patient, stream, record, start, time_basis, block_start + offset,
                fs, header.sig_name[index], header.units[index], f"{path}.hea",
                block.p_signal[offset:offset + width, 0],
            )


def journal_windows(path, *, patient, stream, follow=False, offset=0):
    """Read complete JSON lines, retaining a partial last line in follow mode."""
    path = Path(path).resolve()
    with path.open("rb") as journal:
        initial = path.stat()
        if offset > initial.st_size:
            raise ValueError("input journal is shorter than its saved checkpoint")
        journal.seek(offset)
        while True:
            start = journal.tell()
            line = journal.readline(8 * 1024 * 1024 + 1)
            if len(line) > 8 * 1024 * 1024:
                raise ValueError(f"journal line exceeds 8 MiB at byte {start}")
            if not line.endswith(b"\n"):
                if not follow:
                    if line:
                        raise ValueError(f"incomplete journal line at byte {start}")
                    return
                current = path.stat()
                if (initial.st_dev, initial.st_ino) != (current.st_dev, current.st_ino):
                    raise ValueError("input journal was replaced")
                if current.st_size < start + len(line):
                    raise ValueError("input journal was truncated")
                journal.seek(start)
                time.sleep(0.25)
                continue
            try:
                payload = json.loads(line)
                payload.pop("source_ref", None)
                yield SignalWindow(
                    patient_id=patient, stream_id=stream,
                    source_ref=f"{path}#byte={start}", **payload,
                ), journal.tell()
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError(f"invalid ECG journal entry at byte {start}: {exc}") from exc
