"""Read event versions under the same scope and time cutoffs."""

import json

from agent.events import adapters
from .af_repository import latest_episodes
from .specialty_repository import specialty_episode


class EventRepository:
    def __init__(self, store):
        self.store = store

    def recent(self, scope, until, available_by, *, include_inactive=False):
        operational = [adapters.operational(scope, row)
                       for row in self.store.events(scope, until, 20, available_by)]
        af_rows = latest_episodes(self.store, scope, until, available_by, include_inactive=include_inactive)
        domain = self.time_domain(scope)
        specialty = self.store.db.execute(
            """SELECT e.body FROM specialty_events e
               WHERE e.patient=? AND e.stream=? AND e.decision_watermark<=? AND e.available_at<=?
                 AND NOT EXISTS (
                     SELECT 1 FROM specialty_events newer WHERE newer.event_id=e.event_id AND newer.version>e.version
                     AND newer.decision_watermark<=? AND newer.available_at<=?
                 )
               ORDER BY e.available_at DESC,e.event_id DESC,e.version DESC LIMIT 20""",
            (*scope, until, available_by, until, available_by),
        )
        episodes = operational + [adapters.af(scope, row, domain) for row in af_rows]
        episodes.extend(specialty_episode(row) for row in specialty)
        return sorted(episodes, key=lambda episode: (episode.event_time_start, episode.event_id))

    def get(self, scope, event_id, until, available_by, *, version=None):
        row = self.store.event(scope, event_id, until, available_by, version=version)
        if row is not None:
            return adapters.operational(scope, row)
        row = self.store.db.execute(
            """SELECT body FROM af_episode_versions WHERE patient=? AND stream=? AND event_id=?
               AND decision_watermark<=? AND available_at<=? AND (? IS NULL OR version=?)
               ORDER BY version DESC LIMIT 1""", (*scope, event_id, until, available_by, version, version),
        ).fetchone()
        if row:
            return adapters.af(scope, json.loads(row["body"]), self.time_domain(scope))
        row = self.store.db.execute(
            """SELECT body FROM specialty_events WHERE patient=? AND stream=? AND event_id=?
               AND decision_watermark<=? AND available_at<=? AND (? IS NULL OR version=?)
               ORDER BY version DESC LIMIT 1""", (*scope, event_id, until, available_by, version, version),
        ).fetchone()
        return specialty_episode(row) if row else None

    def history(self, scope, event_id, until, available_by, *, limit=20, before_version=None):
        """Page visible committed event revisions in descending version order."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("event history limit must be between 1 and 100")
        if before_version is not None and (type(before_version) is not int or before_version < 1):
            raise ValueError("before-version must be a positive integer")
        bound = (*scope, event_id, until, available_by, before_version, before_version, limit + 1)
        with self.store.transaction():
            operational = self.store.db.execute(
                """SELECT h.body, h.event_version, w.processed, w.body AS window_body
                   FROM events e JOIN event_history h ON h.event_id=e.id
                   JOIN windows w ON w.id=h.window_id
                   WHERE e.patient=? AND e.stream=? AND e.id=? AND w.end<=? AND w.processed<=?
                     AND (? IS NULL OR h.event_version<?)
                   ORDER BY h.event_version DESC LIMIT ?""", bound,
            ).fetchall()
            if operational:
                events = [adapters.operational(scope, json.loads(row["body"]) | {
                    "event_version": row["event_version"], "available_at": row["processed"],
                    "time_domain": json.loads(row["window_body"])["time_basis"],
                }) for row in operational]
            else:
                af = self.store.db.execute(
                    """SELECT body FROM af_episode_versions
                       WHERE patient=? AND stream=? AND event_id=? AND decision_watermark<=? AND available_at<=?
                         AND (? IS NULL OR version<?) ORDER BY version DESC LIMIT ?""", bound,
                ).fetchall()
                if af:
                    domain = self.time_domain(scope)
                    events = [adapters.af(scope, json.loads(row["body"]), domain) for row in af]
                else:
                    specialty = self.store.db.execute(
                        """SELECT body FROM specialty_events
                           WHERE patient=? AND stream=? AND event_id=? AND decision_watermark<=? AND available_at<=?
                             AND (? IS NULL OR version<?) ORDER BY version DESC LIMIT ?""", bound,
                    ).fetchall()
                    events = [specialty_episode(row) for row in specialty]
        page = events[:limit]
        return {"event_id": event_id, "event_time_cutoff": until, "knowledge_cutoff": available_by,
                "versions": [event.to_dict() for event in page],
                "next_before_version": page[-1].event_version if len(events) > limit else None}

    def time_domain(self, scope):
        row = self.store.db.execute("SELECT time_basis FROM streams WHERE patient=? AND stream=?", scope).fetchone()
        return row["time_basis"] if row else None
