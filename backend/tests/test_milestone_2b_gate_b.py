"""Focused unit and pipeline tests for Phase 2 Milestone 2B Gate B (Recovery & Cleanup)."""

import asyncio
import struct
from typing import Any

from livekit import rtc
import pytest

from app.config import Settings
from app.media import (
    AudioConsumerState,
    BorrowerPresenceStatus,
    LiveKitAudioConsumer,
)
from app.schemas.audio import (
    AUDIO_PAYLOAD_BYTES,
    AudioFramePacket,
    StreamHealthMetrics,
)
from app.services.token_service import TokenService

TEST_API_KEY = "test_lk_key_123456"
TEST_API_SECRET = "test_lk_secret_abcdefghijklmnopqrstuvwxyz_123456"


def _pcm_frame(fill_value: int = 1234) -> rtc.AudioFrame:
    return rtc.AudioFrame(
        data=struct.pack("<320h", *([fill_value] * 320)),
        sample_rate=16000,
        num_channels=1,
        samples_per_channel=320,
    )


class _FakePermissions:
    hidden = False


class _FakePublication:
    def __init__(
        self,
        *,
        sid: str,
        kind: int = rtc.TrackKind.KIND_AUDIO,
        source: int = rtc.TrackSource.SOURCE_MICROPHONE,
        track: Any = None,
        subscribed: bool = False,
    ) -> None:
        self.sid = sid
        self.kind = kind
        self.source = source
        self.track = track
        self.subscribed = subscribed
        self.subscribe_calls: list[bool] = []

    def set_subscribed(self, subscribed: bool) -> None:
        self.subscribe_calls.append(subscribed)
        self.subscribed = subscribed


class _FakeTrack:
    def __init__(self, sid: str) -> None:
        self.sid = sid


class _FakeParticipant:
    def __init__(
        self,
        identity: str,
        publications: dict[str, _FakePublication] | None = None,
    ) -> None:
        self.identity = identity
        self.permissions = _FakePermissions()
        self.track_publications = publications or {}


class _FakeAudioStream:
    def __init__(self, frames: list[rtc.AudioFrame] | None = None) -> None:
        self._queue: asyncio.Queue[rtc.AudioFrame | None] = asyncio.Queue()
        for frame in frames or []:
            self._queue.put_nowait(frame)
        self.closed = False

    def push_frame(self, frame: rtc.AudioFrame) -> None:
        self._queue.put_nowait(frame)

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
    def __init__(
        self,
        *,
        room_name: str,
        connect_error: Exception | None = None,
        initial_participants: dict[str, _FakeParticipant] | None = None,
    ) -> None:
        self.name = room_name
        self._connect_error = connect_error
        self.remote_participants = initial_participants or {}
        self.handlers: dict[str, list[Any]] = {}
        self.connect_calls: list[tuple[str, str, Any]] = []
        self.disconnect_calls = 0

    def on(self, event: str, callback: Any) -> Any:
        self.handlers.setdefault(event, []).append(callback)
        return callback

    def emit(self, event: str, *args: Any) -> None:
        for cb in list(self.handlers.get(event, [])):
            cb(*args)

    async def connect(self, url: str, token: str, options: Any = None) -> None:
        self.connect_calls.append((url, token, options))
        if self._connect_error is not None:
            raise self._connect_error

    async def disconnect(self) -> None:
        self.disconnect_calls += 1


class _RecordingSink:
    def __init__(self) -> None:
        self.packets: list[AudioFramePacket] = []
        self.started: list[StreamHealthMetrics] = []
        self.stopped: list[StreamHealthMetrics] = []

    async def on_stream_started(self, metrics: StreamHealthMetrics) -> None:
        self.started.append(metrics)

    async def on_audio_frame(self, frame: AudioFramePacket) -> None:
        self.packets.append(frame)

    async def on_stream_stopped(self, metrics: StreamHealthMetrics) -> None:
        self.stopped.append(metrics)


def _settings(**overrides: Any) -> Settings:
    defaults = {
        "app_env": "test",
        "livekit_url": "ws://livekit:7880",
        "livekit_api_key": TEST_API_KEY,
        "livekit_api_secret": TEST_API_SECRET,
        "audio_sdk_queue_capacity": 25,
        "audio_buffer_max_frames": 25,
        "audio_consumer_max_reconnects": 3,
    }
    defaults.update(overrides)
    return Settings(**defaults)


# ---------------------------------------------------------------------------
# 1. Bounded initial connection retries & consumer identity rotation
# ---------------------------------------------------------------------------


