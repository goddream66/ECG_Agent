"""Keep completed IRIDIA capture records across process interruptions."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from agent.data.assets import sha256 as file_sha256
from agent.schema import encode


class CaptureCheckpoint:
    def __init__(self, output, header, records):
        self.output = Path(output)
        self.header = header
        self.records = tuple(records)
        self.receipt = self.output.with_suffix(self.output.suffix + ".complete.json")
        path = self.output.with_suffix(self.output.suffix + ".progress.sqlite3")
        if (self.output.exists() or self.receipt.exists()) and not path.is_file():
            raise FileExistsError(f"capture already exists without its checkpoint: {self.output}")
        contract = encode({"version": 1, "header": header, "records": self.records})
        self.db = sqlite3.connect(path, timeout=60)
        try:
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS capture (id INTEGER PRIMARY KEY, contract TEXT NOT NULL)")
                self.db.execute("""CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY, source_sha TEXT NOT NULL, payload_sha TEXT NOT NULL,
                    windows INTEGER NOT NULL, payload BLOB NOT NULL)""")
                self.db.execute("INSERT OR IGNORE INTO capture VALUES (1, ?)", (contract,))
                if self.db.execute("SELECT contract FROM capture WHERE id = 1").fetchone() != (contract,):
                    raise ValueError("capture checkpoint has a different model, split, policy or record roster")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def entry(self, record_id):
        row = self.db.execute(
            "SELECT source_sha, payload_sha, windows, payload FROM records WHERE id = ?", (record_id,),
        ).fetchone()
        if row is not None and sha256(row[3]).hexdigest() != row[1]:
            raise ValueError(f"capture checkpoint checksum changed for {record_id}")
        return row

    def contains(self, record_id, source_sha):
        row = self.entry(record_id)
        if row is None:
            return False
        if row[0] != source_sha:
            raise ValueError(f"capture source manifest changed for {record_id}")
        return True

    def save(self, record):
        identity = record["record_id"]
        payload = (encode(record) + "\n").encode("utf-8")
        entry = (record["record_manifest_sha256"], sha256(payload).hexdigest(), len(record["windows"]), payload)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO records VALUES (?, ?, ?, ?, ?)", (identity, *entry))
            saved = self.entry(identity)
            if saved[:3] != entry[:3]:
                raise ValueError(f"concurrent capture produced a different result for {identity}")

    def finish(self):
        counts = {"records": len(self.records), "windows": 0}
        digest = sha256()
        # Finalization and record saves share the same cross-process SQLite write lock.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            with pending_file(self.output) as temporary:
                header = (encode(self.header) + "\n").encode("utf-8")
                temporary.write(header)
                digest.update(header)
                for identity in self.records:
                    entry = self.entry(identity)
                    if entry is None:
                        raise ValueError(f"capture has not completed {identity}")
                    counts["windows"] += entry[2]
                    temporary.write(entry[3])
                    digest.update(entry[3])
                self.publish(temporary, digest.hexdigest(), counts)
        return counts

    def publish(self, temporary, digest, counts):
        receipt = {"sha256": digest, "counts": counts}
        if self.receipt.exists():
            if json.loads(self.receipt.read_text(encoding="utf-8")) != receipt:
                raise ValueError("existing capture receipt differs from the checkpoint")
        if self.output.exists():
            if file_sha256(self.output) != digest:
                raise ValueError("existing capture output differs from the checkpoint")
        else:
            commit_file(temporary, self.output)
        if not self.receipt.exists():
            with pending_file(self.receipt) as file:
                file.write((encode(receipt) + "\n").encode("utf-8"))
                commit_file(file, self.receipt)


@contextmanager
def pending_file(destination):
    file = NamedTemporaryFile(dir=destination.parent, prefix=f".{destination.name}.", delete=False)
    try:
        with file:
            yield file
    finally:
        Path(file.name).unlink(missing_ok=True)


def commit_file(file, destination):
    file.flush()
    os.fsync(file.fileno())
    file.close()
    os.replace(file.name, destination)
