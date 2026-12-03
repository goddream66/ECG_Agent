"""Read committed lines from an append-only ECG journal."""

import json
from pathlib import Path
import time

from agent.schema import SignalWindow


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