def test_bounded_initial_connect_retries_exhaust_and_fail_cleanly() -> None:
    async def _run() -> None:
        cfg = _settings(audio_consumer_max_reconnects=3)
        created_rooms: list[_FakeRoom] = []

        def _make_failing_room() -> _FakeRoom:
            r = _FakeRoom(
                room_name="nirikshan-call_retry_fail",
                connect_error=RuntimeError("transient failure"),
            )
            created_rooms.append(r)
            return r

        consumer = LiveKitAudioConsumer(
            call_id="call_retry_fail",
            room_name="nirikshan-call_retry_fail",
            expected_borrower_identity="caller-call_retry_fail-111111",
            settings=cfg,
            token_service=TokenService(cfg),
            room_factory=_make_failing_room,
            connect_retry_backoffs=(0.0, 0.0, 0.0),
        )
        initial_id = consumer.consumer_identity

        with pytest.raises(RuntimeError):
            await consumer.start()

        # 1 initial attempt + 3 bounded retries = 4 attempts total, each cleaned up
        assert consumer.connect_attempts_used == 4
        assert len(created_rooms) == 4
        assert all(r.disconnect_calls == 1 for r in created_rooms)
        assert consumer.state == AudioConsumerState.FAILED
        # Identity rotated across retry attempts
        assert len(consumer.previous_consumer_identities) == 3
        assert consumer.consumer_identity != initial_id

    asyncio.run(_run())


def test_bounded_initial_connect_recovers_on_third_attempt() -> None:
    async def _run() -> None:
        cfg = _settings()
        attempt = 0
        rooms: list[_FakeRoom] = []

        def _flaky_room() -> _FakeRoom:
            nonlocal attempt
            attempt += 1
            err = RuntimeError("flaky") if attempt < 3 else None
            r = _FakeRoom(room_name="nirikshan-call_flaky", connect_error=err)
            rooms.append(r)
            return r

        consumer = LiveKitAudioConsumer(
            call_id="call_flaky",
            room_name="nirikshan-call_flaky",
            expected_borrower_identity="caller-call_flaky-111111",
            settings=cfg,
            token_service=TokenService(cfg),
            room_factory=_flaky_room,
            connect_retry_backoffs=(0.0, 0.0, 0.0),
            borrower_join_timeout_seconds=None,
        )

        await consumer.start()
        assert consumer.state == AudioConsumerState.WAITING_FOR_BORROWER
        assert consumer.connect_attempts_used == 3
        assert len(consumer.previous_consumer_identities) == 2

        await consumer.stop()
        assert consumer.state == AudioConsumerState.STOPPED

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 2. Late-borrower join & late mic publication recovery (bounded to 1)
# ---------------------------------------------------------------------------


def test_late_mic_publication_recovers_once_via_bounded_probe_with_fresh_identity() -> None:
    async def _run() -> None:
        cfg = _settings()
        borrower_id = "caller-call_late_mic-aaaaaa"
        # Scenario: borrower joined BEFORE timeout without publishing mic -> borrower_mic_timeout
        borrower_no_mic = _FakeParticipant(borrower_id, publications={})
        room1 = _FakeRoom(
            room_name="nirikshan-call_late_mic",
            initial_participants={borrower_id: borrower_no_mic},
        )

        late_track = _FakeTrack("TR_LATE_MIC")
        late_pub = _FakePublication(sid="TR_LATE_MIC", track=late_track, subscribed=True)
        borrower_with_mic = _FakeParticipant(borrower_id, publications={"TR_LATE_MIC": late_pub})
        room2 = _FakeRoom(
            room_name="nirikshan-call_late_mic",
            initial_participants={borrower_id: borrower_with_mic},
        )

        rooms = [room1, room2]
        streams: list[_FakeAudioStream] = []

        def _room_factory() -> _FakeRoom:
            return rooms.pop(0)

        def _stream_factory(**_: Any) -> _FakeAudioStream:
            s = _FakeAudioStream(frames=[_pcm_frame(2000), _pcm_frame(2100)])
            streams.append(s)
            return s

        probe_calls = 0

        async def _presence_checker(room: str, identity: str) -> BorrowerPresenceStatus:
            nonlocal probe_calls
            probe_calls += 1
            # 1st probe: mic still unpublished; 2nd probe: mic published!
            if probe_calls == 1:
                return BorrowerPresenceStatus(in_room=True, has_microphone_track=False)
            return BorrowerPresenceStatus(in_room=True, has_microphone_track=True)

        sink = _RecordingSink()
        consumer = LiveKitAudioConsumer(
            call_id="call_late_mic",
            room_name="nirikshan-call_late_mic",
            expected_borrower_identity=borrower_id,
            settings=cfg,
            token_service=TokenService(cfg),
            sink=sink,
            room_factory=_room_factory,
            audio_stream_factory=_stream_factory,
            presence_checker=_presence_checker,
            connect_retry_backoffs=(0.0, 0.0, 0.0),
            borrower_join_timeout_seconds=0.04,
            recovery_track_wait_seconds=1.0,
            recovery_probe_intervals_seconds=(0.02, 0.02, 0.02),
        )
        initial_consumer_id = consumer.consumer_identity

        await consumer.start()
        # Wait for 40ms watchdog -> DEGRADED -> probe #1 (no mic) -> probe #2 (mic!) -> STREAMING
        await asyncio.sleep(0.20)

        assert room1.disconnect_calls == 1
        assert consumer.state == AudioConsumerState.STREAMING
        assert consumer.recovery_attempts == 1
        assert consumer.consumer_identity != initial_consumer_id
        assert initial_consumer_id in consumer.previous_consumer_identities
        assert len(sink.packets) == 2
        assert [p.sequence_number for p in sink.packets] == [0, 1]
        # First resumed frame after recovery MUST carry discontinuity=True
        assert sink.packets[0].discontinuity is True
        assert sink.packets[1].discontinuity is False

        # Second recovery attempt is rejected cleanly
        second_try = await consumer.trigger_late_recovery(source="duplicate_event")
        assert second_try is False
        assert consumer.recovery_attempts == 1

        await consumer.stop()
        assert consumer.state == AudioConsumerState.STOPPED

    asyncio.run(_run())


