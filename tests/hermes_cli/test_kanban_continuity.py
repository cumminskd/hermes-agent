"""Controlled-clock coverage for the Polaris terminal continuity watchdog."""

from pathlib import Path

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd


def _home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()


def _old_done(conn, *, workflow="polaris.workflow-registry/v1/repository-health@1.0.0", metadata=None):
    task_id = kb.create_task(conn, title="finished", assignee="owner", workflow_template_id=workflow)
    assert kb.complete_task(conn, task_id, summary="finished", metadata=metadata)
    old = 1_000
    conn.execute("UPDATE tasks SET completed_at = ? WHERE id = ?", (old, task_id))
    conn.execute("UPDATE task_runs SET ended_at = ? WHERE task_id = ?", (old, task_id))
    conn.commit()
    return task_id


def test_released_successor_satisfies_continuity(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        parent = _old_done(conn)
        child = kb.create_task(conn, title="review", assignee="reviewer", workflow_template_id="polaris.workflow-registry/v1/repository-health@1.0.0")
        with kb.write_txn(conn):
            kb._link(conn, parent, child)
        conn.execute("UPDATE task_events SET created_at = 1_001 WHERE task_id = ?", (child,))
        conn.commit()
        assert kbd.enforce_continuity(conn, board="polaris", now=1_061) == []
        assert "continuity_fault" not in [event.kind for event in kb.list_events(conn, parent)]


def test_addressed_decision_satisfies_continuity(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        task_id = _old_done(conn)
        with kb.write_txn(conn):
            kb._append_event(conn, task_id, "decision_requested", {"owner": "owner"})
        conn.execute("UPDATE task_events SET created_at = 1_001 WHERE task_id = ? AND kind = 'decision_requested'", (task_id,))
        conn.commit()
        assert kbd.enforce_continuity(conn, board="polaris", now=1_061) == []


def test_missing_outcome_records_one_owned_fault_across_ticks(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        task_id = _old_done(conn)
        assert kbd.enforce_continuity(conn, board="polaris", now=1_061) == [task_id]
        faults = [event for event in kb.list_events(conn, task_id) if event.kind == "continuity_fault"]
        assert len(faults) == 1
        assert faults[0].payload["next_check_at"] == 1_061

    # A delayed/restarted check must preserve the same durable alert and
    # checkpoint, rather than creating a second wait or fault.
    with kbc.connect() as reopened:
        assert kbd.enforce_continuity(reopened, board="polaris", now=1_200) == []
        faults = [event for event in kb.list_events(reopened, task_id) if event.kind == "continuity_fault"]
        assert len(faults) == 1
        assert faults[0].payload["owner"] == "owner"
        assert faults[0].payload["deadline"] == 1_060
        assert faults[0].payload["detected_at"] == 1_061
        assert faults[0].payload["next_check_at"] == 1_061
        assert faults[0].payload["delay_seconds"] == 1


def test_first_available_check_records_detection_lag_and_late_outcome(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        parent = _old_done(conn)
        child = kb.create_task(conn, title="late review", assignee="reviewer")
        with kb.write_txn(conn):
            kb._link(conn, parent, child)
        assert kb.complete_task(conn, child, summary="late")
        conn.execute("UPDATE task_events SET created_at = 1_100 WHERE task_id = ?", (child,))
        conn.commit()
        assert kbd.enforce_continuity(conn, board="polaris", now=1_200) == [parent]
        faults = [event for event in kb.list_events(conn, parent) if event.kind == "continuity_fault"]
        assert len(faults) == 1
        assert faults[0].payload["deadline"] == 1_060
        assert faults[0].payload["detected_at"] == 1_200
        assert faults[0].payload["delay_seconds"] == 140
        assert faults[0].payload["late_outcomes"]
        assert faults[0].payload["late_outcomes"][0]["created_at"] == 1_100


def test_non_polaris_and_explicit_idle_keep_terminal_semantics(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        local = _old_done(conn)
        idle = _old_done(conn, metadata={"continuity": "none"})
        assert kbd.enforce_continuity(conn, board="default", now=1_061) == []
        assert kbd.enforce_continuity(conn, board="polaris", now=1_061) == [local]
        assert kbd.enforce_continuity(conn, board="polaris", now=1_061) == []
        assert not [event for event in kb.list_events(conn, idle) if event.kind == "continuity_fault"]


def test_free_form_workflow_marker_cannot_enroll(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        try:
            kb.create_task(conn, title="invalid", workflow_template_id="approved")
        except ValueError as exc:
            assert "canonical Polaris registry selection" in str(exc)
        else:
            raise AssertionError("free-form workflow marker was accepted")


def test_deadline_boundary_and_fresh_connection_are_idempotent(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        task_id = _old_done(conn)
        assert kbd.enforce_continuity(conn, board="polaris", now=1_059) == []
        assert kbd.enforce_continuity(conn, board="polaris", now=1_060) == [task_id]
    with kbc.connect() as conn:
        assert kbd.enforce_continuity(conn, board="polaris", now=1_061) == []
        faults = [event for event in kb.list_events(conn, task_id) if event.kind == "continuity_fault"]
        assert len(faults) == 1


def test_stale_successor_evidence_does_not_release_current_episode(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="finished", assignee="owner",
                                workflow_template_id="polaris.workflow-registry/v1/repository-health@1.0.0")
        child = kb.create_task(conn, title="old review", assignee="reviewer")
        with kb.write_txn(conn):
            kb._link(conn, parent, child)
            conn.execute("UPDATE task_events SET created_at = 900 WHERE task_id = ?", (child,))
        assert kb.complete_task(conn, parent, summary="finished")
        conn.execute("UPDATE tasks SET completed_at = 1000 WHERE id = ?", (parent,))
        conn.execute("UPDATE task_runs SET ended_at = 1000 WHERE task_id = ?", (parent,))
        conn.commit()
        assert kbd.enforce_continuity(conn, board="polaris", now=1060) == [parent]
