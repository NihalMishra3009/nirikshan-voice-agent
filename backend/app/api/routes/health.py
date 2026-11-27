"""Health check endpoints."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.schemas.health import HealthResponse

router = APIRouter(tags=["health"])


def build_health_response(settings: Settings) -> HealthResponse:
    """Construct the canonical health payload from active settings."""
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/health", response_model=HealthResponse, summary="Service health check")
async def get_health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Return service liveness metadata."""
    return build_health_response(settings)
