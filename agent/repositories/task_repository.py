"""Persist proposal workflow identities and state transitions."""

from dataclasses import asdict
import json

from agent.schema import encode, now


REVIEW_PENDING_STATES = ("evidence_available", "needs_review")
REVIEW_COMPLETION_STATES = ("reviewed", "follow_up_required")


STATES = {
    "created": ("planned",),
    "planned": ("running",),
    "running": REVIEW_PENDING_STATES,
    **{status: REVIEW_COMPLETION_STATES for status in (*REVIEW_PENDING_STATES, *REVIEW_COMPLETION_STATES)},
}


class TaskRepository:
    def __init__(self, store):
        self.db = store.db

    def create(self, task, *, definition):
        self.db.execute("INSERT INTO agent_tasks VALUES (?,?,?,?,?,?,NULL)", (
            task.task_id, *task.scope, task.proposal_id, "created", encode(asdict(task) | {"definition": asdict(definition)}),
        ))
        self.record_transition(task.task_id, "created")

    def advance(self, task_id, status, *, run_id=None):
        row = self.db.execute("SELECT status FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
        if row is None or status not in STATES.get(row["status"], ()):
            raise ValueError("invalid task status transition")
        self.db.execute("UPDATE agent_tasks SET status=?,run_id=coalesce(?,run_id) WHERE id=?", (status, run_id, task_id))
        self.record_transition(task_id, status)

    def record_transition(self, task_id, status):
        self.db.execute(
            """INSERT INTO agent_task_transitions
               SELECT ?,coalesce(max(sequence),0)+1,?,? FROM agent_task_transitions WHERE task_id=?""",
            (task_id, status, now(), task_id),
        )


    def review_queue(self, scope, statuses, limit):
        return [dict(row) for row in self.db.execute(
            """SELECT t.id AS task_id,t.status,t.run_id,t.proposal_id,json_extract(t.body,'$.intent') AS intent,
                      (SELECT coalesce(max(revision),0) FROM agent_task_review_versions v WHERE v.task_id=t.id) AS review_revision,
                      (SELECT min(recorded_at) FROM agent_task_transitions h WHERE h.task_id=t.id) AS created_at
               FROM agent_tasks t
               WHERE t.patient=? AND t.stream=? AND t.status IN (SELECT value FROM json_each(?))
                 AND coalesce(json_extract(t.body,'$.definition.human_review_required'),1)=1
               ORDER BY created_at,t.id LIMIT ?""",
            (*scope, encode(statuses), limit),
        )]

    def evidence_run(self, scope, task_id):
        row = self.db.execute(
            """SELECT t.status,t.body AS task,r.body AS run FROM agent_tasks t
               JOIN runs r ON r.id=t.run_id AND r.patient=t.patient AND r.stream=t.stream
               WHERE t.patient=? AND t.stream=? AND t.id=?""", (*scope, task_id),
        ).fetchone()
        if row is None:
            return None
        task, run = json.loads(row["task"]), json.loads(row["run"])
        run_task = run.get("task", {})
        source_fields = ("task_id", "proposal_id", "patient", "stream", "event_id", "event_version",
                         "snapshot_id", "delivery_record_id", "delivery_interruption_id")
        if task.get("task_id") != task_id or any(task.get(field) != run_task.get(field) for field in source_fields):
            raise ValueError("review task and evidence run disagree")
        return row["status"], task, run

    def review(self, task_id, *, revision=None):
        row = self.db.execute(
            """SELECT body FROM agent_task_review_versions WHERE task_id=?
               AND (? IS NULL OR revision=?) ORDER BY revision DESC LIMIT 1""",
            (task_id, revision, revision),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def scoped_review(self, scope, task_id, revision):
        row = self.db.execute(
            """SELECT v.body FROM agent_task_review_versions v JOIN agent_tasks t ON t.id=v.task_id
               WHERE t.patient=? AND t.stream=? AND v.task_id=? AND v.revision=?""",
            (*scope, task_id, revision),
        ).fetchone()
        return json.loads(row["body"]) if row else None

    def append_review(self, review):
        self.db.execute(
            "INSERT INTO agent_task_review_versions VALUES (?,?,?,?)",
            (review["task_id"], review["review_revision"], review["reviewed_at"], encode(review)),
        )

    def review_history(self, task_id):
        return [json.loads(row["body"]) for row in self.db.execute(
            "SELECT body FROM agent_task_review_versions WHERE task_id=? ORDER BY revision", (task_id,),
        )]

    def task_history(self, task_id):
        return [dict(row) for row in self.db.execute(
            "SELECT sequence,status,recorded_at FROM agent_task_transitions WHERE task_id=? ORDER BY sequence", (task_id,),
        )]
