"""Read event versions under the same scope and time cutoffs."""

import json

from agent.events import adapters
from .af_repository import latest_episodes


class EventRepository:
    def __init__(self, store):
        self.store = store

    def recent(self, scope, until, available_by, *, include_inactive=False):
        operational = [adapters.operational(scope, row)
                       for row in self.store.events(scope, until, 20, available_by)]
        af_rows = latest_episodes(self.store, scope, until, available_by, include_inactive=include_inactive)
        domain = self.time_domain(scope)
        episodes = operational + [adapters.af(scope, row, domain) for row in af_rows]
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
        return adapters.af(scope, json.loads(row["body"]), self.time_domain(scope)) if row else None

    def time_domain(self, scope):
        row = self.store.db.execute("SELECT time_basis FROM streams WHERE patient=? AND stream=?", scope).fetchone()
        return row["time_basis"] if row else None
