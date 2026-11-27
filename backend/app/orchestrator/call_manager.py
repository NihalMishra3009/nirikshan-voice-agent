"""Call lifecycle orchestrator coordinating state machine, LiveKit, and events."""

from contextlib import suppress
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import status

from app.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.media.coordinator import AudioIngestionCoordinator
from app.orchestrator.conversation_state import (
    TERMINAL_STATES,
    CallStatus,
    validate_transition,
)
from app.orchestrator.session_manager import (
    CallEventHub,
    CallSessionRecord,
    SessionStore,
)
from app.schemas.audio import AudioIngestionStatus, CallAudioHealthResponse
from app.schemas.calls import (
    CallEventMessage,
    CallListResponse,
    CallResponse,
    JoinTestParticipantResponse,
    ParticipantInfo,
    StartCallResponse,
)
from app.services.livekit_service import LiveKitGateway
from app.services.token_service import TokenService

logger = get_logger(__name__)

ALLOWED_CLIENT_EVENTS: frozenset[str] = frozenset(
    {
        "call.participant.joined",
        "call.participant.left",
        "call.audio.published",
        "call.muted",
        "call.unmuted",
        "call.failed",
    }
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class CallManager:
    """Authoritative backend coordinator for browser call sessions."""

    def __init__(
        self,
        *,
        settings: Settings,
        session_store: SessionStore,
        livekit_gateway: LiveKitGateway,
        token_service: TokenService,
        event_hub: CallEventHub,
        audio_coordinator: AudioIngestionCoordinator | None = None,
    ) -> None:
        self._settings = settings
        self._store = session_store
        self._livekit = livekit_gateway
        self._tokens = token_service
        self._hub = event_hub
        self._audio = audio_coordinator

    async def _emit(
        self,
        call_id: str,
        event_name: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        message = CallEventMessage(
            event=event_name,
            call_id=call_id,
            timestamp=_utc_now().isoformat(),
            data=data or {},
        )
        await self._hub.broadcast(message)

    async def _require_session(self, call_id: str) -> CallSessionRecord:
        session = await self._store.get(call_id)
        if session is None:
            raise AppError(
                f"Call session '{call_id}' not found",
                code="call_not_found",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        return session

    async def create_call(self, participant_name: str = "Operator Browser") -> CallResponse:
        """Create a new call session with a unique call ID and room name."""
        call_id = f"call_{uuid4().hex[:12]}"
        room_name = f"nirikshan-{call_id}"
        primary_identity = f"caller-{call_id}-{uuid4().hex[:6]}"
        now = _utc_now()

        primary_participant = ParticipantInfo(
            identity=primary_identity,
            name=participant_name.strip(),
            role="primary",
            connected=False,
            muted=False,
        )

        session = CallSessionRecord(
            call_id=call_id,
            room_name=room_name,
            status=CallStatus.CREATED,
            created_at=now,
            primary_identity=primary_identity,
            participants={primary_identity: primary_participant},
        )
        await self._store.create(session)
        logger.info("Created call session call_id=%s room=%s", call_id, room_name)
        await self._emit(
            call_id,
            "call.created",
            {"room_name": room_name, "status": CallStatus.CREATED.value},
        )
        return session.to_response()

    async def start_call(
        self,
        call_id: str,
        *,
        participant_name: str | None = None,
    ) -> StartCallResponse:
        """Transition CREATED -> CONNECTING, provision LiveKit room, and issue token."""
        session = await self._require_session(call_id)

        if session.status in {CallStatus.CONNECTING, CallStatus.ACTIVE}:
            raise AppError(
                "Call session has already been started",
                code="duplicate_call_start",
                status_code=status.HTTP_409_CONFLICT,
                details={"current_status": session.status.value},
            )

        validate_transition(session.status, CallStatus.CONNECTING)

        primary = session.participants[session.primary_identity]
        if participant_name:
            primary.name = participant_name.strip()

        try:
            await self._livekit.ensure_room(session.room_name)
            token = self._tokens.create_participant_token(
                room_name=session.room_name,
                participant_identity=primary.identity,
                participant_name=primary.name,
                metadata='{"role":"primary"}',
            )
        except AppError as exc:
            session.status = validate_transition(session.status, CallStatus.FAILED)
            session.ended_at = _utc_now()
            session.error_message = exc.message
            await self._store.save(session)
            await self._emit(
                call_id,
                "call.failed",
                {"code": exc.code, "message": exc.message},
            )
            await self._hub.close_call(call_id, code=1000, reason="call_failed")
            raise

        session.status = CallStatus.CONNECTING
        session.started_at = _utc_now()
        await self._store.save(session)

        if self._audio is not None:
            try:
                await self._audio.attach_call(
                    call_id=session.call_id,
                    room_name=session.room_name,
                    expected_borrower_identity=session.primary_identity,
                )
            except Exception as exc:
                logger.warning(
                    "Non-fatal audio consumer attachment error call_id=%s (%s)",
                    call_id,
                    type(exc).__name__,
                )

        logger.info("Started call session call_id=%s room=%s", call_id, session.room_name)
        await self._emit(
            call_id,
            "call.connecting",
            {
                "room_name": session.room_name,
                "participant_identity": primary.identity,
            },
        )

        return StartCallResponse(
            call_id=session.call_id,
            room_name=session.room_name,
            status=session.status,
            livekit_url=self._settings.browser_livekit_url,
            token=token,
            participant_identity=primary.identity,
            participant_role="primary",
            expires_in_seconds=self._settings.livekit_token_ttl_seconds,
        )

    async def join_test_participant(
        self,
        call_id: str,
        *,
        participant_name: str = "Test Participant (Dev)",
    ) -> JoinTestParticipantResponse:
        """Issue a room-scoped token for a development-only second connectivity participant."""
        if not self._settings.is_dev_test_participant_allowed:
            raise AppError(
                "Development test participant endpoint is disabled",
                code="dev_test_participant_disabled",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        session = await self._require_session(call_id)
        if session.status == CallStatus.CREATED:
            raise AppError(
                "Call session must be started before a test participant can join",
                code="call_not_started",
                status_code=status.HTTP_409_CONFLICT,
            )
        if session.status in TERMINAL_STATES or session.status == CallStatus.ENDING:
            raise AppError(
                f"Cannot join call in state {session.status.value}",
                code="invalid_state_transition",
                status_code=status.HTTP_409_CONFLICT,
                details={"current_status": session.status.value},
            )

        test_identity = f"test-{call_id}-{uuid4().hex[:6]}"
        clean_name = participant_name.strip()
        token = self._tokens.create_participant_token(
            room_name=session.room_name,
            participant_identity=test_identity,
            participant_name=clean_name,
            metadata='{"role":"test_participant","devOnly":true}',
        )

        session.participants[test_identity] = ParticipantInfo(
            identity=test_identity,
            name=clean_name,
            role="test_participant",
            connected=False,
            muted=False,
        )
        await self._store.save(session)
        logger.info(
            "Issued dev test participant token call_id=%s identity=%s",
            call_id,
            test_identity,
        )

        return JoinTestParticipantResponse(
            call_id=session.call_id,
            room_name=session.room_name,
            status=session.status,
            livekit_url=self._settings.browser_livekit_url,
            token=token,
            participant_identity=test_identity,
            participant_role="test_participant",
            is_test_participant=True,
            expires_in_seconds=self._settings.livekit_token_ttl_seconds,
        )

    async def end_call(
        self,
        call_id: str,
        *,
        reason: str | None = None,
    ) -> CallResponse:
        """Transition call through ENDING -> COMPLETED and delete the LiveKit room."""
        session = await self._require_session(call_id)
        validate_transition(session.status, CallStatus.ENDING)

        session.status = CallStatus.ENDING
        await self._store.save(session)
        await self._emit(call_id, "call.ending", {"reason": reason or "user_requested"})

        if self._audio is not None:
            with suppress(Exception):
                await self._audio.detach_call(call_id, reason=reason or "user_requested")

        await self._livekit.delete_room(session.room_name)

        now = _utc_now()
        for participant in session.participants.values():
            if participant.connected:
                participant.connected = False
                participant.left_at = now

        session.status = validate_transition(session.status, CallStatus.COMPLETED)
        session.ended_at = now
        await self._store.save(session)
        logger.info("Completed call session call_id=%s", call_id)
        await self._emit(
            call_id,
            "call.completed",
            {"ended_at": now.isoformat(), "reason": reason or "user_requested"},
        )
        await self._hub.close_call(call_id, code=1000, reason="call_completed")
        return session.to_response()

    async def get_call(self, call_id: str) -> CallResponse:
        """Retrieve the current call session state."""
        session = await self._require_session(call_id)
        return session.to_response()

    async def get_audio_health(self, call_id: str) -> CallAudioHealthResponse:
        """Retrieve metadata-only audio ingestion health for an existing call session."""
        session = await self._require_session(call_id)
        if self._audio is not None:
            snapshot = await self._audio.get_audio_health(call_id)
            if snapshot is not None:
                return snapshot
        return CallAudioHealthResponse(
            call_id=session.call_id,
            room_name=session.room_name,
            expected_borrower_identity=session.primary_identity,
            consumer_state="STOPPED",
            ingestion_status=AudioIngestionStatus.STOPPED,
            sdk_queue_capacity=self._settings.audio_sdk_queue_capacity,
            app_queue_capacity=self._settings.audio_buffer_max_frames,
        )

    async def list_calls(self, *, include_ended: bool = False) -> CallListResponse:
        """List active (or all) development call sessions."""
        sessions = await self._store.list_sessions(include_ended=include_ended)
        responses = [s.to_response() for s in sessions]
        return CallListResponse(calls=responses, total=len(responses))

    async def authorize_participant(
        self,
        call_id: str,
        participant_identity: str,
        *,
        allow_terminal: bool = True,
    ) -> CallSessionRecord:
        """Verify call exists and participant_identity is registered for that call."""
        session = await self._require_session(call_id)
        if not allow_terminal and session.status in TERMINAL_STATES:
            raise AppError(
                f"Call session is already in terminal state {session.status.value}",
                code="call_already_ended",
                status_code=status.HTTP_409_CONFLICT,
            )
        if not participant_identity or participant_identity not in session.participants:
            raise AppError(
                "Participant is not authorized for this call session",
                code="unauthorized_call_access",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        return session

    async def handle_client_event(
        self,
        *,
        call_id: str,
        participant_identity: str,
        event_name: str,
        data: dict[str, Any] | None = None,
    ) -> CallResponse:
        """Validate and process an authorized client lifecycle event over WebSocket."""
        if event_name not in ALLOWED_CLIENT_EVENTS:
            raise AppError(
                f"Unsupported lifecycle event '{event_name}'",
                code="unsupported_event",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        session = await self.authorize_participant(call_id, participant_identity)
        participant = session.participants[participant_identity]
        now = _utc_now()
        payload = data or {}

        claimed_identity = payload.get("participant_identity") or payload.get("identity")
        if claimed_identity is not None and claimed_identity != participant_identity:
            raise AppError(
                "Event payload participant identity does not match authenticated session",
                code="unauthorized_call_access",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        if event_name == "call.participant.joined":
            participant.connected = True
            participant.joined_at = participant.joined_at or now
            await self._emit(
                call_id,
                "call.participant.joined",
                {
                    "participant_identity": participant.identity,
                    "participant_name": participant.name,
                    "role": participant.role,
                },
            )
            if session.status == CallStatus.CONNECTING:
                session.status = validate_transition(session.status, CallStatus.ACTIVE)
                await self._emit(
                    call_id,
                    "call.active",
                    {"room_name": session.room_name},
                )
            if (
                self._audio is not None
                and participant.identity == session.primary_identity
                and participant.role == "primary"
            ):
                with suppress(Exception):
                    await self._audio.notify_borrower_signal(
                        call_id=call_id,
                        participant_identity=session.primary_identity,
                        event_name="call.participant.joined",
                    )

        elif event_name == "call.audio.published":
            await self._emit(
                call_id,
                "call.audio.published",
                {
                    "participant_identity": participant.identity,
                    "role": participant.role,
                },
            )
            if (
                self._audio is not None
                and participant.identity == session.primary_identity
                and participant.role == "primary"
            ):
                with suppress(Exception):
                    await self._audio.notify_borrower_signal(
                        call_id=call_id,
                        participant_identity=session.primary_identity,
                        event_name="call.audio.published",
                    )

        elif event_name == "call.participant.left":
            participant.connected = False
            participant.left_at = now
            await self._emit(
                call_id,
                "call.participant.left",
                {
                    "participant_identity": participant.identity,
                    "role": participant.role,
                },
            )

        elif event_name in {"call.muted", "call.unmuted"}:
            muted = event_name == "call.muted"
            participant.muted = muted
            if participant.identity == session.primary_identity:
                session.is_muted = muted
            await self._emit(
                call_id,
                event_name,
                {
                    "participant_identity": participant.identity,
                    "role": participant.role,
                    "muted": muted,
                },
            )

        elif event_name == "call.failed":
            if self._audio is not None:
                with suppress(Exception):
                    await self._audio.detach_call(call_id, reason="call_failed")
            if session.status not in TERMINAL_STATES:
                session.status = validate_transition(session.status, CallStatus.FAILED)
                session.ended_at = now
                reason = str(payload.get("message") or "Client reported media failure")[:200]
                session.error_message = reason
                await self._emit(
                    call_id,
                    "call.failed",
                    {
                        "participant_identity": participant.identity,
                        "message": reason,
                    },
                )
            await self._hub.close_call(call_id, code=1000, reason="call_failed")

        await self._store.save(session)
        return session.to_response()
