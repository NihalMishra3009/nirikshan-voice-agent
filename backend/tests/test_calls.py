"""Automated unit and API tests for Phase 1 call lifecycle, tokens, and WebSockets."""

import asyncio

from fastapi import status
from fastapi.testclient import TestClient
from livekit import api
import pytest
from starlette.websockets import WebSocketDisconnect

from app.config import Settings
from app.core.errors import AppError
from app.main import create_app
from app.orchestrator.call_manager import CallManager
from app.orchestrator.conversation_state import CallStatus
from app.orchestrator.session_manager import CallEventHub, InMemorySessionStore
from app.services.token_service import TokenService

TEST_API_KEY = "test_lk_key_123456"
TEST_API_SECRET = "test_lk_secret_abcdefghijklmnopqrstuvwxyz_123456"


class FakeLiveKitGateway:
    """In-memory LiveKit server mock for deterministic unit tests."""

    def __init__(self, *, fail_ensure: bool = False) -> None:
        self.fail_ensure = fail_ensure
        self.created_rooms: list[str] = []
        self.deleted_rooms: list[str] = []

    async def ensure_room(self, room_name: str) -> None:
        if self.fail_ensure:
            raise AppError(
                "LiveKit media server is currently unavailable",
                code="livekit_unavailable",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        self.created_rooms.append(room_name)

    async def delete_room(self, room_name: str) -> None:
        self.deleted_rooms.append(room_name)


def _build_test_app(*, fail_ensure: bool = False) -> tuple[TestClient, FakeLiveKitGateway, Settings]:
    settings = Settings(
        app_env="test",
        log_level="WARNING",
        livekit_url="ws://localhost:7880",
        livekit_api_key=TEST_API_KEY,
        livekit_api_secret=TEST_API_SECRET,
        enable_dev_test_participant=True,
    )
    app = create_app(settings)
    fake_lk = FakeLiveKitGateway(fail_ensure=fail_ensure)
    store = InMemorySessionStore()
    hub = CallEventHub()
    manager = CallManager(
        settings=settings,
        session_store=store,
        livekit_gateway=fake_lk,
        token_service=TokenService(settings),
        event_hub=hub,
    )
    app.state.call_manager = manager
    app.state.event_hub = hub
    return TestClient(app), fake_lk, settings


def test_create_calls_generates_unique_ids_and_rooms() -> None:
    client, _, _ = _build_test_app()
    r1 = client.post("/api/v1/calls", json={"participant_name": "Caller One"})
    r2 = client.post("/api/v1/calls", json={"participant_name": "Caller Two"})

    assert r1.status_code == 201
    assert r2.status_code == 201
    d1, d2 = r1.json(), r2.json()
    assert d1["call_id"] != d2["call_id"]
    assert d1["room_name"] != d2["room_name"]
    assert d1["status"] == CallStatus.CREATED.value
    assert d2["status"] == CallStatus.CREATED.value


def test_start_call_issues_least_privilege_room_scoped_token() -> None:
    client, fake_lk, _ = _build_test_app()
    created = client.post("/api/v1/calls", json={"participant_name": "Browser A"}).json()
    call_id = created["call_id"]

    start_resp = client.post(f"/api/v1/calls/{call_id}/start")
    assert start_resp.status_code == 200
    payload = start_resp.json()

    assert payload["call_id"] == call_id
    assert payload["status"] == CallStatus.CONNECTING.value
    assert payload["livekit_url"] == "ws://localhost:7880"
    assert payload["room_name"] == created["room_name"]
    assert fake_lk.created_rooms == [created["room_name"]]

    verifier = api.TokenVerifier(api_key=TEST_API_KEY, api_secret=TEST_API_SECRET)
    claims = verifier.verify(payload["token"])
    assert claims.identity == payload["participant_identity"]
    assert claims.video.room_join is True
    assert claims.video.room == created["room_name"]
    assert claims.video.can_publish is True
    assert claims.video.can_subscribe is True
    assert claims.video.can_publish_data is False
    assert claims.video.room_create is False
    assert claims.video.room_admin is False


def test_duplicate_start_is_rejected() -> None:
    client, _, _ = _build_test_app()
    call_id = client.post("/api/v1/calls").json()["call_id"]

    first = client.post(f"/api/v1/calls/{call_id}/start")
    assert first.status_code == 200

    duplicate = client.post(f"/api/v1/calls/{call_id}/start")
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "duplicate_call_start"


def test_completed_call_cannot_be_restarted_or_ended_again() -> None:
    client, fake_lk, _ = _build_test_app()
    created = client.post("/api/v1/calls").json()
    call_id = created["call_id"]

    assert client.post(f"/api/v1/calls/{call_id}/start").status_code == 200

    end_resp = client.post(f"/api/v1/calls/{call_id}/end")
    assert end_resp.status_code == 200
    assert end_resp.json()["status"] == CallStatus.COMPLETED.value
    assert fake_lk.deleted_rooms == [created["room_name"]]

    restart_resp = client.post(f"/api/v1/calls/{call_id}/start")
    assert restart_resp.status_code == 409
    assert restart_resp.json()["error"]["code"] == "invalid_state_transition"

    reend_resp = client.post(f"/api/v1/calls/{call_id}/end")
    assert reend_resp.status_code == 409
    assert reend_resp.json()["error"]["code"] == "invalid_state_transition"


def test_livekit_unavailable_marks_call_failed() -> None:
    client, _, _ = _build_test_app(fail_ensure=True)
    call_id = client.post("/api/v1/calls").json()["call_id"]

    start_resp = client.post(f"/api/v1/calls/{call_id}/start")
    assert start_resp.status_code == 503
    assert start_resp.json()["error"]["code"] == "livekit_unavailable"

    call_state = client.get(f"/api/v1/calls/{call_id}").json()
    assert call_state["status"] == CallStatus.FAILED.value
    assert call_state["error_message"] is not None


def test_dev_test_participant_authorization_and_list_calls() -> None:
    client, _, _ = _build_test_app()
    call_id = client.post("/api/v1/calls").json()["call_id"]

    # Cannot join as test participant before call starts
    premature = client.post(f"/api/v1/calls/{call_id}/test-participant")
    assert premature.status_code == 409
    assert premature.json()["error"]["code"] == "call_not_started"

    client.post(f"/api/v1/calls/{call_id}/start")
    joined = client.post(
        f"/api/v1/calls/{call_id}/test-participant",
        json={"participant_name": "Browser B"},
    )
    assert joined.status_code == 200
    data = joined.json()
    assert data["is_test_participant"] is True
    assert data["participant_role"] == "test_participant"
    assert data["participant_identity"].startswith(f"test-{call_id}-")

    listing = client.get("/api/v1/calls").json()
    assert listing["total"] == 1
    assert listing["calls"][0]["call_id"] == call_id


def test_token_service_rejects_missing_credentials() -> None:
    service = TokenService(Settings(livekit_api_key="", livekit_api_secret=""))
    with pytest.raises(AppError) as exc_info:
        service.create_participant_token(
            room_name="nirikshan-test",
            participant_identity="caller-1",
            participant_name="Caller",
        )
    assert exc_info.value.code == "livekit_not_configured"


def test_websocket_lifecycle_session_isolation_and_binary_rejection() -> None:
    client, _, _ = _build_test_app()
    call_a = client.post("/api/v1/calls").json()
    call_b = client.post("/api/v1/calls").json()
    start_a = client.post(f"/api/v1/calls/{call_a['call_id']}/start").json()
    client.post(f"/api/v1/calls/{call_b['call_id']}/start")

    # Cross-session access must be rejected
    with pytest.raises(Exception):
        with client.websocket_connect(
            f"/api/v1/ws/calls/{call_b['call_id']}?participant_identity={start_a['participant_identity']}"
        ):
            pass

    # Authorized WebSocket receives snapshot, transitions CONNECTING -> ACTIVE, and tracks mute
    with client.websocket_connect(
        f"/api/v1/ws/calls/{call_a['call_id']}?participant_identity={start_a['participant_identity']}"
    ) as ws:
        snapshot = ws.receive_json()
        assert snapshot["event"] == "call.snapshot"

        ws.send_json({"event": "call.participant.joined"})
        joined_evt = ws.receive_json()
        active_evt = ws.receive_json()
        assert joined_evt["event"] == "call.participant.joined"
        assert active_evt["event"] == "call.active"

        ws.send_json({"event": "call.muted"})
        muted_evt = ws.receive_json()
        assert muted_evt["event"] == "call.muted"
        assert muted_evt["data"]["muted"] is True

        # Binary raw audio frames are forbidden on the application WebSocket
        ws.send_bytes(b"\x00\x01\x02\x03")
        err_evt = ws.receive_json()
        assert err_evt["event"] == "error"
        assert err_evt["data"]["code"] == "raw_audio_not_allowed"

    call_state = client.get(f"/api/v1/calls/{call_a['call_id']}").json()
    assert call_state["status"] == CallStatus.ACTIVE.value
    assert call_state["is_muted"] is True


def test_production_disables_dev_test_participant_and_masks_secrets() -> None:
    prod_settings = Settings(
        app_env="production",
        log_level="WARNING",
        livekit_url="ws://localhost:7880",
        livekit_api_key=TEST_API_KEY,
        livekit_api_secret=TEST_API_SECRET,
        enable_dev_test_participant=True,
    )
    assert prod_settings.is_dev_test_participant_allowed is False
    assert TEST_API_SECRET not in repr(prod_settings)
    assert TEST_API_KEY not in repr(prod_settings)

    app = create_app(prod_settings)
    fake_lk = FakeLiveKitGateway()
    store = InMemorySessionStore()
    hub = CallEventHub()
    app.state.call_manager = CallManager(
        settings=prod_settings,
        session_store=store,
        livekit_gateway=fake_lk,
        token_service=TokenService(prod_settings),
        event_hub=hub,
    )
    app.state.event_hub = hub
    client = TestClient(app)

    call_id = client.post("/api/v1/calls").json()["call_id"]
    start_data = client.post(f"/api/v1/calls/{call_id}/start").json()

    blocked = client.post(f"/api/v1/calls/{call_id}/test-participant")
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "dev_test_participant_disabled"

    # GET /calls and GET /calls/{id} must never return tokens or API secrets
    call_detail = client.get(f"/api/v1/calls/{call_id}").text
    assert start_data["token"] not in call_detail
    assert TEST_API_SECRET not in call_detail

    # Completing call blocks new WebSocket connections to that terminal session
    client.post(f"/api/v1/calls/{call_id}/end")
    with pytest.raises(Exception):
        with client.websocket_connect(
            f"/api/v1/ws/calls/{call_id}?participant_identity={start_data['participant_identity']}"
        ):
            pass


def test_stale_call_id_returns_404_across_endpoints() -> None:
    client, _, _ = _build_test_app()
    stale_id = "call_nonexistent_999"

    for method, url in (
        ("GET", f"/api/v1/calls/{stale_id}"),
        ("POST", f"/api/v1/calls/{stale_id}/start"),
        ("POST", f"/api/v1/calls/{stale_id}/test-participant"),
        ("POST", f"/api/v1/calls/{stale_id}/end"),
    ):
        resp = client.request(method, url)
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "call_not_found"


def test_sequential_calls_are_isolated_and_dev_cors_ports_allowed() -> None:
    client, _, _ = _build_test_app()

    # Verify persistent default CORS supports both 5173 and 5174
    for origin in ("http://localhost:5173", "http://localhost:5174"):
        cors_resp = client.options(
            "/api/v1/calls",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
            },
        )
        assert cors_resp.status_code == 200
        assert cors_resp.headers.get("access-control-allow-origin") == origin

    # First call lifecycle
    call1 = client.post("/api/v1/calls").json()
    client.post(f"/api/v1/calls/{call1['call_id']}/start")
    client.post(f"/api/v1/calls/{call1['call_id']}/test-participant")
    ended1 = client.post(f"/api/v1/calls/{call1['call_id']}/end").json()
    assert ended1["status"] == CallStatus.COMPLETED.value

    # Second sequential call must have distinct call_id/room and zero participants from call 1
    call2 = client.post("/api/v1/calls").json()
    assert call2["call_id"] != call1["call_id"]
    assert call2["room_name"] != call1["room_name"]
    assert len(call2["participants"]) == 1
    assert call2["participants"][0]["identity"] == call2["primary_identity"]


