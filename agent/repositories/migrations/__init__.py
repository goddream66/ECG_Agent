"""Ordered, atomic migrations for the local state database."""

from dataclasses import dataclass
import sqlite3

CURRENT_VERSION = 13


class MigrationError(RuntimeError):
    """A database cannot be used safely by this version of the application."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    scripts: tuple[str, ...]


def apply_script(db, script):
    start = 0
    for index, char in enumerate(script, 1):
        if char == ";" and sqlite3.complete_statement(script[start:index]):
            db.execute(script[start:index])
            start = index
    if script[start:].strip():
        raise MigrationError("incomplete SQL statement in migration")


def migrate(db, migrations):
    db.execute("BEGIN IMMEDIATE")
    try:
        has_legacy = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='state_repository_schema'"
        ).fetchone()
        legacy = db.execute("SELECT version FROM state_repository_schema WHERE id=1").fetchone() if has_legacy else None
        header = db.execute("PRAGMA user_version").fetchone()[0]
        if header > CURRENT_VERSION or (legacy and legacy[0] > CURRENT_VERSION):
            raise MigrationError("database schema is newer than supported")
        db.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        applied = [(row[0], row[1]) for row in db.execute(
            "SELECT version,name FROM schema_migrations ORDER BY version")]
        expected = [(migration.version, migration.name) for migration in migrations]
        if expected != [(i, name) for i, (_, name) in enumerate(expected, 1)] or len(expected) != CURRENT_VERSION:
            raise MigrationError("invalid runtime migration sequence")
        if applied != expected[:len(applied)] or header != len(applied):
            raise MigrationError("database version and migration history disagree")
        if applied and (not legacy or legacy[0] != header):
            raise MigrationError("database schema marker and history disagree")
        if not applied and legacy and legacy[0] != 1:
            raise MigrationError("unsupported untracked legacy database version")
        for migration in migrations[len(applied):]:
            for sql in migration.scripts:
                apply_script(db, sql)
            db.execute("INSERT INTO schema_migrations(version,name) VALUES (?,?)",
                       (migration.version, migration.name))
            db.execute("UPDATE state_repository_schema SET version=? WHERE id=1", (migration.version,))
            db.execute(f"PRAGMA user_version = {migration.version}")
        db.commit()
    except BaseException:
        db.rollback()
        raise
