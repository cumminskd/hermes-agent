"""Regression tests for accountable human-blocked Kanban tasks (#64)."""

import pytest
from pathlib import Path


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


def test_human_block_requires_accountability_metadata(kanban_home):
    with kbc.connect() as conn:
        task = kb.create_task(conn, title="needs input")
        with pytest.raises(ValueError, match="block_owner"):
            kb.block_task(conn, task, reason="need a decision", kind="needs_input")

        assert kb.block_task(
            conn, task, reason="need a decision", kind="needs_input",
            block_owner="alice", block_next_check_at=1_700_000_000,
        )
        stored = kb.get_task(conn, task)
        assert stored.status == "blocked"
        assert stored.block_owner == "alice"
        assert stored.block_next_check_at == 1_700_000_000
        event = kb.list_events(conn, task)[-1]
        assert event.payload["block_owner"] == "alice"
        assert event.payload["block_next_check_at"] == 1_700_000_000

    with kbc.connect() as reopened:
        stored = kb.get_task(reopened, task)
        assert stored.block_owner == "alice"
        assert stored.block_next_check_at == 1_700_000_000


def test_dependency_block_does_not_require_accountability_metadata(kanban_home):
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="upstream")
        child = kb.create_task(conn, title="downstream", parents=(parent,))
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (child,))
        assert kb.block_task(conn, child, reason="waiting", kind="dependency")
        stored = kb.get_task(conn, child)
        assert stored.status == "todo"
        assert stored.block_owner is None
        assert stored.block_next_check_at is None


def test_dependency_wait_clears_prior_human_accountability(kanban_home):
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="upstream", assignee="parent")
        child = kb.create_task(conn, title="downstream", assignee="worker", parents=(parent,))
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (child,))
            conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (child,))
        assert kb.block_task(
            conn, child, reason="need a decision", kind="needs_input",
            block_owner="alice", block_next_check_at=1_700_000_000,
        )
        assert kb.unblock_task(conn, child)
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (child,))

        assert kb.block_task(conn, child, reason="waiting on parent", kind="dependency")
        stored = kb.get_task(conn, child)
        assert stored is not None
        assert stored.status == "todo"
        assert stored.block_owner is None
        assert stored.block_next_check_at is None


def test_dependency_without_open_parent_is_accountable_needs_input(kanban_home):
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="already done")
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (parent,))
        child = kb.create_task(conn, title="downstream", assignee="worker", parents=(parent,))
        with kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (child,))
            conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (child,))

        assert kb.block_task(conn, child, reason="parent is already done", kind="dependency")
        stored = kb.get_task(conn, child)
        assert stored is not None
        assert stored.status == "blocked"
        assert stored.block_kind == "needs_input"
        assert stored.block_owner == "worker"
        assert isinstance(stored.block_next_check_at, int)
        assert stored.block_next_check_at > 0


def test_legacy_blocked_task_remains_readable(kanban_home):
    with kbc.connect() as conn:
        task = kb.create_task(conn, title="legacy")
        conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = ?", (task,))
        stored = kb.get_task(conn, task)
        assert stored.status == "blocked"
        assert stored.block_owner is None
        assert stored.block_next_check_at is None