def test_late_recovery_enforces_single_attempt_and_15s_track_wait_failure() -> None:
    async def _run() -> None:
        cfg = _settings()
        borrower_id = "caller-call_rec_cap-111111"
        room1 = _FakeRoom(room_name="nirikshan-call_rec_cap")
        room2 = _FakeRoom(room_name="nirikshan-call_rec_cap")  # borrower absent / sends no track
        rooms = [room1, room2]

        presence_state = {"in_room": False, "mic": False}

        async def _presence_checker(room: str, identity: str) -> BorrowerPresenceStatus:
            return BorrowerPresenceStatus(
                in_room=presence_state["in_room"],
                has_microphone_track=presence_state["mic"],
            )

        consumer = LiveKitAudioConsumer(
            call_id="call_rec_cap",
            room_name="nirikshan-call_rec_cap",
            expected_borrower_identity=borrower_id,
            settings=cfg,
            token_service=TokenService(cfg),
            room_factory=lambda: rooms.pop(0),
            presence_checker=_presence_checker,
            connect_retry_backoffs=(0.0, 0.0, 0.0),
            borrower_join_timeout_seconds=0.03,
            recovery_track_wait_seconds=0.05,  # Represents 15s wait in test time
            recovery_probe_intervals_seconds=(),
        )

        await consumer.start()
        await asyncio.sleep(0.08)

        assert consumer.state == AudioConsumerState.DEGRADED
        assert consumer.degraded_reason == "borrower_join_timeout"
        assert consumer.recovery_attempts == 0

        # Unverified trigger (no mic published) does NOT burn the recovery attempt
        assert await consumer.trigger_late_recovery(source="premature_ws") is False
        assert consumer.recovery_attempts == 0

        # Verified mic trigger launches single recovery even under concurrent duplicate calls
        presence_state["in_room"] = True
        presence_state["mic"] = True
        results = await asyncio.gather(
            consumer.trigger_late_recovery(source="ws_1"),
            consumer.trigger_late_recovery(source="ws_2"),
            consumer.trigger_late_recovery(source="ws_3"),
        )
        assert results.count(True) == 1
        assert consumer.recovery_attempts == 1

        # Wait past recovery_track_wait_seconds without frames -> terminal DEGRADED (recovery_failed)
        await asyncio.sleep(0.10)
        assert consumer.state == AudioConsumerState.DEGRADED
        assert consumer.degraded_reason == "recovery_failed"
        assert room2.disconnect_calls == 1
        assert await consumer.trigger_late_recovery(source="after_fail") is False
        assert consumer.recovery_attempts == 1

        await consumer.stop()
        assert consumer.state == AudioConsumerState.STOPPED

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. Sequence continuity + discontinuity after unexpected disconnect & reconnect
# ---------------------------------------------------------------------------


