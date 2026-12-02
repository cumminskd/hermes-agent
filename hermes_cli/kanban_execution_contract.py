"""Executable limits for dispatcher-owned Kanban workers.

The task brief explains *what* to do; this module provides the small set of
machine-enforced limits which stop a worker drifting beyond it.  It is not a
sandbox against a hostile local process.  It is the guard at Hermes's normal
terminal-tool boundary, where an accidental extra investigation is stopped,
recorded and handed back to the board.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Any


READ_ONLY_COMMANDS = frozenset({"cat", "find", "git", "head", "ls", "pwd", "rg", "sed", "tail", "which"})
READ_ONLY_GIT_SUBCOMMANDS = frozenset({"branch", "diff", "log", "rev-parse", "show", "status"})
_SHELL_CONTROL = re.compile(r"(?:&&|\|\||[;|`]|\$\()")


def normalize_execution_contract(value: Any, *, review_default: bool = False) -> dict[str, Any] | None:
    """Validate and canonicalise persisted task execution limits.

    The first implementation deliberately supports one foreground command at
    a time: a single Kanban worker is a single ownership boundary.  Background
    processes are therefore refused under a contract instead of becoming
    untracked parallel work.
    """
    if value is None or value == "":
        if not review_default:
            return None
        value = {
            "allowed_paths": [],
            "allowed_commands": sorted(READ_ONLY_COMMANDS),
            "max_commands": 20,
            "max_concurrency": 1,
            "stop_condition": "Stop after read-only evidence is gathered; do not run tests or edit files.",
            "read_only": True,
        }
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("execution_contract must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("execution_contract must be an object")
    required = {"allowed_paths", "allowed_commands", "max_commands", "max_concurrency", "stop_condition"}
    unknown = set(value) - (required | {"read_only"})
    missing = required - set(value)
    if unknown or missing:
        raise ValueError("execution_contract requires allowed_paths, allowed_commands, max_commands, max_concurrency, and stop_condition")
    paths, commands = value["allowed_paths"], value["allowed_commands"]
    if not isinstance(paths, list) or not all(isinstance(path, str) and path for path in paths):
        raise ValueError("execution_contract.allowed_paths must be a list of non-empty paths")
    if not isinstance(commands, list) or not commands or not all(isinstance(command, str) and command for command in commands):
        raise ValueError("execution_contract.allowed_commands must be a non-empty list")
    if not isinstance(value["max_commands"], int) or value["max_commands"] < 1:
        raise ValueError("execution_contract.max_commands must be a positive integer")
    if value["max_concurrency"] != 1:
        raise ValueError("execution_contract.max_concurrency currently must be 1 for a single worker")
    if not isinstance(value["stop_condition"], str) or not value["stop_condition"].strip():
        raise ValueError("execution_contract.stop_condition is required")
    if "read_only" in value and not isinstance(value["read_only"], bool):
        raise ValueError("execution_contract.read_only must be boolean")
    return {
        "allowed_paths": [str(Path(path).expanduser()) for path in paths],
        "allowed_commands": sorted(set(commands)),
        "max_commands": value["max_commands"],
        "max_concurrency": 1,
        "stop_condition": value["stop_condition"].strip(),
        "read_only": bool(value.get("read_only", False)),
    }


def serialise_execution_contract(value: Any, *, review_default: bool = False) -> str | None:
    contract = normalize_execution_contract(value, review_default=review_default)
    return json.dumps(contract, sort_keys=True) if contract is not None else None


def _command_parts(command: str) -> list[str]:
    if _SHELL_CONTROL.search(command):
        raise ValueError("shell composition is not permitted by this task contract")
    try:
        return shlex.split(command)
    except ValueError as exc:
        raise ValueError("command cannot be parsed under this task contract") from exc


def _violation(contract: dict[str, Any], command: str, workdir: str | None, background: bool) -> str | None:
    if background:
        return "background commands are not permitted by this single-worker task contract"
    try:
        parts = _command_parts(command)
    except ValueError as exc:
        return str(exc)
    if not parts:
        return "empty command is not permitted"
    executable = Path(parts[0]).name
    if executable not in contract["allowed_commands"]:
        return f"command {executable!r} is outside allowed_commands"
    if contract["read_only"]:
        if executable not in READ_ONLY_COMMANDS:
            return f"command {executable!r} is not read-only"
        if executable == "git" and (len(parts) < 2 or parts[1] not in READ_ONLY_GIT_SUBCOMMANDS):
            return "only read-only git subcommands are permitted"
    if contract["allowed_paths"] and workdir:
        resolved = Path(workdir).expanduser().resolve()
        allowed = [Path(path).expanduser().resolve() for path in contract["allowed_paths"]]
        if not any(resolved == path or path in resolved.parents for path in allowed):
            return f"workdir {str(resolved)!r} is outside allowed_paths"
    return None


def enforce_terminal_contract_from_env(command: str, *, workdir: str | None, background: bool) -> str | None:
    """Return a refusal reason and block the owned task, or reserve the call.

    Each accepted command creates a durable event.  The transaction makes the
    command budget race-safe; a breach blocks the task and reuses the normal
    #139 worker-termination path.
    """
    raw = os.environ.get("HERMES_KANBAN_EXECUTION_CONTRACT")
    task_id, run_id, db = (os.environ.get("HERMES_KANBAN_TASK"), os.environ.get("HERMES_KANBAN_RUN_ID"), os.environ.get("HERMES_KANBAN_DB"))
    if not raw or not task_id or not run_id or not db:
        return None
    try:
        contract = normalize_execution_contract(raw)
        assert contract is not None
        expected_run_id = int(run_id)
    except (AssertionError, ValueError) as exc:
        return f"invalid execution contract: {exc}"
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing
    with connect_closing(Path(db)) as conn:
        reason = _violation(contract, command, workdir, background)
        if reason is None:
            with kb.write_txn(conn):
                row = conn.execute(
                    "SELECT COUNT(*) FROM task_events WHERE task_id=? AND run_id=? AND kind='execution_contract_command'",
                    (task_id, expected_run_id),
                ).fetchone()
                if int(row[0]) >= contract["max_commands"]:
                    reason = f"maximum command count ({contract['max_commands']}) reached; {contract['stop_condition']}"
                else:
                    kb._append_event(conn, task_id, "execution_contract_command", {
                        "command": command[:500], "workdir": workdir, "budget": contract["max_commands"],
                    }, run_id=expected_run_id)
        if reason is not None:
            kb.block_task(
                conn, task_id, reason=f"execution contract breach: {reason}", kind="capability",
                block_owner=os.environ.get("HERMES_PROFILE") or "worker",
                block_next_check_at=int(time.time()), expected_run_id=expected_run_id,
            )
            return reason
    return None


def enforce_code_execution_contract_from_env() -> str | None:
    """Gate the Python tool too, so it cannot silently bypass terminal limits."""
    return enforce_terminal_contract_from_env(
        "execute_code", workdir=os.environ.get("TERMINAL_CWD"), background=False,
    )
