"""Development session store interface, in-memory store, and WebSocket event hub."""

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from fastapi import WebSocket

from app.orchestrator.conversation_state import TERMINAL_STATES, CallStatus
from app.schemas.calls import CallEventMessage, CallResponse, ParticipantInfo


@dataclass
class CallSessionRecord:
    """Mutable in-memory representation of a Phase 1 call session."""

    call_id: str
    room_name: str
    status: CallStatus
    created_at: datetime
    primary_identity: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    participants: dict[str, ParticipantInfo] = field(default_factory=dict)
    is_muted: bool = False
    error_message: str | None = None

    def to_response(self) -> CallResponse:
        """Convert internal record into the public API response model."""
        return CallResponse(
            call_id=self.call_id,
            room_name=self.room_name,
            status=self.status,
            created_at=self.created_at,
            started_at=self.started_at,
            ended_at=self.ended_at,
            primary_identity=self.primary_identity,
            participants=list(self.participants.values()),
            is_muted=self.is_muted,
            error_message=self.error_message,
        )


class SessionStore(Protocol):
    """Persistence boundary for call sessions (swappable for DB/Redis in future phases)."""

    async def create(self, session: CallSessionRecord) -> CallSessionRecord:
        ...

    async def get(self, call_id: str) -> CallSessionRecord | None:
        ...

    async def save(self, session: CallSessionRecord) -> CallSessionRecord:
        ...

    async def list_sessions(self, *, include_ended: bool = False) -> list[CallSessionRecord]:
        ...


class InMemorySessionStore:
    """Development-only in-memory session manager protected by an asyncio lock."""

    def __init__(self) -> None:
        self._sessions: dict[str, CallSessionRecord] = {}
        self._lock = asyncio.Lock()

    async def create(self, session: CallSessionRecord) -> CallSessionRecord:
        async with self._lock:
            self._sessions[session.call_id] = session
            return session

    async def get(self, call_id: str) -> CallSessionRecord | None:
        async with self._lock:
            return self._sessions.get(call_id)

    async def save(self, session: CallSessionRecord) -> CallSessionRecord:
        async with self._lock:
            self._sessions[session.call_id] = session
            return session

    async def list_sessions(self, *, include_ended: bool = False) -> list[CallSessionRecord]:
        async with self._lock:
            items = list(self._sessions.values())
        if not include_ended:
            items = [s for s in items if s.status not in TERMINAL_STATES]
        return sorted(items, key=lambda s: s.created_at, reverse=True)


class CallEventHub:
    """Manages per-call_id WebSocket subscribers to enforce strict session isolation."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def connect(self, call_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            self._connections[call_id].add(websocket)

    async def disconnect(self, call_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            sockets = self._connections.get(call_id)
            if not sockets:
                return
            sockets.discard(websocket)
            if not sockets:
                self._connections.pop(call_id, None)

    async def broadcast(self, event: CallEventMessage) -> None:
        async with self._lock:
            targets = list(self._connections.get(event.call_id, ()))

        if not targets:
            return

        payload = event.model_dump()
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)

        if stale:
            async with self._lock:
                sockets = self._connections.get(event.call_id)
                if sockets:
                    for ws in stale:
                        sockets.discard(ws)
                    if not sockets:
                        self._connections.pop(event.call_id, None)

    async def close_call(
        self,
        call_id: str,
        *,
        code: int = 1000,
        reason: str = "Call ended",
    ) -> None:
        """Close all subscriber WebSockets for a terminal call and clear registry state."""
        async with self._lock:
            targets = list(self._connections.pop(call_id, ()))

        for ws in targets:
            try:
                await ws.close(code=code, reason=reason)
            except Exception:
                # Ignore sockets that are already closed or disconnected.
                pass
