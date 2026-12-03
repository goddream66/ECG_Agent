"""Track wall-clock waveform delivery without changing sample watermarks."""

from agent.schema import now, shift, stable_id


_KEY = "patient=? AND stream=? AND record=?"


class WaveformDeliveryRepository:
    def __init__(self, store, scope, record):
        self.db = store.db
        self.scope = scope
        self.key = (*scope, record)

    def bind(self, timeout_seconds, at):
        self.db.execute(
            "INSERT OR IGNORE INTO waveform_watches VALUES (?,?,?,?,?)", (*self.key, timeout_seconds, at),
        )
        if self.settings()["timeout_seconds"] != timeout_seconds:
            raise ValueError("waveform idle timeout changed; start a new record")

    def settings(self):
        return self.db.execute(f"SELECT * FROM waveform_watches WHERE {_KEY}", self.key).fetchone()

    def _receipt(self, cutoff):
        return self.db.execute(
            f"""SELECT chunk_id,received_at FROM waveform_chunks
                WHERE {_KEY} AND samples IS NOT NULL AND received_at<=?
                ORDER BY sequence DESC LIMIT 1""",
            (*self.key, cutoff),
        ).fetchone()

    def _live_end(self, cutoff):
        return self.db.execute(
            """SELECT declared_at FROM waveform_monitoring_ends
               WHERE patient=? AND stream=? AND declared_at<=?""", (*self.scope, cutoff),
        ).fetchone()

    def _open(self, cutoff):
        return self.db.execute(
            f"""SELECT * FROM waveform_delivery_interruptions
                WHERE {_KEY} AND detected_at<=? AND (resolved_at IS NULL OR resolved_at>?)
                ORDER BY detected_at DESC LIMIT 1""",
            (*self.key, cutoff, cutoff),
        ).fetchone()

    @staticmethod
    def _deadline(watch, receipt):
        last = max(watch["started_at"], receipt["received_at"]) if receipt else watch["started_at"]
        return shift(last, watch["timeout_seconds"])

    def due(self, at):
        watch = self.settings()
        if watch is None or watch["started_at"] > at or self._live_end("~") or self._open("~"):
            return False
        return at >= self._deadline(watch, self._receipt("~"))

    def detect(self, at):
        if not self.due(at):
            return None
        watch, receipt = self.settings(), self._receipt("~")
        deadline = self._deadline(watch, receipt)
        chunk_id = receipt["chunk_id"] if receipt else None
        # Include the last unique receipt, so restarts and simultaneous polls
        # agree on one interruption for each period of silence.
        interruption = stable_id("waveform_delivery_interruption", self.key, deadline, chunk_id)
        row = {
            "interruption_id": interruption, "deadline_at": deadline, "detected_at": at,
            "last_chunk_id": chunk_id, "last_chunk_received_at": receipt["received_at"] if receipt else None,
        }
        self.db.execute(
            """INSERT INTO waveform_delivery_interruptions VALUES (?,?,?,?,?,?,?,?,NULL,NULL,NULL)""",
            (interruption, *self.key, row["last_chunk_id"], row["last_chunk_received_at"], deadline, at),
        )
        return row

    def recover(self, at, chunk_id):
        row = self._open("~")
        if row is None:
            return None
        resolved_at = max(at, row["detected_at"])
        self.db.execute(
            """UPDATE waveform_delivery_interruptions SET resolved_at=?,resolution='waveform_received',resumed_chunk_id=?
               WHERE interruption_id=? AND resolved_at IS NULL""", (resolved_at, chunk_id, row["interruption_id"]),
        )
        return dict(row) | {"resolved_at": resolved_at, "resolution": "waveform_received", "resumed_chunk_id": chunk_id}

    def end_monitoring(self, at):
        self.db.execute(
            """UPDATE waveform_delivery_interruptions
               SET resolved_at=max(?,detected_at),resolution='monitoring_ended'
               WHERE patient=? AND stream=? AND resolved_at IS NULL""", (at, *self.scope),
        )

    def view(self, cutoff=None):
        cutoff = now() if cutoff in (None, "~") else cutoff
        watch = self.settings()
        if watch is None or watch["started_at"] > cutoff:
            return None
        receipt, opened, terminal = self._receipt(cutoff), self._open(cutoff), self._live_end(cutoff)
        latest_transition = self.db.execute(
            f"""SELECT CASE WHEN resolved_at<=? THEN resolved_at ELSE detected_at END
                FROM waveform_delivery_interruptions WHERE {_KEY} AND detected_at<=?
                ORDER BY detected_at DESC,interruption_id DESC LIMIT 1""",
            (cutoff, *self.key, cutoff),
        ).fetchone()
        last_received = receipt["received_at"] if receipt else None
        deadline = self._deadline(watch, receipt)
        state = "receiving" if receipt else "waiting_for_data"
        if terminal:
            state = "monitoring_ended"
        elif opened:
            state = "interrupted"
        elif deadline <= cutoff:
            state = "timeout_not_evaluated"
        return {
            "record_id": self.key[-1], "status": state, "timeout_seconds": watch["timeout_seconds"],
            "last_new_chunk_at": last_received, "deadline_at": None if terminal else deadline,
            "interruption_id": opened["interruption_id"] if opened else None,
            "available_at": max(value for value in (
                watch["started_at"], last_received, latest_transition[0] if latest_transition else None,
                terminal["declared_at"] if terminal else None,
            ) if value is not None),
        }

    def interruption(self, interruption_id, cutoff):
        row = self.db.execute(
            """SELECT i.interruption_id,i.last_chunk_id,i.last_chunk_received_at,i.deadline_at,i.detected_at,
                      i.resolved_at,i.resolution,i.resumed_chunk_id,w.timeout_seconds
               FROM waveform_delivery_interruptions i JOIN waveform_watches w USING(patient,stream,record)
               WHERE i.patient=? AND i.stream=? AND i.record=?
                 AND i.interruption_id=? AND i.detected_at<=?""", (*self.key, interruption_id, cutoff),
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        if data["resolved_at"] is not None and data["resolved_at"] > cutoff:
            data.update(resolved_at=None, resolution=None, resumed_chunk_id=None)
        status = {"waveform_received": "recovered", "monitoring_ended": "monitoring_ended"}
        return data | {"patient_id": self.scope[0], "monitoring_context_id": self.scope[1], "record_id": self.key[-1],
                       "status": status.get(data["resolution"], "interrupted"), "time_basis": "availability"}

    def history(self, limit):
        return [dict(row) for row in self.db.execute(
            f"""SELECT interruption_id,last_chunk_id,last_chunk_received_at,deadline_at,detected_at,
                       resolved_at,resolution,resumed_chunk_id FROM waveform_delivery_interruptions
                WHERE {_KEY} ORDER BY detected_at DESC,interruption_id LIMIT ?""",
            (*self.key, limit),
        )]
