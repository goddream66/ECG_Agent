"""Buffer missing sources and reconcile rhythm revisions after dependencies commit."""

from dataclasses import asdict
import json

from agent.processing.observations import RhythmObservation
from agent.schema import encode, now
from .af_repository import import_observation


class RhythmIngress:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def submit(self, scope, observation):
        body = encode(asdict(observation))
        identity = observation.observation_id
        prior = self.db.execute(
            "SELECT patient,stream,body FROM rhythm_ingress WHERE observation_id=?", (identity,),
        ).fetchone()
        if prior:
            if tuple(prior) != (*scope, body):
                raise ValueError("conflicting buffered rhythm observation ID")
            return False
        if observation.supersedes and self.has_cycle(identity, observation.supersedes):
            raise ValueError("rhythm revision dependencies contain a cycle")
        self.db.execute(
            """INSERT INTO rhythm_ingress(observation_id,patient,stream,window_id,supersedes,body,submitted_at,status)
               VALUES (?,?,?,?,?,?,?,'pending')""",
            (identity, *scope, observation.window_id, observation.supersedes, body, now()),
        )
        return True

    def has_cycle(self, identity, predecessor):
        return self.db.execute(
            """WITH RECURSIVE ancestors(id) AS (
                   SELECT ?
                   UNION
                   SELECT i.supersedes FROM ancestors a JOIN rhythm_ingress i ON a.id=i.observation_id
                   WHERE i.supersedes IS NOT NULL
               ) SELECT 1 FROM ancestors WHERE id=?""",
            (predecessor, identity),
        ).fetchone() is not None

    def drain(self, scope, *, limit=256):
        if not self.db.in_transaction:
            raise RuntimeError("rhythm ingress requires a write transaction")
        counts = {"committed": 0, "conflicts": 0}
        while counts["committed"] + counts["conflicts"] < limit:
            remaining = limit - counts["committed"] - counts["conflicts"]
            rows = self.ready(scope, remaining)
            if not rows:
                break
            for row in rows:
                status, error = "committed", None
                try:
                    if row["parent_rejected"]:
                        raise ValueError("a required rhythm predecessor was rejected")
                    import_observation(self.store, scope, RhythmObservation(**json.loads(row["body"])))
                except ValueError as exc:
                    status, error = "conflict", str(exc)
                self.db.execute(
                    """UPDATE rhythm_ingress SET status=?,processed_at=?,last_error=?
                       WHERE observation_id=?""", (status, now(), error, row["observation_id"]),
                )
                counts["committed" if status == "committed" else "conflicts"] += 1
        return counts

    def ready(self, scope, limit):
        return self.db.execute(
            """SELECT i.observation_id,i.body,coalesce(parent.status='conflict',0) AS parent_rejected
               FROM rhythm_ingress i JOIN windows w ON w.id=i.window_id
               LEFT JOIN rhythm_ingress parent ON parent.observation_id=i.supersedes
               LEFT JOIN rhythm_observations saved ON saved.id=i.supersedes
               WHERE i.patient=? AND i.stream=? AND i.status='pending'
                 AND (i.supersedes IS NULL OR saved.id IS NOT NULL OR parent.status='conflict'
                      OR w.patient!=i.patient OR w.stream!=i.stream)
               ORDER BY i.seq LIMIT ?""", (*scope, limit),
        ).fetchall()

    def counts(self, scope):
        counts = dict.fromkeys(("pending", "committed", "conflict"), 0)
        counts.update({row["status"]: row["count"] for row in self.db.execute(
            "SELECT status,count(*) count FROM rhythm_ingress WHERE patient=? AND stream=? GROUP BY status", scope,
        )})
        return counts

    def conflicts(self, scope):
        return [dict(row) for row in self.db.execute(
            """SELECT observation_id,window_id,last_error FROM rhythm_ingress
               WHERE patient=? AND stream=? AND status='conflict' ORDER BY seq DESC LIMIT 20""", scope,
        )]
