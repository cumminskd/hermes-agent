"""Fail-closed decisions for a managed worker that may have crossed its side-effect boundary."""


def classify_worker_failure(*, reserved: bool, side_effects_proven: bool) -> str:
    """Return ``retry`` only when no reservation or side effect exists.

    A reservation is the point at which the worker may have persisted a receipt or
    performed an external action. Missing evidence after that point is never proof
    of absence; it is a pause, not permission to replay.
    """
    if not reserved and not side_effects_proven:
        return "retry"
    if side_effects_proven:
        return "reconcile"
    return "pause"


def recovery_metadata(*, owner: str, reason: str, next_check: str, terminal_escalation: bool = False) -> dict:
    """Build the operator-visible pause record without exposing worker secrets."""
    if not all(isinstance(value, str) and value for value in (owner, reason, next_check)):
        raise ValueError("invalid_recovery_metadata")
    return {
        "owner": owner,
        "reason": reason,
        "next_check": next_check,
        "terminal_escalation": terminal_escalation,
    }
