"""Read committed record progress and stream-wide consumer positions together."""

import json

from agent.repositories.af_worker_repository import AFWorkerRepository
from agent.repositories.monitoring_end_repository import MonitoringEndRepository
from agent.repositories.projection_repository import ProjectionRepository
from agent.repositories.waveform_delivery_repository import WaveformDeliveryRepository


def stream_progress(store, scope, record):
    with store.transaction():
        registered = store.db.execute(
            "SELECT 1 FROM records WHERE patient=? AND stream=? AND record=?", (*scope, record),
        ).fetchone()
        if not registered:
            return {"patient": scope[0], "stream": scope[1], "record": record, "status": "record_unavailable"}
        journal = store.db.execute(
            "SELECT released_until FROM waveform_journals WHERE patient=? AND stream=? AND record=?", (*scope, record),
        ).fetchone()
        row = store.db.execute(
            """SELECT body FROM windows WHERE patient=? AND stream=? AND record=?
               ORDER BY end DESC, id DESC LIMIT 1""",
            (*scope, record),
        ).fetchone()
        window = json.loads(row["body"]) if row else None
        terminal = MonitoringEndRepository(store, scope).get()
        delivery = WaveformDeliveryRepository(store, scope, record).view()
        projection = ProjectionRepository(store)
        specialty = store.db.execute(
            """SELECT json_extract(body,'$.frontier') FROM specialty_checkpoints
               WHERE patient=? AND stream=? AND record=?""", (*scope, record),
        ).fetchone()
        jobs = AFWorkerRepository(store).jobs(scope)
        worker_fields = (
            "profile_id", "version", "phase", "watermark", "complete", "generation",
            "requested_seq", "processed_seq", "pending_event_start", "pending_event_end", "failed_attempts",
        )
        return {
            "patient": scope[0], "stream": scope[1], "record": record, "status": "available",
            "record_progress": {
                "released_until_sample": journal["released_until"] if journal else None,
                "specialty_through_sample": specialty[0] if specialty else None,
                "last_committed_window": {key: window[key] for key in (
                    "window_id", "sample_start", "sample_end", "end", "processed_at", "time_basis",
                )} if window else None,
                "monitoring_end": dict(terminal) if terminal and terminal["record"] == record else None,
                "waveform_delivery": delivery,
            },
            "stream_progress": {
                "projection_sequence": projection.projection_cursor(scope),
                "af_workers": [{key: job[key] for key in worker_fields} for job in jobs],
            },
        }
