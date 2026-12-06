"""Durable Agent task identities and their lifecycle history."""

SQL = """
CREATE TABLE agent_tasks (
    id TEXT PRIMARY KEY, patient TEXT NOT NULL, stream TEXT NOT NULL,
    proposal_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL, body TEXT NOT NULL,
    run_id TEXT REFERENCES runs(id)
);
CREATE TABLE agent_task_transitions (
    task_id TEXT NOT NULL REFERENCES agent_tasks(id), sequence INTEGER NOT NULL,
    status TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY(task_id,sequence)
);
"""
