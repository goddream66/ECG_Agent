"""Read committed lines from an append-only ECG journal."""

import json
import os
from pathlib import Path
import time

from agent.schema import SignalWindow


def journal_entries(path, *, follow=False, offset=0, file_id=None, on_idle=None):
    """Read complete JSON lines, retaining a partial last line in follow mode."""
    path = Path(path).resolve()
    with path.open("rb") as journal:
        initial = os.fstat(journal.fileno())
        if file_id is not None and file_id != (initial.st_dev, initial.st_ino):
            raise ValueError("input journal was replaced")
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
                if on_idle is not None and on_idle():
                    return
                journal.seek(start)
                time.sleep(0.25)
                continue
            try:
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as exc:
                raise ValueError(f"invalid ECG journal entry at byte {start}: {exc}") from exc
            yield payload, start, journal.tell()


def journal_windows(path, *, patient, stream, follow=False, offset=0):
    path = Path(path).resolve()
    for payload, start, end in journal_entries(path, follow=follow, offset=offset):
        try:
            payload.pop("source_ref", None)
            window = SignalWindow(
                patient_id=patient, stream_id=stream,
                source_ref=f"{path}#byte={start}", **payload,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid ECG journal entry at byte {start}: {exc}") from exc
        yield window, end
