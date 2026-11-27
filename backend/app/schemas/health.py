"""Health check response schemas."""

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Service health status payload."""

    status: str
    service: str
    version: str
    environment: str
    timestamp: str
