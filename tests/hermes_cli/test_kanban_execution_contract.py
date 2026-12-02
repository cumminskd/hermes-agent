"""Regression coverage for GitHub issue #140's executable worker limits."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli.kanban_execution_contract import (
    enforce_code_execution_contract_from_env,
    enforce_terminal_contract_from_env,
    normalize_execution_contract,
)


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    with kbc.connect() as conn:
        yield conn, home / "kanban.db"


def _claimed_contract_task(conn, workdir: Path, *, max_commands: int = 2):
    contract = {
        "allowed_paths": [str(workdir)],
        "allowed_commands": ["pwd"],
        "max_commands": max_commands,
        "max_concurrency": 1,
        "stop_condition": "Stop after the command budget.",
    }
    task_id = kb.create_task(conn, title="bounded", assignee="worker", execution_contract=contract)
    task = kb.claim_task(conn, task_id)
    assert task is not None and task.current_run_id is not None
    return task_id, task.current_run_id


def _worker_env(monkeypatch, db: Path, task_id: str, run_id: int, contract: str):
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_KANBAN_TASK", task_id)
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))
    monkeypatch.setenv("HERMES_KANBAN_EXECUTION_CONTRACT", contract)


def test_out_of_scope_command_blocks_task_and_records_reason(board, tmp_path, monkeypatch):
    conn, db = board
    task_id, run_id = _claimed_contract_task(conn, tmp_path)
    contract = kb.get_task(conn, task_id).execution_contract
    _worker_env(monkeypatch, db, task_id, run_id, contract)

    reason = enforce_terminal_contract_from_env("pytest -q", workdir=str(tmp_path), background=False)

    assert reason == "command 'pytest' is outside allowed_commands"
    task = kb.get_task(conn, task_id)
    assert task.status == "blocked"
    events = kb.list_events(conn, task_id)
    assert any(e.kind == "blocked" and "execution contract breach" in e.payload["reason"] for e in events)
    assert any(e.kind == "block_worker_termination" for e in events)


def test_command_budget_is_atomic_and_stops_the_worker(board, tmp_path, monkeypatch):
    conn, db = board
    task_id, run_id = _claimed_contract_task(conn, tmp_path, max_commands=1)
    contract = kb.get_task(conn, task_id).execution_contract
    _worker_env(monkeypatch, db, task_id, run_id, contract)

    assert enforce_terminal_contract_from_env("pwd", workdir=str(tmp_path), background=False) is None
    reason = enforce_terminal_contract_from_env("pwd", workdir=str(tmp_path), background=False)

    assert reason == "maximum command count (1) reached; Stop after the command budget."
    assert kb.get_task(conn, task_id).status == "blocked"
    assert [e.kind for e in kb.list_events(conn, task_id)].count("execution_contract_command") == 1


def test_review_default_is_read_only_and_refuses_tests():
    contract = normalize_execution_contract(None, review_default=True)
    assert contract is not None and contract["read_only"] is True
    assert "pytest" not in contract["allowed_commands"]


def test_code_execution_requires_explicit_contract_permission(board, tmp_path, monkeypatch):
    conn, db = board
    task_id, run_id = _claimed_contract_task(conn, tmp_path)
    contract = kb.get_task(conn, task_id).execution_contract
    _worker_env(monkeypatch, db, task_id, run_id, contract)

    assert enforce_code_execution_contract_from_env() == "command 'execute_code' is outside allowed_commands"
    assert kb.get_task(conn, task_id).status == "blocked"


def test_contract_requires_all_bounded_fields():
    with pytest.raises(ValueError, match="requires allowed_paths"):
        normalize_execution_contract({"allowed_paths": []})


def test_worker_context_explains_machine_enforced_contract(board, tmp_path):
    conn, _db = board
    task_id = kb.create_task(conn, title="context", assignee="worker", execution_contract={
        "allowed_paths": [str(tmp_path)], "allowed_commands": ["pwd"], "max_commands": 1,
        "max_concurrency": 1, "stop_condition": "Stop after one command.",
    })

    context = kb.build_worker_context(conn, task_id)

    assert "Execution contract: machine-enforced" in context
    assert "Stop after one command." in context
