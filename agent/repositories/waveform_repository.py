"""Persist staged waveform chunks and publish immutable sample coverage."""

import numpy as np

from agent.data.signal_chunk import MAX_CHUNK_SAMPLES, PAYLOAD_DTYPE
from agent.data.source_span import SourceSpan
from agent.schema import encode, now


_KEY = "patient=? AND stream=? AND record=?"


class WaveformRepository:
    def __init__(self, store, scope, record):
        self.db = store.db
        self.key = (*scope, record)

    def bind(self, settings):
        metadata = encode(settings)
        self.db.execute(
            "INSERT OR IGNORE INTO waveform_journals(patient,stream,record,settings) VALUES (?,?,?,?)",
            (*self.key, metadata),
        )
        if self.settings()["settings"] != metadata:
            raise ValueError("waveform journal, acquisition format or grid changed; start a new record")

    def settings(self):
        row = self.db.execute(f"SELECT * FROM waveform_journals WHERE {_KEY}", self.key).fetchone()
        if row is None:
            raise ValueError("no waveform journal registered for this record")
        return row

    def _overlaps(self, left, right, columns):
        return self.db.execute(
            f"""SELECT {columns} FROM waveform_chunks
                WHERE {_KEY} AND sample_start>=? AND sample_start<? AND sample_end>? AND samples IS NOT NULL
                ORDER BY sample_start,sequence""",
            (*self.key, max(0, left + 1 - MAX_CHUNK_SAMPLES), right, left),
        )

    @staticmethod
    def _samples(row, channels):
        return np.frombuffer(row["samples"], dtype=PAYLOAD_DTYPE).reshape(-1, channels)

    def stage(self, chunk, byte_offset, *, received_at=None):
        """Record a block or its rejection inside the caller's offset transaction."""
        left, right = chunk.stream_sample_start, chunk.stream_sample_end
        prior = self.db.execute(
            f"""SELECT sample_start, sample_end, source_name, checksum
                FROM waveform_chunks WHERE {_KEY} AND chunk_id=?""",
            (*self.key, chunk.chunk_id),
        ).fetchone()
        if prior:
            if tuple(prior) == (left, right, chunk.source_file_name, chunk.checksum):
                return "duplicate"
            return self._reject(chunk, byte_offset, "chunk_identity_conflict")

        channels = chunk.samples.shape[1]
        covered = left
        for row in self._overlaps(left, right, "sample_start,sample_end,samples"):
            sample_start = row["sample_start"]
            overlap_start = max(left, sample_start)
            overlap_end = min(right, row["sample_end"])
            existing = self._samples(row, channels)[overlap_start - sample_start:overlap_end - sample_start]
            incoming = chunk.samples[overlap_start - left:overlap_end - left]
            if not np.array_equal(existing.view("<u8"), incoming.view("<u8")):
                return self._reject(chunk, byte_offset, "overlap_ambiguous")
            if overlap_start <= covered:
                covered = max(covered, overlap_end)
        duplicate = covered == right
        if not duplicate and left < self.settings()["released_until"]:
            return self._reject(chunk, byte_offset, "late_after_release")

        self.db.execute(
            """INSERT INTO waveform_chunks(patient,stream,record,chunk_id,sample_start,sample_end,
               asset_id,source_name,source_start,checksum,samples,byte_offset,received_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*self.key, chunk.chunk_id, left, right, chunk.source_asset_id, chunk.source_file_name,
             chunk.source_sample_start, chunk.checksum, None if duplicate else chunk.samples.tobytes(), byte_offset, received_at or now()),
        )
        return "duplicate" if duplicate else "staged"

    def _reject(self, chunk, byte_offset, reason):
        self.db.execute(
            """INSERT INTO waveform_conflicts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*self.key, byte_offset, chunk.chunk_id, chunk.stream_sample_start, chunk.stream_sample_end,
             chunk.source_asset_id, chunk.source_file_name, chunk.source_sample_start,
             chunk.checksum, reason, now()),
        )
        return reason

    def has_samples_after(self, sample):
        return self.db.execute(
            f"SELECT 1 FROM waveform_chunks WHERE {_KEY} AND sample_end>? AND samples IS NOT NULL LIMIT 1",
            (*self.key, sample),
        ).fetchone() is not None

    def other_records_have_unreleased_samples(self):
        return self.db.execute(
            """SELECT 1 FROM waveform_journals j JOIN waveform_chunks c USING(patient,stream,record)
               WHERE j.patient=? AND j.stream=? AND j.record!=? AND c.samples IS NOT NULL
                 AND c.sample_end>j.released_until LIMIT 1""", self.key,
        ).fetchone() is not None

    def other_records_have_pending_windows(self):
        return self.db.execute(
            """WITH grids AS (
                SELECT s.record,s.sample_start,s.sample_end,
                       json_extract(j.settings,'$.step_samples') AS step,
                       json_extract(j.settings,'$.width_samples') AS width
                FROM waveform_segments s JOIN waveform_journals j USING(patient,stream,record)
                WHERE s.patient=? AND s.stream=? AND s.record!=?
            ), windows_due AS (
                SELECT record,sample_end,step,((sample_start+step-1)/step)*step+width AS first_end FROM grids
            ), last_due AS (
                SELECT record,max(sample_end-(sample_end-first_end)%step) AS last_end
                FROM windows_due WHERE sample_end>=first_end GROUP BY record
            )
            SELECT 1 FROM last_due d WHERE d.last_end>coalesce((
                SELECT max(json_extract(w.body,'$.sample_end')) FROM windows w
                WHERE w.patient=? AND w.stream=? AND w.record=d.record
            ),0) LIMIT 1""", (*self.key, *self.key[:2]),
        ).fetchone() is not None

    def release(self, end):
        """Seal [0, end) and record every newly observed contiguous segment."""
        prior = self.settings()["released_until"]
        if end < prior:
            raise ValueError("waveform release cannot move backwards")
        if prior == end:
            return
        tail = self.db.execute(
            f"SELECT sample_start,sample_end FROM waveform_segments WHERE {_KEY} ORDER BY sample_end DESC LIMIT 1",
            self.key,
        ).fetchone()
        current = tuple(tail) if tail is not None else None
        for row in self._overlaps(prior, end, "sample_start,sample_end"):
            left, right = max(prior, row["sample_start"]), min(end, row["sample_end"])
            if current is None or left > current[1]:
                if current is not None:
                    self._save_segment(*current)
                current = left, right
            else:
                current = current[0], max(current[1], right)
        if current is not None:
            self._save_segment(*current)
        self.db.execute(f"UPDATE waveform_journals SET released_until=? WHERE {_KEY}", (end, *self.key))

    def _save_segment(self, left, right):
        self.db.execute(
            """INSERT INTO waveform_segments VALUES (?,?,?,?,?)
               ON CONFLICT(patient,stream,record,sample_start) DO UPDATE SET sample_end=excluded.sample_end""",
            (*self.key, left, right),
        )

    def next_segment(self, minimum_end):
        return self.db.execute(
            f"""SELECT sample_start,sample_end FROM waveform_segments
                WHERE {_KEY} AND sample_end>=? ORDER BY sample_end LIMIT 1""",
            (*self.key, minimum_end),
        ).fetchone()

    def segment_at(self, sample):
        row = self.db.execute(
            f"""SELECT sample_start,sample_end FROM waveform_segments
                WHERE {_KEY} AND sample_start<=? ORDER BY sample_start DESC LIMIT 1""",
            (*self.key, sample),
        ).fetchone()
        if row is None or row["sample_end"] <= sample:
            raise RuntimeError("committed waveform window has no released segment")
        return row

    def previous_segment_end(self, before):
        row = self.db.execute(
            f"SELECT sample_end FROM waveform_segments WHERE {_KEY} AND sample_end<=? ORDER BY sample_end DESC LIMIT 1",
            (*self.key, before),
        ).fetchone()
        return row["sample_end"] if row else 0

    def observed_end(self, watermark):
        row = self.db.execute(
            f"""SELECT min(sample_end,?) FROM waveform_segments
                WHERE {_KEY} AND sample_start<? ORDER BY sample_start DESC LIMIT 1""",
            (watermark, *self.key, watermark),
        ).fetchone()
        return row[0] if row else 0

    def read_window(self, left, right, channels, lead_index):
        samples = np.empty(right - left, dtype=PAYLOAD_DTYPE)
        spans = []
        cursor = left
        for row in self._overlaps(left, right, "*"):
            if row["sample_end"] <= cursor:
                continue
            if row["sample_start"] > cursor:
                break
            end = min(right, row["sample_end"])
            offset = cursor - row["sample_start"]
            length = end - cursor
            raw = self._samples(row, channels)
            samples[cursor - left:end - left] = raw[offset:offset + length, lead_index]
            source_start = row["source_start"] + offset
            span = SourceSpan(
                row["asset_id"], None, row["source_name"], source_start, source_start + length,
                cursor, end, None, row["checksum"],
            ).to_dict()
            spans.append(span | {"chunk_id": row["chunk_id"], "source_checksum_scope": "chunk_payload"})
            cursor = end
            if cursor == right:
                return samples, tuple(spans)
        raise RuntimeError("released waveform coverage has missing chunk payloads")

    def status(self, after, limit):
        state = self.settings()
        segments = [dict(row) for row in self.db.execute(
            f"""SELECT sample_start,sample_end FROM waveform_segments
                WHERE {_KEY} AND sample_end>? ORDER BY sample_end LIMIT ?""",
            (*self.key, after, limit + 1),
        )]
        conflicts = [dict(row) for row in self.db.execute(
            f"""SELECT byte_offset,chunk_id,sample_start,sample_end,asset_id,source_name,
                       source_start,checksum,reason,received_at
                FROM waveform_conflicts WHERE {_KEY} ORDER BY byte_offset DESC LIMIT ?""",
            (*self.key, limit),
        )]
        return state["released_until"], segments, conflicts
