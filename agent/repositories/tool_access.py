"""Enforce read access and cooperative deadlines for registered SQLite tools."""

from contextlib import contextmanager
from contextvars import ContextVar
import sqlite3


_READ_ACTIONS = frozenset({
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33),
})
_current_deadline = ContextVar("tool_deadline", default=None)


class ToolDeadlineExceeded(TimeoutError):
    """The active tool or its enclosing task exhausted its execution budget."""


def check_tool_deadline():
    expired = _current_deadline.get()
    if expired is not None and expired():
        raise ToolDeadlineExceeded("tool execution exceeded its deadline")


def _authorize(operation, *_):
    return sqlite3.SQLITE_OK if operation in _READ_ACTIONS else sqlite3.SQLITE_DENY


def _authorize_store(*_):
    return sqlite3.SQLITE_OK


@contextmanager
def tool_read_access(db, expired):
    """Execute against the existing transaction and cancel long SQLite statements."""
    busy_timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    db.execute("PRAGMA busy_timeout = 0")
    token = _current_deadline.set(expired)
    db.set_authorizer(_authorize)
    db.set_progress_handler(expired, 1000)
    try:
        check_tool_deadline()
        yield
        check_tool_deadline()
    except sqlite3.OperationalError as exc:
        if expired():
            raise ToolDeadlineExceeded("tool execution exceeded its deadline") from exc
        raise
    finally:
        db.set_progress_handler(None, 0)
        db.set_authorizer(_authorize_store)
        _current_deadline.reset(token)
        db.execute(f"PRAGMA busy_timeout = {busy_timeout}")
