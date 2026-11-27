"""Unit and API integration tests for Phase 2 Milestone 2C (AudioIngestionCoordinator + Audio Health API)."""

import asyncio
import json
import struct
from typing import Any

from fastapi.testclient import TestClient
from livekit import rtc
import pytest

from app.config import Settings
from app.main import create_app
from app.media import (
    AudioIngestionCoordinator,
    BorrowerPresenceStatus,
    LiveKitAudioConsumer,
)
from app.orchestrator.call_manager import CallManager
from app.orchestrator.conversation_state import CallStatus
from app.orchestrator.session_manager import CallEventHub, InMemorySessionStore
from app.services.token_service import TokenService

TEST_API_KEY = "test_lk_key_123456"
TEST_API_SECRET = "test_lk_secret_abcdefghijklmnopqrstuvwxyz_123456"


def _pcm_frame(amplitude: int = 1500) -> rtc.AudioFrame:
    return rtc.AudioFrame(
        data=struct.pack("<320h", *([amplitude] * 320)),
        sample_rate=16000,
        num_channels=1,
        samples_per_channel=320,
    )


class _FakePermissions:
    hidden = False


class _FakePublication:
    def __init__(self, sid: str, track: Any) -> None:
        self.sid = sid
        self.kind = rtc.TrackKind.KIND_AUDIO
        self.source = rtc.TrackSource.SOURCE_MICROPHONE
        self.track = track
        self.subscribed = True


class _FakeTrack:
    def __init__(self, sid: str) -> None:
        self.sid = sid


class _FakeParticipant:
    def __init__(self, identity: str, track_sid: str) -> None:
        self.identity = identity
        self.permissions = _FakePermissions()
        track = _FakeTrack(track_sid)
        self.track_publications = {track_sid: _FakePublication(track_sid, track)}


class _FakeAudioStream:
    def __init__(self, frames: list[rtc.AudioFrame]) -> None:
        self._queue: asyncio.Queue[rtc.AudioFrame | None] = asyncio.Queue()
        for f in frames:
            self._queue.put_nowait(f)
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self) -> rtc.AudioFrameEvent:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return rtc.AudioFrameEvent(frame=item)

    async def aclose(self) -> None:
        self.closed = True
        self._queue.put_nowait(None)


class _FakeRoom:
    def __init__(self, room_name: str, borrower_id: str | None = None, *, fail: bool = False) -> None:
        self.name = room_name
        self._fail = fail
        self.remote_participants = (
            {borrower_id: _FakeParticipant(borrower_id, f"TR_{borrower_id[-4:]}")}
            if borrower_id
            else {}
        )
        self.handlers: dict[str, list[Any]] = {}
        self.disconnect_calls = 0

    def on(self, event: str, cb: Any) -> Any:
        self.handlers.setdefault(event, []).append(cb)
        return cb

    async def connect(self, url: str, token: str, options: Any = None) -> None:
        if self._fail:
            raise RuntimeError("fake livekit offline")

    async def disconnect(self) -> None:
        self.disconnect_calls += 1


class _FakeLiveKitGateway:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    async def ensure_room(self, room_name: str) -> None:
        self.events.append(("ensure_room", room_name))

    async def delete_room(self, room_name: str) -> None:
        self.events.append(("delete_room", room_name))


