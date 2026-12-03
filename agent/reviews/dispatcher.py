"""Consume committed internal review jobs through the Agent core."""

from agent.core import Task, run_task


def drain_reviews(store, scope):
    """Run pending reviews outside the window commit, atomically saving each result."""
    while True:
        with store.transaction(write=True):
            job = store.pending_review(scope)
            if job is None:
                return
            run_id = error = None
            try:
                report = run_task(store, Task(*scope, "event", job["anchor"], event_id=job["event_id"], trigger="monitor"))
                run_id = report["run_id"]
                status = report["status"]
            except (ValueError, TypeError, KeyError, RuntimeError) as exc:
                status, error = "needs_review", str(exc)
            store.finish_review(job["event_id"], status, run_id, error)
