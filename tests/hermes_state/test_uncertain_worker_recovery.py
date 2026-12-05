"""Fail-closed recovery contracts for an admitted worker whose outcome is ambiguous."""
import json

from hermes_state import SessionDB
import hermes_state_runtime as runtime


def _started(tmp_path):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session("s", source="test")
    epoch = runtime.begin_runtime_epoch(db, instance_id="owner")
    admission = runtime.admit_session_input(
        db, epoch=epoch, principal_id="human", session_id="s", request_id="input", payload={"text": "work"}
    )
    claim = runtime.claim_session_input(db, epoch=epoch, session_id="s")
    runtime.register_worker_execution(
        db, epoch=epoch, execution_id="admission-worker:" + admission["admission_id"],
        session_id="s", generation=claim["generation"], kind="compute", adoption_secret="private"
    )
    return db, epoch, admission, claim


def test_definitive_pre_reservation_failure_can_retry(tmp_path):
    from gateway.session_worker_recovery import classify_worker_failure

    assert classify_worker_failure(reserved=False, side_effects_proven=False) == "retry"


def test_post_reservation_failure_pauses_fail_closed(tmp_path):
    from gateway.session_worker_recovery import classify_worker_failure

    assert classify_worker_failure(reserved=True, side_effects_proven=False) == "pause"


def test_finish_receipt_reconciles_unknown_without_reexecution(tmp_path):
    db, epoch, admission, claim = _started(tmp_path)
    try:
        execution_id = "admission-worker:" + admission["admission_id"]
        runtime.mutate_worker_execution(
            db, epoch=epoch, execution_id=execution_id, session_id="s", generation=claim["generation"],
            sequence=1, operation="execution.finish", payload={}
        )
        # Simulate the owner losing the result after the durable finish receipt.
        db._execute_write(lambda conn: (conn.execute(
            "UPDATE worker_executions SET status='unknown' WHERE execution_id=?", (execution_id,)), conn.execute(
            "UPDATE session_admissions SET status='unknown' WHERE admission_id=?", (admission["admission_id"],))))
        result = runtime.reconcile_unknown_worker(db, epoch=epoch, admission_id=admission["admission_id"])
        assert result["status"] == "terminal"
        assert result["outcome"] == "completed"
        assert runtime.claim_session_input(db, epoch=epoch, session_id="s") is None
    finally:
        db.close()


def test_ambiguous_worker_identity_refuses_reconciliation(tmp_path):
    db, epoch, admission, claim = _started(tmp_path)
    try:
        execution_id = "admission-worker:" + admission["admission_id"]
        db._execute_write(lambda conn: (conn.execute(
            "UPDATE worker_executions SET status='unknown' WHERE execution_id=?", (execution_id,)), conn.execute(
            "UPDATE session_admissions SET status='unknown' WHERE admission_id=?", (admission["admission_id"],)), conn.execute(
            "INSERT INTO worker_executions(execution_id,session_id,kind,owner_epoch,generation,status,adoption_digest) "
            "VALUES(?,?,?,?,?,'unknown',?)", ("duplicate", "s", "compute", epoch, claim["generation"], "digest"))))
        try:
            runtime.reconcile_unknown_worker(db, epoch=epoch, admission_id=admission["admission_id"])
        except runtime.RuntimeStoreError as exc:
            assert exc.reason == "admission_conflict"
        else:
            raise AssertionError("ambiguous worker identity must remain fenced")
    finally:
        db.close()


def test_missing_receipt_pauses_with_owner_reason_and_next_check(tmp_path):
    db, epoch, admission, claim = _started(tmp_path)
    try:
        execution_id = "admission-worker:" + admission["admission_id"]
        db._execute_write(lambda conn: (conn.execute(
            "UPDATE worker_executions SET status='unknown' WHERE execution_id=?", (execution_id,)), conn.execute(
            "UPDATE session_admissions SET status='unknown' WHERE admission_id=?", (admission["admission_id"],))))
        result = runtime.reconcile_unknown_worker(
            db, epoch=epoch, admission_id=admission["admission_id"], owner="owner", next_check="later"
        )
        assert result["status"] == "unknown"
        assert result["owner"] == "owner"
        assert result["next_check"] == "later"
        stored = db._read_one("SELECT value FROM state_meta WHERE key=?", ("worker.recovery." + admission["admission_id"],))[0]
        assert json.loads(stored)["reason"] == "no committed receipt"
    finally:
        db.close()


def test_unknown_worker_can_be_terminally_escalated(tmp_path):
    db, epoch, admission, claim = _started(tmp_path)
    try:
        execution_id = "admission-worker:" + admission["admission_id"]
        db._execute_write(lambda conn: (conn.execute(
            "UPDATE worker_executions SET status='unknown' WHERE execution_id=?", (execution_id,)), conn.execute(
            "UPDATE session_admissions SET status='unknown' WHERE admission_id=?", (admission["admission_id"],))))
        result = runtime.escalate_unknown_worker(
            db, epoch=epoch, admission_id=admission["admission_id"], owner="owner", reason="receipt unavailable", next_check="never"
        )
        assert result["status"] == "unknown"
        assert result["terminal_escalation"] is True
    finally:
        db.close()
