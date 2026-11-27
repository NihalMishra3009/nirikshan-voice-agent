"""REST API routes for browser call lifecycle management."""

from fastapi import APIRouter, Depends, Query, status

from app.api.dependencies import get_call_manager
from app.orchestrator.call_manager import CallManager
from app.schemas.audio import CallAudioHealthResponse
from app.schemas.calls import (
    CallListResponse,
    CallResponse,
    CreateCallRequest,
    EndCallRequest,
    JoinTestParticipantRequest,
    JoinTestParticipantResponse,
    StartCallRequest,
    StartCallResponse,
)

router = APIRouter(prefix="/calls", tags=["calls"])


@router.post(
    "",
    response_model=CallResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new call session",
)
async def create_call(
    payload: CreateCallRequest | None = None,
    manager: CallManager = Depends(get_call_manager),
) -> CallResponse:
    """Initialize a call session and allocate a unique call ID and room name."""
    participant_name = payload.participant_name if payload else "Operator Browser"
    return await manager.create_call(participant_name=participant_name)


@router.get(
    "",
    response_model=CallListResponse,
    summary="List development call sessions",
)
async def list_calls(
    include_ended: bool = Query(default=False),
    manager: CallManager = Depends(get_call_manager),
) -> CallListResponse:
    """List active (or all) development call sessions."""
    return await manager.list_calls(include_ended=include_ended)


@router.get(
    "/{call_id}",
    response_model=CallResponse,
    summary="Get call session status",
)
async def get_call(
    call_id: str,
    manager: CallManager = Depends(get_call_manager),
) -> CallResponse:
    """Retrieve current call status and participant details."""
    return await manager.get_call(call_id)


@router.post(
    "/{call_id}/start",
    response_model=StartCallResponse,
    summary="Start call session and issue LiveKit token",
)
async def start_call(
    call_id: str,
    payload: StartCallRequest | None = None,
    manager: CallManager = Depends(get_call_manager),
) -> StartCallResponse:
    """Provision the LiveKit room and return the authorized caller token."""
    participant_name = payload.participant_name if payload else None
    return await manager.start_call(call_id, participant_name=participant_name)


@router.post(
    "/{call_id}/test-participant",
    response_model=JoinTestParticipantResponse,
    summary="Join call as development-only connectivity test participant",
)
async def join_test_participant(
    call_id: str,
    payload: JoinTestParticipantRequest | None = None,
    manager: CallManager = Depends(get_call_manager),
) -> JoinTestParticipantResponse:
    """Issue a separate token for a second browser tab connectivity test participant."""
    participant_name = (
        payload.participant_name if payload else "Test Participant (Dev)"
    )
    return await manager.join_test_participant(
        call_id, participant_name=participant_name
    )


@router.get(
    "/{call_id}/audio-health",
    response_model=CallAudioHealthResponse,
    summary="Get call audio ingestion health metadata",
)
async def get_call_audio_health(
    call_id: str,
    manager: CallManager = Depends(get_call_manager),
) -> CallAudioHealthResponse:
    """Retrieve metadata-only audio ingestion health for a call session (no raw PCM)."""
    return await manager.get_audio_health(call_id)


@router.post(
    "/{call_id}/end",
    response_model=CallResponse,
    summary="End call session",
)
async def end_call(
    call_id: str,
    payload: EndCallRequest | None = None,
    manager: CallManager = Depends(get_call_manager),
) -> CallResponse:
    """Terminate the call session and clean up the LiveKit room."""
    reason = payload.reason if payload else None
    return await manager.end_call(call_id, reason=reason)
