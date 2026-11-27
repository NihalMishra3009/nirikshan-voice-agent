"""Least-privilege LiveKit access token generation service."""

from datetime import timedelta

from fastapi import status
from livekit import api

from app.config import Settings
from app.core.errors import AppError


class TokenService:
    """Issues room-scoped, least-privilege LiveKit JWT access tokens."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _ensure_credentials(self) -> tuple[str, str]:
        api_key = self._settings.livekit_api_key.strip()
        api_secret = self._settings.livekit_api_secret.strip()
        if not api_key or not api_secret:
            raise AppError(
                "LiveKit credentials are not configured on the backend",
                code="livekit_not_configured",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return api_key, api_secret

    def create_participant_token(
        self,
        *,
        room_name: str,
        participant_identity: str,
        participant_name: str,
        metadata: str | None = None,
    ) -> str:
        """Generate a JWT restricted to joining and publishing/subscribing audio in one room."""
        if not room_name or not participant_identity:
            raise AppError(
                "Room name and participant identity are required",
                code="invalid_token_request",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        api_key, api_secret = self._ensure_credentials()

        grants = api.VideoGrants(
            room_join=True,
            room=room_name,
            can_publish=True,
            can_subscribe=True,
            can_publish_data=False,
            can_publish_sources=["microphone"],
            room_create=False,
            room_list=False,
            room_admin=False,
            room_record=False,
        )

        token = (
            api.AccessToken(api_key=api_key, api_secret=api_secret)
            .with_identity(participant_identity)
            .with_name(participant_name)
            .with_ttl(timedelta(seconds=self._settings.livekit_token_ttl_seconds))
            .with_grants(grants)
        )
        if metadata:
            token = token.with_metadata(metadata)
        return token.to_jwt()

    def create_audio_consumer_token(
        self,
        *,
        room_name: str,
        consumer_identity: str,
        consumer_name: str = "Nirikshan Audio Ingest",
        metadata: str | None = None,
    ) -> str:
        """Generate a hidden, subscribe-only JWT restricted to one call room."""
        clean_room = room_name.strip() if isinstance(room_name, str) else ""
        clean_identity = (
            consumer_identity.strip() if isinstance(consumer_identity, str) else ""
        )
        if not clean_room or not clean_identity:
            raise AppError(
                "Room name and consumer identity are required",
                code="invalid_token_request",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        if clean_identity.startswith(("caller-", "test-")):
            raise AppError(
                "Consumer identity must not reuse a caller or test participant prefix",
                code="invalid_token_request",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        api_key, api_secret = self._ensure_credentials()

        grants = api.VideoGrants(
            room_join=True,
            room=clean_room,
            can_subscribe=True,
            can_publish=False,
            can_publish_data=False,
            can_publish_sources=[],
            room_create=False,
            room_list=False,
            room_admin=False,
            room_record=False,
            hidden=True,
        )

        token = (
            api.AccessToken(api_key=api_key, api_secret=api_secret)
            .with_identity(clean_identity)
            .with_name(consumer_name.strip() or "Nirikshan Audio Ingest")
            .with_ttl(timedelta(seconds=self._settings.livekit_token_ttl_seconds))
            .with_grants(grants)
        )
        if metadata:
            token = token.with_metadata(metadata)
        return token.to_jwt()