def _build_2c_app(
    *,
    fail_consumer: bool = False,
    livekit_public_url: str | None = None,
) -> tuple[Any, _FakeLiveKitGateway, AudioIngestionCoordinator, list[LiveKitAudioConsumer]]:
    settings = Settings(
        app_env="test",
        log_level="WARNING",
        livekit_url="ws://livekit:7880",
        livekit_public_url=livekit_public_url,
        livekit_api_key=TEST_API_KEY,
        livekit_api_secret=TEST_API_SECRET,
        enable_dev_test_participant=True,
    )
    app = create_app(settings)
    fake_lk = _FakeLiveKitGateway()
    store = InMemorySessionStore()
    hub = CallEventHub()
    tokens = TokenService(settings)
    created_consumers: list[LiveKitAudioConsumer] = []

    def _consumer_factory(**kwargs: Any) -> LiveKitAudioConsumer:
        borrower = kwargs["expected_borrower_identity"]
        room = _FakeRoom(
            kwargs["room_name"],
            None if fail_consumer else borrower,
            fail=fail_consumer,
        )
        stream = _FakeAudioStream([_pcm_frame(2000), _pcm_frame(2100)])
        consumer = LiveKitAudioConsumer(
            call_id=kwargs["call_id"],
            room_name=kwargs["room_name"],
            expected_borrower_identity=borrower,
            settings=kwargs["settings"],
            token_service=kwargs["token_service"],
            sink=kwargs.get("sink"),
            on_state_change=kwargs.get("on_state_change"),
            room_factory=lambda r=room: r,
            audio_stream_factory=lambda s=stream, **_: s,
            presence_checker=lambda r, i: asyncio.sleep(
                0, result=BorrowerPresenceStatus(in_room=True, has_microphone_track=True)
            ),
            max_connect_retries=1,
            connect_retry_backoffs=(0.0,),
            borrower_join_timeout_seconds=None,
        )
        created_consumers.append(consumer)
        return consumer

    coordinator = AudioIngestionCoordinator(
        settings=settings,
        token_service=tokens,
        event_hub=hub,
        consumer_factory=_consumer_factory,
    )
    manager = CallManager(
        settings=settings,
        session_store=store,
        livekit_gateway=fake_lk,
        token_service=tokens,
        event_hub=hub,
        audio_coordinator=coordinator,
    )
    app.state.call_manager = manager
    app.state.event_hub = hub
    app.state.audio_coordinator = coordinator
    return app, fake_lk, coordinator, created_consumers


def test_audio_health_unknown_call_returns_404_and_public_url_returned() -> None:
    app, _, _, _ = _build_2c_app(livekit_public_url="ws://localhost:7880")
    with TestClient(app) as client:
        missing = client.get("/api/v1/calls/call_missing/audio-health")
        assert missing.status_code == 404

        created = client.post("/api/v1/calls", json={"participant_name": "Borrower A"}).json()
        started = client.post(f"/api/v1/calls/{created['call_id']}/start").json()
        # Browser receives livekit_public_url while consumer connects internally
        assert started["livekit_url"] == "ws://localhost:7880"


def test_coordinator_prevents_duplicates_exposes_health_and_detaches_before_delete_room() -> None:
    app, fake_lk, coordinator, created_consumers = _build_2c_app()

    with TestClient(app) as client:
        created = client.post("/api/v1/calls", json={"participant_name": "Borrower A"}).json()
        call_id = created["call_id"]
        room_name = created["room_name"]

        assert client.post(f"/api/v1/calls/{call_id}/start").status_code == 200
        client.get("/api/v1/calls").raise_for_status()

        # Wait briefly for background consumer attach & frame ingestion
        import time

        deadline = time.monotonic() + 2.0
        health_payload: dict[str, Any] = {}
        while time.monotonic() < deadline:
            health_resp = client.get(f"/api/v1/calls/{call_id}/audio-health")
            assert health_resp.status_code == 200
            health_payload = health_resp.json()
            if health_payload["frames_received"] >= 2:
                break
            time.sleep(0.02)

        assert health_payload["call_id"] == call_id
        assert health_payload["consumer_state"] == "STREAMING"
        assert health_payload["ingestion_status"] == "STREAMING"
        assert health_payload["frames_received"] == 2
        assert health_payload["frames_dropped"] == 0
        assert "payload" not in json.dumps(health_payload)
        assert len(created_consumers) == 1

        # End call: consumer MUST detach cleanly BEFORE delete_room()
        end_resp = client.post(f"/api/v1/calls/{call_id}/end")
        assert end_resp.status_code == 200
        assert end_resp.json()["status"] == CallStatus.COMPLETED.value

        after_end = client.get(f"/api/v1/calls/{call_id}/audio-health").json()
        assert after_end["consumer_state"] == "STOPPED"
        assert after_end["ingestion_status"] == "STOPPED"
        assert after_end["frames_received"] == 2
        assert ("delete_room", room_name) in fake_lk.events


