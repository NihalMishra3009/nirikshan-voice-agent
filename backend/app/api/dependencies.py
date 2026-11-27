"""Application dependency wiring helpers."""

from fastapi import Request, WebSocket

from app.config import Settings
from app.media.coordinator import AudioIngestionCoordinator
from app.orchestrator.call_manager import CallManager
from app.orchestrator.session_manager import CallEventHub, InMemorySessionStore
from app.services.livekit_service import LiveKitService
from app.services.token_service import TokenService


def build_call_manager(
    settings: Settings,
) -> tuple[CallManager, CallEventHub, AudioIngestionCoordinator]:
    """Build isolated Phase 1 + Phase 2 call orchestration dependencies."""
    store = InMemorySessionStore()
    hub = CallEventHub()
    livekit_service = LiveKitService(settings)
    token_service = TokenService(settings)
    audio_coordinator = AudioIngestionCoordinator(
        settings=settings,
        token_service=token_service,
        event_hub=hub,
    )
    manager = CallManager(
        settings=settings,
        session_store=store,
        livekit_gateway=livekit_service,
        token_service=token_service,
        event_hub=hub,
        audio_coordinator=audio_coordinator,
    )
    return manager, hub, audio_coordinator


def get_call_manager(request: Request) -> CallManager:
    """Resolve the active CallManager from FastAPI application state."""
    return request.app.state.call_manager


def get_ws_dependencies(websocket: WebSocket) -> tuple[CallManager, CallEventHub]:
    """Resolve CallManager and CallEventHub from WebSocket application state."""
    return websocket.app.state.call_manager, websocket.app.state.event_hub
