"""Keep reviewer-authored revisions separate from automated evidence runs."""

SQL = """
CREATE TABLE agent_task_review_versions (
    task_id TEXT NOT NULL REFERENCES agent_tasks(id),
    revision INTEGER NOT NULL CHECK(revision>=1),
    recorded_at TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(task_id,revision)
);
CREATE INDEX agent_tasks_review_queue ON agent_tasks(patient,stream,status,id);
"""
