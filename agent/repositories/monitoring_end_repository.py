"""Store a declared monitoring endpoint and independent consumer receipts."""

from agent.schema import now


WAVEFORM_PRODUCER_SUFFIX = ":waveform-journal"


class MonitoringEndRepository:
    def __init__(self, store, scope):
        self.db = store.db
        self.scope = scope

    def get(self):
        return self.db.execute(
            "SELECT * FROM waveform_monitoring_ends WHERE patient=? AND stream=?", self.scope,
        ).fetchone()

    def declare(self, record, sample_end, event_time):
        self.db.execute(
            "INSERT INTO waveform_monitoring_ends VALUES (?,?,?,?,?,?,NULL)",
            (*self.scope, record, sample_end, event_time, now()),
        )

    def mark_waveform_ready(self, end):
        ready_at = now()
        changed = self.db.execute(
            """UPDATE waveform_monitoring_ends SET ready_at=?
               WHERE patient=? AND stream=? AND record=? AND ready_at IS NULL""",
            (ready_at, *self.scope, end["record"]),
        ).rowcount
        if changed:
            self._request_af("monitoring_end", end["record"], end["event_time"], ready_at)
            return ready_at
        return None

    def mark_rhythm_ready(self, end, record, producer, version):
        ready_at = now()
        changed = self.db.execute(
            "INSERT OR IGNORE INTO waveform_rhythm_ends VALUES (?,?,?,?,?,?)",
            (*self.scope, record, producer, version, ready_at),
        ).rowcount
        if changed:
            self._request_af("rhythm_end", producer, end["event_time"], ready_at)

    def ready_for_af(self, end, profile):
        if not end or end["ready_at"] is None:
            return False
        producers = profile.allowed_producers
        if profile.producer:
            producers = ((profile.producer, profile.producer_version),)
        for producer, version in producers:
            if producer.endswith(WAVEFORM_PRODUCER_SUFFIX) and self.db.execute(
                """SELECT 1 FROM waveform_journals j
                   WHERE j.patient=? AND j.stream=? AND json_extract(j.settings,'$.lead')='I'
                     AND json_extract(j.settings,'$.fs')=200 AND json_extract(j.settings,'$.width_samples')=2000
                     AND json_extract(j.settings,'$.step_samples')=1000
                     AND json_extract(j.settings,'$.unit') IN ('mV','uV','V')
                     AND EXISTS (SELECT 1 FROM windows w WHERE w.patient=j.patient AND w.stream=j.stream AND w.record=j.record)
                     AND NOT EXISTS (SELECT 1 FROM waveform_rhythm_ends r
                         WHERE r.patient=j.patient AND r.stream=j.stream AND r.record=j.record
                           AND r.producer=? AND r.producer_version=?)
                   LIMIT 1""",
                (*self.scope, producer, version),
            ).fetchone() is not None:
                return False
        return True

    def _request_af(self, kind, source, event_time, available_at):
        self.db.execute(
            """INSERT INTO af_runtime_inputs(patient,stream,kind,source_ref,event_start,event_end,available_at)
               SELECT ?,?,?,?,?,?,?
               WHERE EXISTS (SELECT 1 FROM windows WHERE patient=? AND stream=?)
                 AND EXISTS (SELECT 1 FROM af_worker_subscriptions WHERE patient=? AND stream=?)""",
            (*self.scope, kind, source, event_time, event_time, available_at, *self.scope, *self.scope),
        )
