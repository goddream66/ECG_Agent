"""Register whole rehabilitation context versions with an as-of timestamp."""

import json

from agent.schema import encode, now


class RehabContextRepository:
    def __init__(self, store):
        self.db = store.db

    def add(self, scope, session_id, version, document):
        body = encode(document)
        key = (*scope, session_id, version)
        self.db.execute(
            """INSERT OR IGNORE INTO rehab_context_versions
               (patient, stream, session_id, version, available_at, body) VALUES (?,?,?,?,?,?)""",
            (*key, now(), body),
        )
        row = self.db.execute(
            """SELECT body, available_at FROM rehab_context_versions
               WHERE patient=? AND stream=? AND session_id=? AND version=?""", key,
        ).fetchone()
        if row["body"] != body:
            raise ValueError("rehabilitation context version already has different content")
        return {"session_id": session_id, "version": version, "available_at": row["available_at"]}

    def as_of(self, scope, session_id, cutoff):
        row = self.db.execute(
            """SELECT body FROM rehab_context_versions
               WHERE patient=? AND stream=? AND session_id=? AND available_at<=?
               ORDER BY available_at DESC, rowid DESC LIMIT 1""", (*scope, session_id, cutoff),
        ).fetchone()
        return json.loads(row["body"]) if row else None