def test_terminal_call_completed_closes_all_ws_subscribers_and_cleans_registry() -> None:
    client, _, _ = _build_test_app()
    call_id = client.post("/api/v1/calls").json()["call_id"]
    start_data = client.post(f"/api/v1/calls/{call_id}/start").json()
    test_data = client.post(f"/api/v1/calls/{call_id}/test-participant").json()
    hub: CallEventHub = client.app.state.event_hub  # type: ignore[attr-defined]

    with (
        client.websocket_connect(
            f"/api/v1/ws/calls/{call_id}?participant_identity={start_data['participant_identity']}"
        ) as primary_ws,
        client.websocket_connect(
            f"/api/v1/ws/calls/{call_id}?participant_identity={test_data['participant_identity']}"
        ) as test_ws,
    ):
        assert primary_ws.receive_json()["event"] == "call.snapshot"
        assert test_ws.receive_json()["event"] == "call.snapshot"
        assert len(hub._connections.get(call_id, ())) == 2

        end_resp = client.post(f"/api/v1/calls/{call_id}/end")
        assert end_resp.status_code == 200
        assert end_resp.json()["status"] == CallStatus.COMPLETED.value

        # Both subscribers receive call.ending -> call.completed in order before close.
        assert primary_ws.receive_json()["event"] == "call.ending"
        assert test_ws.receive_json()["event"] == "call.ending"
        assert primary_ws.receive_json()["event"] == "call.completed"
        assert test_ws.receive_json()["event"] == "call.completed"

        with pytest.raises(WebSocketDisconnect) as primary_close:
            primary_ws.receive_json()
        assert primary_close.value.code == 1000

        with pytest.raises(WebSocketDisconnect) as test_close:
            test_ws.receive_json()
        assert test_close.value.code == 1000

    assert call_id not in hub._connections


