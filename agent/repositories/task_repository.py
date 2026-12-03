"""Persist proposal workflow identities and state transitions."""

from dataclasses import asdict

from agent.schema import encode, now


STATES = {
    "created": ("planned",),
    "planned": ("running",),
    "running": ("evidence_available", "needs_review"),
}


class TaskRepository:
    def __init__(self, store):
        self.db = store.db

    def create(self, task):
        self.db.execute("INSERT INTO agent_tasks VALUES (?,?,?,?,?,?,NULL)", (
            task.task_id, *task.scope, task.proposal_id, "created", encode(asdict(task)),
        ))
        self.record_transition(task.task_id, "created")

    def advance(self, task_id, status, *, run_id=None):
        row = self.db.execute("SELECT status FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None or status not in STATES.get(row["status"], ()):
            raise ValueError("invalid task status transition")
        self.db.execute("UPDATE agent_tasks SET status=?,run_id=? WHERE id=?", (status, run_id, task_id))
        self.record_transition(task_id, status)

    def record_transition(self, task_id, status):
        self.db.execute(
            """INSERT INTO agent_task_transitions
               SELECT ?,coalesce(max(sequence),0)+1,?,? FROM agent_task_transitions WHERE task_id=?""",
            (task_id, status, now(), task_id),
        )
