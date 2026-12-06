"""Exercise enforced tool contracts through the shared query entry point."""

from dataclasses import replace
import json
import sqlite3

from agent.cli import main
from agent.core import executor
from agent.core.executor import Executor
from agent.core.plan_schema import Plan, PlanStep
from agent.core.contracts import Task, ToolResult
from agent.reactive.pipeline import query_state
from agent.repositories.sqlite_state_repository import StateStore
from agent.repositories.tool_access import tool_read_access
from agent.tools.registry import TOOLS


ANCHOR = "2025-01-01T00:00:00Z"
LATEST = "get_latest_window"


def test_sqlite_json_table_is_readable_on_a_fresh_guarded_connection(tmp_path):
    path = tmp_path / "tool-access.sqlite3"
    with StateStore(path) as store:
        with tool_read_access(store.db, lambda: False):
            assert [row[0] for row in store.db.execute("SELECT value FROM json_each(?)", ('[1, 2]',))] == [1, 2]


def test_retries_only_a_transient_lock_under_one_evidence_cutoff(tmp_path, monkeypatch):
    cutoffs = []

    def read(store, task):
        cutoffs.append(task.available_by)
        if len(cutoffs) == 1:
            raise sqlite3.OperationalError("database is locked")
        return ToolResult(None, ())

    monkeypatch.setitem(TOOLS, LATEST, replace(TOOLS[LATEST], execute=read))
    with StateStore(tmp_path / "state.db") as store:
        report = query_state(store, "patient", "stream", "latest", until=ANCHOR)
        trace = report["trace"][0]
        assert trace["status"] == "unavailable"
        assert [attempt["status"] for attempt in trace["calls"]] == ["failed", "unavailable"]
        assert trace["calls"][0]["retryable"]
        assert cutoffs == [report["knowledge_cutoff"]] * 2
        assert report["result"] is None
        assert json.loads(store.db.execute("SELECT body FROM runs").fetchone()[0]) == json.loads(json.dumps(report))


def test_running_sql_is_interrupted_and_audit_transaction_remains_writable(tmp_path, monkeypatch):
    def read(store, task):
        store.db.execute("""WITH RECURSIVE sequence(x) AS (
            SELECT 0 UNION ALL SELECT x + 1 FROM sequence WHERE x < 100000000
        ) SELECT sum(x) FROM sequence""").fetchone()
        raise AssertionError("long query must be interrupted")

    monkeypatch.setitem(TOOLS, LATEST, replace(TOOLS[LATEST], execute=read, timeout_s=0.02))
    with StateStore(tmp_path / "state.db") as store:
        before = store.db.execute("PRAGMA busy_timeout").fetchone()[0]
        report = query_state(store, "patient", "stream", "latest", until=ANCHOR)
        assert report["trace"][0]["status"] == "timeout"
        assert report["completion_issues"] == ["tool_timeout"]
        assert len(report["trace"][0]["calls"]) == 1
        assert store.db.execute("PRAGMA busy_timeout").fetchone()[0] == before
        assert store.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_rejects_tool_writes_and_invalid_output_before_accepting_evidence(tmp_path, monkeypatch):
    def write(store, task):
        store.db.execute("INSERT INTO streams VALUES ('unexpected', 'stream', '{}', 'replay')")
        return ToolResult(None, ())

    def malformed(store, task):
        return ToolResult({"window_id": "fabricated", "measurement": []}, ())

    with StateStore(tmp_path / "state.db") as store:
        original = TOOLS[LATEST]
        monkeypatch.setitem(TOOLS, LATEST, replace(original, execute=write))
        written = query_state(store, "patient", "stream", "latest", until=ANCHOR)
        assert written["completion_issues"] == ["tool_permission_denied"]
        assert store.db.execute("SELECT COUNT(*) FROM streams").fetchone()[0] == 0

        monkeypatch.setitem(TOOLS, LATEST, replace(original, execute=malformed))
        invalid = query_state(store, "patient", "stream", "latest", until=ANCHOR)
        assert invalid["trace"][0]["status"] == "failed"
        assert invalid["trace"][0]["error"] == "invalid tool output fields"
        assert len(invalid["trace"][0]["calls"]) == 1 and invalid["result"] is None

        monkeypatch.setitem(TOOLS, LATEST, replace(original, execute=write, requires_approval=True))
        restricted = query_state(store, "patient", "stream", "latest", until=ANCHOR)
        assert restricted["completion_issues"] == ["tool_not_permitted"]
        assert restricted["trace"][0]["calls"] == []

        task = Task("patient", "stream", "latest", ANCHOR)
        wrong_intent = Executor(store, task).execute(Plan((PlanStep("state", "get_pinned_state"),)))
        assert wrong_intent[0]["status"] == "invalid_input"
        assert wrong_intent[0]["calls"] == []


def test_tool_specifications_report_input_contract_without_creating_database(tmp_path, capsys):
    path = tmp_path / "state.db"
    assert main(["--db", str(path), "tool-specs", "--intent", "trend"]) == 0
    registry = {item["name"]: item for item in json.loads(capsys.readouterr().out)}
    assert set(registry) == {"get_hr_trend", LATEST}
    assert registry["get_hr_trend"]["input_schema"]["required_fields"]["since"] == "str"
    assert registry["get_hr_trend"]["output_schema"]["required_record_fields"]["rr_summary"] == "dict"
    assert not path.exists()


def test_expired_task_budget_does_not_start_a_tool(tmp_path, monkeypatch):
    def invalid_execution(*args):
        raise AssertionError("an expired task must not dispatch a tool")

    monkeypatch.setattr(executor, "TASK_TIMEOUT_S", 0.0)
    monkeypatch.setitem(TOOLS, LATEST, replace(TOOLS[LATEST], execute=invalid_execution))
    with StateStore(tmp_path / "state.db") as store:
        report = query_state(store, "patient", "stream", "latest", until=ANCHOR)
        assert report["completion_issues"] == ["task_timeout"]
        assert report["trace"][0]["calls"] == []


def test_trend_profile_routes_recoverable_gaps_and_records_unmet_requirements(tmp_path, monkeypatch):
    since = "2024-12-31T23:00:00Z"

    def fail(*args):
        raise RuntimeError("tool failed")

    with StateStore(tmp_path / "state.db") as store:
        unavailable = query_state(store, "patient", "stream", "trend", since=since, until=ANCHOR)
        assert unavailable["completion"]["reason"] == "evidence_incomplete"
        assert unavailable["completion"]["replans"] == 1
        assert unavailable["trace"][1]["tool"] == LATEST
        assert unavailable["trace"][1]["role"] == "context_only"
        assert unavailable["result"] is None

        original = TOOLS["get_hr_trend"]
        monkeypatch.setitem(TOOLS, "get_hr_trend", replace(original, execute=fail))
        failed = query_state(store, "patient", "stream", "trend", since=since, until=ANCHOR)
        assert failed["completion"]["reason"] == "tool_failed"
        assert failed["completion"]["replans"] == 0

        monkeypatch.setitem(TOOLS, "get_hr_trend", original)
        monkeypatch.setattr(executor, "verify", lambda *args: ([], [{"evidence_type": "physiological_observation"}]))
        unverified = query_state(store, "patient", "stream", "trend", since=since, until=ANCHOR)
        assert unverified["trace"][0]["status"] == "success"
        assert unverified["status"] == "needs_review"
        assert unverified["result"] is None
        assert unverified["completion_issues"] == ["required_evidence_missing"]
        assert unverified["completion"]["requirements"][0]["status"] == "missing"
