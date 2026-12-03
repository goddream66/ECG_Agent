"""Reactive query entry point sharing the common Agent core."""

from agent.core import Task, run_task
from agent.schema import now


def query_state(store, patient, stream, intent, *, until=None, since=None, event_id=None,
                available_by=None, state_mode="reconstructed"):
    task = Task(patient, stream, intent, until or now(), since, event_id,
                available_by=available_by, state_mode=state_mode)
    with store.transaction(write=True):
        return run_task(store, task)
