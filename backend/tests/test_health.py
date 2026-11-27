"""Tests for health endpoints and configuration loading."""

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _make_client() -> TestClient:
    settings = Settings(
        app_name="nirikshan-voice-agent-test",
        app_env="test",
        app_version="0.1.0",
        log_level="WARNING",
    )
    return TestClient(create_app(settings))


def test_root_health_returns_ok() -> None:
    client = _make_client()
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "nirikshan-voice-agent" or payload["service"] == "nirikshan-voice-agent-test"
    assert "timestamp" in payload
    assert "X-Request-ID" in response.headers


def test_v1_health_returns_ok() -> None:
    client = _make_client()
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["version"] == "0.1.0"
    assert "timestamp" in payload


def test_cors_origins_parsing() -> None:
    settings = Settings(cors_origins="http://localhost:5173, https://example.com ")
    assert settings.cors_origin_list == [
        "http://localhost:5173",
        "https://example.com",
    ]
