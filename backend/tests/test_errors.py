"""Tests for structured error handling."""

from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.errors import AppError
from app.main import create_app


def test_not_found_returns_structured_error() -> None:
    client = TestClient(create_app(Settings(log_level="WARNING")))
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "http_404"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


def test_app_error_returns_structured_error() -> None:
    app = create_app(Settings(log_level="WARNING"))
    test_router = APIRouter()

    @test_router.get("/_test/app-error")
    async def trigger_app_error() -> None:
        raise AppError(
            "Invalid state",
            code="invalid_state",
            status_code=409,
            details={"reason": "conflict"},
        )

    app.include_router(test_router)
    client = TestClient(app)

    response = client.get("/_test/app-error")
    assert response.status_code == 409
    body = response.json()
    assert body["error"]["code"] == "invalid_state"
    assert body["error"]["message"] == "Invalid state"
    assert body["error"]["details"] == {"reason": "conflict"}
    assert body["error"]["request_id"] is not None


def test_unhandled_exception_does_not_leak_internal_details() -> None:
    app = create_app(Settings(log_level="CRITICAL"))
    test_router = APIRouter()

    @test_router.get("/_test/crash")
    async def trigger_crash() -> None:
        raise RuntimeError("sensitive internal trace detail")

    app.include_router(test_router)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/_test/crash")
    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "internal_server_error"
    assert "sensitive internal trace detail" not in str(body)