def test_consumer_failure_is_non_fatal_to_phase1_call() -> None:
    app, _, _, _ = _build_2c_app(fail_consumer=True)

    with TestClient(app) as client:
        call_id = client.post("/api/v1/calls").json()["call_id"]
        start_resp = client.post(f"/api/v1/calls/{call_id}/start")
        assert start_resp.status_code == 200

        import time

        health = {}
        for _ in range(50):
            health = client.get(f"/api/v1/calls/{call_id}/audio-health").json()
            if health["consumer_state"] == "FAILED":
                break
            time.sleep(0.02)

        assert health["consumer_state"] == "FAILED"
        assert health["ingestion_status"] == "DEGRADED"
        assert client.get(f"/api/v1/calls/{call_id}").json()["status"] == "CONNECTING"


def test_ws_recovery_auth_rejects_spoofed_identity_and_ignores_test_participant() -> None:
    async def _run() -> None:
        settings = Settings(
            app_env="test",
            livekit_api_key=TEST_API_KEY,
            livekit_api_secret=TEST_API_SECRET,
            enable_audio_ingestion=False,
        )
        store = InMemorySessionStore()
        hub = CallEventHub()
        fake_lk = _FakeLiveKitGateway()
        tokens = TokenService(settings)
        coord = AudioIngestionCoordinator(settings=settings, token_service=tokens, event_hub=hub)
        calls_seen: list[tuple[str, str]] = []

        async def _spy_notify(*, call_id: str, participant_identity: str, event_name: str) -> bool:
            calls_seen.append((participant_identity, event_name))
            return True

        coord.notify_borrower_signal = _spy_notify  # type: ignore[method-assign]
        manager = CallManager(
            settings=settings,
            session_store=store,
            livekit_gateway=fake_lk,
            token_service=tokens,
            event_hub=hub,
            audio_coordinator=coord,
        )

        created = await manager.create_call("Borrower")
        call_id = created.call_id
        await manager.start_call(call_id)
        test_joined = await manager.join_test_participant(call_id)

        # Spoofed payload identity MUST be rejected
        with pytest.raises(Exception) as exc_info:
            await manager.handle_client_event(
                call_id=call_id,
                participant_identity=created.primary_identity,
                event_name="call.audio.published",
                data={"participant_identity": "caller-attacker-999999"},
            )
        assert getattr(exc_info.value, "status_code", None) == 403
        assert calls_seen == []

        # Test participant audio event MUST NOT trigger borrower audio recovery
        await manager.handle_client_event(
            call_id=call_id,
            participant_identity=test_joined.participant_identity,
            event_name="call.audio.published",
            data={},
        )
        assert calls_seen == []

        # Authenticated primary borrower audio event triggers recovery
        await manager.handle_client_event(
            call_id=call_id,
            participant_identity=created.primary_identity,
            event_name="call.audio.published",
            data={},
        )
        assert calls_seen == [(created.primary_identity, "call.audio.published")]

    asyncio.run(_run())


def test_lifespan_shutdown_detaches_simultaneous_calls() -> None:
    app, _, _, consumers = _build_2c_app()

    with TestClient(app) as client:
        c1 = client.post("/api/v1/calls", json={"participant_name": "Borrower 1"}).json()["call_id"]
        c2 = client.post("/api/v1/calls", json={"participant_name": "Borrower 2"}).json()["call_id"]
        assert client.post(f"/api/v1/calls/{c1}/start").status_code == 200
        assert client.post(f"/api/v1/calls/{c2}/start").status_code == 200

        import time

        for _ in range(50):
            h1 = client.get(f"/api/v1/calls/{c1}/audio-health").json()
            h2 = client.get(f"/api/v1/calls/{c2}/audio-health").json()
            if h1["frames_received"] >= 2 and h2["frames_received"] >= 2:
                break
            time.sleep(0.02)

        assert h1["expected_borrower_identity"] != h2["expected_borrower_identity"]
        assert len(consumers) == 2

    # Exiting TestClient runs FastAPI lifespan shutdown_all()
    assert all(c.state.value == "STOPPED" for c in consumers)