def test_unexpected_disconnect_reconnects_preserves_sequence_and_marks_discontinuity() -> None:
    async def _run() -> None:
        cfg = _settings(audio_consumer_max_reconnects=2)
        borrower_id = "caller-call_reconn-111111"

        track1 = _FakeTrack("TR_1")
        pub1 = _FakePublication(sid="TR_1", track=track1, subscribed=True)
        room1 = _FakeRoom(
            room_name="nirikshan-call_reconn",
            initial_participants={borrower_id: _FakeParticipant(borrower_id, {"TR_1": pub1})},
        )

        # Simulate brand-new track SID after reconnect (proves global sequence continuity!)
        track2 = _FakeTrack("TR_2")
        pub2 = _FakePublication(sid="TR_2", track=track2, subscribed=True)
        room2 = _FakeRoom(
            room_name="nirikshan-call_reconn",
            initial_participants={borrower_id: _FakeParticipant(borrower_id, {"TR_2": pub2})},
        )

        rooms = [room1, room2]
        stream1 = _FakeAudioStream(frames=[_pcm_frame(100), _pcm_frame(200)])
        stream2 = _FakeAudioStream(frames=[_pcm_frame(300), _pcm_frame(400)])
        streams = [stream1, stream2]

        sink = _RecordingSink()
        consumer = LiveKitAudioConsumer(
            call_id="call_reconn",
            room_name="nirikshan-call_reconn",
            expected_borrower_identity=borrower_id,
            settings=cfg,
            token_service=TokenService(cfg),
            sink=sink,
            room_factory=lambda: rooms.pop(0),
            audio_stream_factory=lambda **_: streams.pop(0),
            connect_retry_backoffs=(0.0, 0.0),
            reconnect_backoffs=(0.0, 0.0),
            borrower_join_timeout_seconds=None,
            recovery_track_wait_seconds=1.0,
        )
        id_before = consumer.consumer_identity

        await consumer.start()
        await asyncio.sleep(0.05)
        assert [p.sequence_number for p in sink.packets] == [0, 1]
        assert [p.discontinuity for p in sink.packets] == [False, False]

        # Simulate unexpected server/network disconnect mid-stream
        room1.emit("disconnected", "network_drop")
        await asyncio.sleep(0.10)

        assert consumer.state == AudioConsumerState.STREAMING
        assert consumer.reconnect_attempts_used == 1
        assert consumer.consumer_identity != id_before
        assert stream1.closed is True
        assert [p.sequence_number for p in sink.packets] == [0, 1, 2, 3]
        assert [p.estimated_stream_offset_ms for p in sink.packets] == [0, 20, 40, 60]
        assert [p.discontinuity for p in sink.packets] == [False, False, True, False]
        assert all(len(p.payload) == AUDIO_PAYLOAD_BYTES == 640 for p in sink.packets)

        await consumer.stop()
        assert consumer.state == AudioConsumerState.STOPPED
        assert stream2.closed is True
        assert room2.disconnect_calls == 1
        # Idempotent cleanup
        await consumer.stop()
        assert room2.disconnect_calls == 1

    asyncio.run(_run())


def test_unexpected_disconnect_exhausting_reconnects_cleans_up_to_degraded() -> None:
    async def _run() -> None:
        cfg = _settings(audio_consumer_max_reconnects=2)
        borrower_id = "caller-call_reconn_fail-111111"
        track1 = _FakeTrack("TR_1")
        pub1 = _FakePublication(sid="TR_1", track=track1, subscribed=True)
        room1 = _FakeRoom(
            room_name="nirikshan-call_reconn_fail",
            initial_participants={borrower_id: _FakeParticipant(borrower_id, {"TR_1": pub1})},
        )
        failed_reconnect_rooms = [
            _FakeRoom(
                room_name="nirikshan-call_reconn_fail",
                connect_error=RuntimeError("still offline"),
            )
            for _ in range(2)
        ]
        rooms = [room1, *failed_reconnect_rooms]
        stream1 = _FakeAudioStream(frames=[_pcm_frame(500)])

        sink = _RecordingSink()
        consumer = LiveKitAudioConsumer(
            call_id="call_reconn_fail",
            room_name="nirikshan-call_reconn_fail",
            expected_borrower_identity=borrower_id,
            settings=cfg,
            token_service=TokenService(cfg),
            sink=sink,
            room_factory=lambda: rooms.pop(0),
            audio_stream_factory=lambda **_: stream1,
            connect_retry_backoffs=(0.0, 0.0),
            reconnect_backoffs=(0.0, 0.0),
            borrower_join_timeout_seconds=None,
        )

        await consumer.start()
        await asyncio.sleep(0.05)
        assert consumer.state == AudioConsumerState.STREAMING

        room1.emit("disconnected", "server_restart")
        await asyncio.sleep(0.10)

        assert consumer.state == AudioConsumerState.DEGRADED
        assert consumer.degraded_reason == "reconnect_exhausted"
        assert consumer.reconnect_attempts_used == 2
        assert stream1.closed is True
        assert room1.disconnect_calls == 1
        assert all(r.disconnect_calls == 1 for r in failed_reconnect_rooms)

        # Idempotent cleanup after DEGRADED
        await consumer.stop()
        assert consumer.state == AudioConsumerState.STOPPED

    asyncio.run(_run())