def test_terminal_call_failed_closes_all_ws_subscribers_and_cleans_registry() -> None:
    client, _, _ = _build_test_app()
    call_id = client.post("/api/v1/calls").json()["call_id"]
    start_data = client.post(f"/api/v1/calls/{call_id}/start").json()
    test_data = client.post(f"/api/v1/calls/{call_id}/test-participant").json()
    hub: CallEventHub = client.app.state.event_hub  # type: ignore[attr-defined]

    with (
        client.websocket_connect(
            f"/api/v1/ws/calls/{call_id}?participant_identity={start_data['participant_identity']}"
        ) as primary_ws,
        client.websocket_connect(
            f"/api/v1/ws/calls/{call_id}?participant_identity={test_data['participant_identity']}"
        ) as test_ws,
    ):
        assert primary_ws.receive_json()["event"] == "call.snapshot"
        assert test_ws.receive_json()["event"] == "call.snapshot"
        assert len(hub._connections.get(call_id, ())) == 2

        primary_ws.send_json({"event": "call.failed", "data": {"message": "Device error"}})

        assert primary_ws.receive_json()["event"] == "call.failed"
        assert test_ws.receive_json()["event"] == "call.failed"

        with pytest.raises(WebSocketDisconnect) as primary_close:
            primary_ws.receive_json()
        assert primary_close.value.code == 1000

        with pytest.raises(WebSocketDisconnect) as test_close:
            test_ws.receive_json()
        assert test_close.value.code == 1000

    assert call_id not in hub._connections
    assert client.get(f"/api/v1/calls/{call_id}").json()["status"] == CallStatus.FAILED.value


def test_close_call_is_idempotent_and_handles_already_closed_sockets() -> None:
    class _FakeSocket:
        def __init__(self, *, fail_close: bool = False) -> None:
            self.fail_close = fail_close
            self.close_calls: list[tuple[int, str]] = []

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.close_calls.append((code, reason))
            if self.fail_close:
                raise RuntimeError("socket already closed")

    async def _run() -> None:
        hub = CallEventHub()
        ok_ws = _FakeSocket()
        broken_ws = _FakeSocket(fail_close=True)
        await hub.connect("call_123", ok_ws)  # type: ignore[arg-type]
        await hub.connect("call_123", broken_ws)  # type: ignore[arg-type]

        await hub.close_call("call_123", code=1000, reason="call_completed")
        # Repeated close_call and disconnect must be no-ops with zero errors.
        await hub.close_call("call_123", code=1000, reason="call_completed")
        await hub.disconnect("call_123", ok_ws)  # type: ignore[arg-type]

        assert ok_ws.close_calls == [(1000, "call_completed")]
        assert broken_ws.close_calls == [(1000, "call_completed")]
        assert "call_123" not in hub._connections

    asyncio.run(_run())
