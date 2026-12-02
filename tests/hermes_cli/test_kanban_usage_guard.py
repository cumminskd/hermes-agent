"""Regression tests for fail-closed Polaris usage controls."""

from __future__ import annotations

import json
from types import SimpleNamespace

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_dispatch as kbd


class _Row:
    def __init__(self, outcome: str, metadata: dict):
        self.outcome = outcome
        self.metadata = json.dumps(metadata)

    def __getitem__(self, key):
        return getattr(self, key)


class _Conn:
    def __init__(self, outcome: str, metadata: dict):
        self.row = _Row(outcome, metadata)

    def execute(self, _sql):
        return SimpleNamespace(fetchone=lambda: self.row)


def test_board_quota_guard_blocks_until_saved_reset(monkeypatch):
    monkeypatch.setattr(kbd.time, "time", lambda: 1000)
    conn = _Conn("rate_limited", {"quota_exhausted": True, "quota_resets_at": 1001})
    assert kbd._board_quota_guard(conn) == "quota_cooldown"


def test_board_quota_guard_requires_reconciliation_without_reset():
    conn = _Conn("rate_limited", {"quota_exhausted": True, "quota_resets_at": None})
    assert kbd._board_quota_guard(conn) == "quota_reconciliation_required"


def test_board_quota_guard_allows_work_after_reset(monkeypatch):
    monkeypatch.setattr(kbd.time, "time", lambda: 1000)
    conn = _Conn("rate_limited", {"quota_exhausted": True, "quota_resets_at": 999})
    assert kbd._board_quota_guard(conn) is None


def test_dispatch_returns_before_any_spawn_when_quota_is_blocked(monkeypatch):
    monkeypatch.setattr(kbd, "_run_reclaim_phase", lambda *a, **k: None)
    monkeypatch.setattr(kbd, "_board_quota_guard", lambda _conn: "quota_cooldown")
    monkeypatch.setattr(kbd, "_tick_spawn_budget", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("quota-blocked dispatch must not calculate a spawn budget")
    ))

    out = kbd._dispatch_once_locked(object(), board="polaris")

    assert out.quota_blocked == "quota_cooldown"


def test_polaris_dispatch_defaults_to_one_managed_worker(monkeypatch):
    captured = {}
    monkeypatch.setattr(kbd, "_run_reclaim_phase", lambda *a, **k: None)
    monkeypatch.setattr(kbd, "_board_quota_guard", lambda _conn: None)

    def budget(_conn, _result, **kwargs):
        captured.update(kwargs)
        return False, None

    monkeypatch.setattr(kbd, "_tick_spawn_budget", budget)
    out = kbd._dispatch_once_locked(object(), board="polaris")

    assert out.quota_blocked is None
    assert captured["max_in_progress"] == 1
    assert kb.DEFAULT_TASK_RUNTIME_SECONDS == 300
