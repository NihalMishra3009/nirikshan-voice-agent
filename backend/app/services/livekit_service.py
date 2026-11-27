"""LiveKit room lifecycle service wrapper."""

from typing import Protocol

from fastapi import status
from livekit import api

from app.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)


class LiveKitGateway(Protocol):
    """Abstraction over LiveKit Server API operations for testability."""

    async def ensure_room(self, room_name: str) -> None:
        """Ensure the LiveKit room exists for the call session."""
        ...

    async def delete_room(self, room_name: str) -> None:
        """Close and delete the LiveKit room for the call session."""
        ...


class LiveKitService:
    """Concrete LiveKit Server API client."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _require_config(self) -> tuple[str, str, str]:
        http_url = self._settings.livekit_http_url.strip()
        api_key = self._settings.livekit_api_key.strip()
        api_secret = self._settings.livekit_api_secret.strip()
        if not http_url or not api_key or not api_secret:
            raise AppError(
                "LiveKit server configuration is incomplete",
                code="livekit_not_configured",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return http_url, api_key, api_secret

    async def ensure_room(self, room_name: str) -> None:
        """Create or fetch a LiveKit room with bounded capacity for Phase 1."""
        http_url, api_key, api_secret = self._require_config()
        try:
            async with api.LiveKitAPI(
                url=http_url,
                api_key=api_key,
                api_secret=api_secret,
            ) as client:
                await client.room.create_room(
                    api.CreateRoomRequest(
                        name=room_name,
                        empty_timeout=300,
                        max_participants=4,
                    )
                )
        except AppError:
            raise
        except Exception as exc:
            logger.warning(
                "LiveKit ensure_room failed for room=%s (%s)",
                room_name,
                type(exc).__name__,
            )
            raise AppError(
                "LiveKit media server is currently unavailable",
                code="livekit_unavailable",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from exc

    async def delete_room(self, room_name: str) -> None:
        """Delete a LiveKit room on call termination (best-effort if already closed)."""
        http_url, api_key, api_secret = self._require_config()
        try:
            async with api.LiveKitAPI(
                url=http_url,
                api_key=api_key,
                api_secret=api_secret,
            ) as client:
                await client.room.delete_room(api.DeleteRoomRequest(room=room_name))
        except Exception as exc:
            # Room may already be absent if LiveKit auto-closed it when empty.
            logger.info(
                "LiveKit delete_room completed with note for room=%s (%s)",
                room_name,
                type(exc).__name__,
            )
