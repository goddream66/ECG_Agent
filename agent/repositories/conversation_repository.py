"""Store scoped dialogue turns and verified references to existing task runs."""

import json


class ConversationRepository:
    def __init__(self, store):
        self.db = store.db

    def validate_scope(self, scope, thread_id):
        if not isinstance(thread_id, str) or not 1 <= len(thread_id) <= 128 or thread_id != thread_id.strip():
            raise ValueError("invalid conversation thread ID")
        row = self.db.execute(
            "SELECT patient, stream FROM conversation_threads WHERE thread_id=?", (thread_id,),
        ).fetchone()
        if row is not None and tuple(row) != scope:
            raise ValueError("conversation thread is outside the requested scope")

    def head(self, thread_id):
        return self.db.execute(
            "SELECT max(sequence) FROM conversation_turns WHERE thread_id=?", (thread_id,),
        ).fetchone()[0]

    def last_alert(self, thread_id):
        row = self.db.execute(
            """SELECT t.alert_id, t.alert_version, r.body FROM conversation_turns t
               JOIN runs r ON r.id=t.run_id WHERE t.thread_id=? AND t.alert_id IS NOT NULL
               ORDER BY t.sequence DESC LIMIT 1""", (thread_id,),
        ).fetchone()
        if row is None:
            return None
        report = json.loads(row["body"])
        return row["alert_id"], row["alert_version"], report["until"], report["knowledge_cutoff"]

    def append(self, scope, thread_id, question, report, *, alert=None):
        self.db.execute(
            "INSERT OR IGNORE INTO conversation_threads VALUES (?,?,?)", (thread_id, *scope),
        )
        self.validate_scope(scope, thread_id)
        self.db.execute(
            """INSERT INTO conversation_turns(thread_id, run_id, question, alert_id, alert_version)
               VALUES (?,?,?,?,?)""",
            (thread_id, report["run_id"], question, alert["alert_id"] if alert else None,
             alert["alert_version"] if alert else None),
        )

    def history(self, scope, thread_id, *, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("conversation history limit must be between 1 and 100")
        self.validate_scope(scope, thread_id)
        rows = self.db.execute(
            """SELECT t.question, t.run_id, r.recorded, r.body FROM conversation_turns t
               JOIN runs r ON r.id=t.run_id WHERE t.thread_id=? AND r.patient=? AND r.stream=?
               ORDER BY t.sequence DESC LIMIT ?""", (thread_id, *scope, limit),
        ).fetchall()
        turns = []
        for row in reversed(rows):
            run = json.loads(row["body"])
            turns.append({"question": row["question"], "run_id": row["run_id"], "recorded_at": row["recorded"],
                          **{key: run[key] for key in ("intent", "answer", "status", "until", "knowledge_cutoff")}})
        return turns
