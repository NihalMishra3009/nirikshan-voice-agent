"""Pydantic schemas for Phase 1 call management and lifecycle events."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.orchestrator.conversation_state import CallStatus

ParticipantRole = Literal["primary", "test_participant"]


class CreateCallRequest(BaseModel):
    """Request payload to initialize a new call session."""

    participant_name: str = Field(
        default="Operator Browser",
        min_length=1,
        max_length=64,
        description="Display name for the primary browser caller.",
    )


class StartCallRequest(BaseModel):
    """Optional overrides when starting an existing call session."""

    participant_name: str | None = Field(default=None, min_length=1, max_length=64)


class JoinTestParticipantRequest(BaseModel):
    """Request payload for a development-only second connectivity test participant."""

    participant_name: str = Field(
        default="Test Participant (Dev)",
        min_length=1,
        max_length=64,
    )


class EndCallRequest(BaseModel):
    """Optional termination reason when ending a call session."""

    reason: str | None = Field(default=None, max_length=256)


class ParticipantInfo(BaseModel):
    """Authorized participant state attached to a call session."""

    identity: str
    name: str
    role: ParticipantRole
    connected: bool = False
    muted: bool = False
    joined_at: datetime | None = None
    left_at: datetime | None = None


class CallResponse(BaseModel):
    """Canonical representation of a call session."""

    call_id: str
    room_name: str
    status: CallStatus
    created_at: datetime
    started_at: datetime | None = None
    ended_at: datetime | None = None
    primary_identity: str
    participants: list[ParticipantInfo] = Field(default_factory=list)
    is_muted: bool = False
    error_message: str | None = None


class StartCallResponse(BaseModel):
    """Authorized LiveKit connection bundle for the primary browser participant."""

    call_id: str
    room_name: str
    status: CallStatus
    livekit_url: str
    token: str
    participant_identity: str
    participant_role: ParticipantRole = "primary"
    expires_in_seconds: int


class JoinTestParticipantResponse(BaseModel):
    """Authorized LiveKit connection bundle for a development-only test participant."""

    call_id: str
    room_name: str
    status: CallStatus
    livekit_url: str
    token: str
    participant_identity: str
    participant_role: ParticipantRole = "test_participant"
    is_test_participant: bool = True
    expires_in_seconds: int


class CallListResponse(BaseModel):
    """List of call sessions returned by GET /api/v1/calls."""

    calls: list[CallResponse]
    total: int


class CallEventMessage(BaseModel):
    """Structured WebSocket lifecycle event payload (never carries raw audio)."""

    event: str
    call_id: str
    timestamp: str
    data: dict[str, Any] = Field(default_factory=dict)
