"""Controlled call lifecycle state machine."""

from enum import Enum

from fastapi import status

from app.core.errors import AppError


class CallStatus(str, Enum):
    """Valid lifecycle states for a Phase 1 browser call session."""

    CREATED = "CREATED"
    CONNECTING = "CONNECTING"
    ACTIVE = "ACTIVE"
    ENDING = "ENDING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


TERMINAL_STATES: frozenset[CallStatus] = frozenset(
    {CallStatus.COMPLETED, CallStatus.FAILED}
)

VALID_TRANSITIONS: dict[CallStatus, frozenset[CallStatus]] = {
    CallStatus.CREATED: frozenset(
        {
            CallStatus.CONNECTING,
            CallStatus.ENDING,
            CallStatus.COMPLETED,
            CallStatus.FAILED,
        }
    ),
    CallStatus.CONNECTING: frozenset(
        {CallStatus.ACTIVE, CallStatus.ENDING, CallStatus.FAILED}
    ),
    CallStatus.ACTIVE: frozenset(
        {CallStatus.ENDING, CallStatus.COMPLETED, CallStatus.FAILED}
    ),
    CallStatus.ENDING: frozenset({CallStatus.COMPLETED, CallStatus.FAILED}),
    CallStatus.COMPLETED: frozenset(),
    CallStatus.FAILED: frozenset(),
}


def validate_transition(current: CallStatus, target: CallStatus) -> CallStatus:
    """Validate a state transition or raise a structured 409 AppError."""
    allowed = VALID_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise AppError(
            f"Invalid call state transition from {current.value} to {target.value}",
            code="invalid_state_transition",
            status_code=status.HTTP_409_CONFLICT,
            details={"current_status": current.value, "target_status": target.value},
        )
    return target
