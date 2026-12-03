import sqlite3
from contextlib import closing

import pytest

from agent.repositories.af_repository import DDL as AF_DDL
from agent.repositories.migrations import CURRENT_VERSION, Migration, MigrationError, migrate
from agent.repositories.projection_repository import DDL as PROJECTION_DDL
from agent.repositories.rule_repository import DDL as RULE_DDL
from agent.repositories.sqlite_state_repository import DDL, StateStore
from agent.schema import encode, shift


START = "2026-01-01T00:00:00.000000+00:00"


def test_legacy_store_backfills_operational_versions_and_reopens(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(DDL + PROJECTION_DDL + AF_DDL + RULE_DDL)
        db.execute("INSERT INTO events VALUES ('event', 'p', 's', 'signal_unusable', ?, 'active', '{}')", (START,))
        for i, status in enumerate(("candidate", "active"), 1):
            end = shift(START, i * 10)
            window_id = f"window-{i}"
            db.execute("INSERT INTO windows VALUES (?, 'p', 's', 'r', ?, ?, ?, 'hash', ?, 0, 0, 0, 0, ?)",
                       (window_id, START, end, end, START, encode({"time_basis": "replay"})))
            db.execute("INSERT INTO event_history VALUES ('event', ?, ?, ?)",
                       (window_id, status, encode({"event_id": "event", "status": status})))
        db.execute("INSERT INTO alerts VALUES ('event', ?)", (encode({
            "created_at": shift(START, 20), "observed_until": shift(START, 20),
            "window_id": "window-2", "channel": "internal_research_log",
        }),))
        db.commit()
    for _ in range(2):
        with StateStore(path) as store:
            assert store.db.execute("PRAGMA user_version").fetchone()[0] == CURRENT_VERSION
            assert [row[0] for row in store.db.execute("SELECT version FROM schema_migrations ORDER BY version")] \
                == list(range(1, CURRENT_VERSION + 1))
            snapshot = store.event(("p", "s"), "event", shift(START, 30), shift(START, 10))
            assert (snapshot["status"], snapshot["event_version"]) == ("candidate", 1)
            assert [row[0] for row in store.db.execute(
                "SELECT event_version FROM operational_event_outbox ORDER BY event_version",
            )] == [1, 2]
            alert = store.db.execute(
                "SELECT alert_id,alert_version FROM alert_versions",
            ).fetchone()
            assert tuple(alert) == ("operational:event", 1)


def test_migration_rollback_and_future_version_guard(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.executescript(PROJECTION_DDL)
        with pytest.raises(sqlite3.OperationalError):
            migrate(db, (
                Migration(1, "initial", ("CREATE TABLE transient (id INT);",)),
                Migration(2, "failed", ("CREATE TABLE other (id INT); invalid statement;",)),
                *(Migration(version, f"future-{version}", ())
                  for version in range(3, CURRENT_VERSION + 1)),
            ))
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("SELECT version FROM state_repository_schema").fetchone()[0] == 1
        assert not db.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('transient','other','schema_migrations')",
        ).fetchall()
        db.execute("UPDATE state_repository_schema SET version=999")
    with pytest.raises(MigrationError, match="newer"):
        StateStore(path)
