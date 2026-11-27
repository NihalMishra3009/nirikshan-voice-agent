"""Unit and pipeline tests for Phase 2 Milestone 2B Gate A (LiveKitAudioConsumer)."""

import asyncio
from datetime import datetime, timezone
import struct
from typing import Any

from livekit import api, rtc
import numpy as np
import pytest

from app.config import Settings
from app.media import (
    AudioConsumerState,
    LiveKitAudioConsumer,
    is_authorized_borrower_participant,
    is_borrower_microphone_publication,
)
from app.schemas.audio import (
    AUDIO_PAYLOAD_BYTES,
    AUDIO_SAMPLE_RATE,
    AUDIO_SAMPLES_PER_CHANNEL,
    AudioFramePacket,
    AudioIngestionStatus,
    StreamHealthMetrics,
)
from app.services.token_service import TokenService

TEST_API_KEY = "test_lk_key_123456"
TEST_API_SECRET = "test_lk_secret_abcdefghijklmnopqrstuvwxyz_123456"


def _sine_pcm_bytes(samples: int = 320, *, amplitude: int = 8000, freq_hz: float = 440.0) -> bytes:
    t = np.arange(samples, dtype=np.float64) / 16000.0
    wave = np.rint(amplitude * np.sin(2.0 * np.pi * freq_hz * t)).astype("<i2")
    return wave.tobytes()


class _FakePermissions:
    def __init__(self, *, hidden: bool = False) -> None:
        self.hidden = hidden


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
    def __init__(self, sid: str = "TR_BORROWER_MIC") -> None:
        self.sid = sid


class _FakeParticipant:
    def __init__(
        self,
        identity: str,
        *,
        hidden: bool = False,
        publications: dict[str, _FakePublication] | None = None,
    ) -> None:
        self.identity = identity
        self.permissions = _FakePermissions(hidden=hidden)
        self.track_publications = publications or {}


class _FakeAudioStream:
    def __init__(self, frames: list[rtc.AudioFrame] | None = None, *, keep_open: bool = False) -> None:
        self._queue: asyncio.Queue[rtc.AudioFrame | None] = asyncio.Queue()
        for frame in frames or []:
            self._queue.put_nowait(frame)
        if not keep_open:
            self._queue.put_nowait(None)
        self.closed = False

    def push_frame(self, frame: rtc.AudioFrame) -> None:
        self._queue.put_nowait(frame)

    def end(self) -> None:
        self._queue.put_nowait(None)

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
        room_name: str = "nirikshan-call_2b_001",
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
    def __init__(self, *, delay_seconds: float = 0.0) -> None:
        self.delay_seconds = delay_seconds
        self.started: list[StreamHealthMetrics] = []
        self.stopped: list[StreamHealthMetrics] = []
        self.packets: list[AudioFramePacket] = []
        self.pause_event: asyncio.Event | None = None

    async def on_stream_started(self, metrics: StreamHealthMetrics) -> None:
        self.started.append(metrics)

    async def on_audio_frame(self, frame: AudioFramePacket) -> None:
        if self.pause_event is not None:
            await self.pause_event.wait()
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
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
        "audio_upstream_gap_threshold_ms": 45,
    }
    defaults.update(overrides)
    return Settings(**defaults)


# ---------------------------------------------------------------------------
# 1. Borrower identity and track filtering
# ---------------------------------------------------------------------------


def test_borrower_participant_and_microphone_filtering_rules() -> None:
    expected = "caller-call_1-abc123"
    consumer_id = "ingest-call_1-999999"

    borrower = _FakeParticipant(expected)
    mic_pub = _FakePublication(
        sid="TR_MIC",
        kind=rtc.TrackKind.KIND_AUDIO,
        source=rtc.TrackSource.SOURCE_MICROPHONE,
    )
    assert is_authorized_borrower_participant(
        borrower,
        expected_borrower_identity=expected,
        consumer_identity=consumer_id,
    )
    assert is_borrower_microphone_publication(
        mic_pub,
        borrower,
        expected_borrower_identity=expected,
        consumer_identity=consumer_id,
    )

    # Reject non-borrower participants
    for bad_participant in (
        _FakeParticipant("test-call_1-111111"),
        _FakeParticipant("ingest-call_1-888888"),
        _FakeParticipant(consumer_id),
        _FakeParticipant("caller-other_call-abc123"),
        _FakeParticipant(expected, hidden=True),
        None,
    ):
        assert not is_borrower_microphone_publication(
            mic_pub,
            bad_participant,
            expected_borrower_identity=expected,
            consumer_identity=consumer_id,
        )

    # Reject non-microphone or non-audio publications from the borrower
    for bad_pub in (
        _FakePublication(
            sid="TR_VID",
            kind=rtc.TrackKind.KIND_VIDEO,
            source=rtc.TrackSource.SOURCE_CAMERA,
        ),
        _FakePublication(
            sid="TR_SS_AUD",
            kind=rtc.TrackKind.KIND_AUDIO,
            source=rtc.TrackSource.SOURCE_SCREENSHARE_AUDIO,
        ),
        _FakePublication(
            sid="TR_SS",
            kind=rtc.TrackKind.KIND_VIDEO,
            source=rtc.TrackSource.SOURCE_SCREENSHARE,
        ),
        _FakePublication(
            sid="TR_UNK",
            kind=rtc.TrackKind.KIND_AUDIO,
            source=rtc.TrackSource.SOURCE_UNKNOWN,
        ),
        None,
    ):
        assert not is_borrower_microphone_publication(
            bad_pub,
            borrower,
            expected_borrower_identity=expected,
            consumer_identity=consumer_id,
        )


def test_consumer_constructor_rejects_invalid_identities() -> None:
    cfg = _settings()
    tokens = TokenService(cfg)

    with pytest.raises(ValueError):
        LiveKitAudioConsumer(
            call_id="c1",
            room_name="nirikshan-c1",
            expected_borrower_identity="test-c1-123456",
            settings=cfg,
            token_service=tokens,
        )

    with pytest.raises(ValueError):
        LiveKitAudioConsumer(
            call_id="c1",
            room_name="nirikshan-c1",
            expected_borrower_identity="caller-c1-123456",
            consumer_identity="caller-c1-999999",
            settings=cfg,
            token_service=tokens,
        )


# ---------------------------------------------------------------------------
# 2. Room connect options, token claims, and selective subscription
# ---------------------------------------------------------------------------


def test_consumer_connects_with_subscribe_only_jwt_and_auto_subscribe_false() -> None:
    async def _run() -> None:
        cfg = _settings()
        fake_room = _FakeRoom(room_name="nirikshan-call_jwt")
        consumer = LiveKitAudioConsumer(
            call_id="call_jwt",
            room_name="nirikshan-call_jwt",
            expected_borrower_identity="caller-call_jwt-111111",
            settings=cfg,
            token_service=TokenService(cfg),
            room_factory=lambda: fake_room,
        )

        assert consumer.state == AudioConsumerState.STOPPED
        await consumer.start()
        assert consumer.state == AudioConsumerState.WAITING_FOR_BORROWER
        assert len(fake_room.connect_calls) == 1

        url, jwt_token, options = fake_room.connect_calls[0]
        assert url == "ws://livekit:7880"
        assert options.auto_subscribe is False

        claims = api.TokenVerifier(api_key=TEST_API_KEY, api_secret=TEST_API_SECRET).verify(
            jwt_token
        )
        assert claims.identity == consumer.consumer_identity
        assert claims.identity.startswith("ingest-call_jwt-")
        assert claims.video.room_join is True
        assert claims.video.room == "nirikshan-call_jwt"
        assert claims.video.can_subscribe is True
        assert claims.video.can_publish is False
        assert claims.video.can_publish_data is False
        assert claims.video.hidden is True

        await consumer.stop()
        assert consumer.state == AudioConsumerState.STOPPED
        assert fake_room.disconnect_calls == 1
        # Idempotent repeat stop
        await consumer.stop()
        assert fake_room.disconnect_calls == 1

    asyncio.run(_run())


def test_consumer_filters_room_publications_and_excludes_test_and_screenshare() -> None:
    async def _run() -> None:
        cfg = _settings()
        fake_room = _FakeRoom(room_name="nirikshan-call_flt")
        captured_stream_args: list[dict[str, Any]] = []
        stream = _FakeAudioStream(keep_open=True)

        def _stream_factory(**kwargs: Any) -> _FakeAudioStream:
            captured_stream_args.append(kwargs)
            return stream

        sink = _RecordingSink()
        consumer = LiveKitAudioConsumer(
            call_id="call_flt",
            room_name="nirikshan-call_flt",
            expected_borrower_identity="caller-call_flt-aaaaaa",
            settings=cfg,
            token_service=TokenService(cfg),
            sink=sink,
            room_factory=lambda: fake_room,
            audio_stream_factory=_stream_factory,
        )
        await consumer.start()

        # Publish non-borrower and non-mic tracks: none should be subscribed
        test_participant = _FakeParticipant("test-call_flt-bbbbbb")
        test_pub = _FakePublication(sid="TR_TEST_MIC")
        borrower = _FakeParticipant("caller-call_flt-aaaaaa")
        video_pub = _FakePublication(
            sid="TR_CAM",
            kind=rtc.TrackKind.KIND_VIDEO,
            source=rtc.TrackSource.SOURCE_CAMERA,
        )
        screenshare_pub = _FakePublication(
            sid="TR_SS",
            kind=rtc.TrackKind.KIND_AUDIO,
            source=rtc.TrackSource.SOURCE_SCREENSHARE_AUDIO,
        )
        fake_room.emit("track_published", test_pub, test_participant)
        fake_room.emit("track_published", video_pub, borrower)
        fake_room.emit("track_published", screenshare_pub, borrower)
        assert test_pub.subscribe_calls == []
        assert video_pub.subscribe_calls == []
        assert screenshare_pub.subscribe_calls == []

        # Defensive check: even if unauthorized track_subscribed fires, reject and unsubscribe
        fake_room.emit("track_subscribed", _FakeTrack("TR_TEST_MIC"), test_pub, test_participant)
        await asyncio.sleep(0)
        assert test_pub.subscribe_calls == [False]
        assert consumer.active_track_sid is None

        # Publish genuine borrower microphone track
        mic_pub = _FakePublication(sid="TR_BORROWER_MIC")
        fake_room.emit("track_published", mic_pub, borrower)
        assert mic_pub.subscribe_calls == [True]
        assert consumer.state == AudioConsumerState.SUBSCRIBING

        mic_track = _FakeTrack("TR_BORROWER_MIC")
        mic_pub.track = mic_track
        fake_room.emit("track_subscribed", mic_track, mic_pub, borrower)
        await asyncio.sleep(0.02)

        assert len(captured_stream_args) == 1
        assert captured_stream_args[0]["sample_rate"] == 16000
        assert captured_stream_args[0]["num_channels"] == 1
        assert captured_stream_args[0]["frame_size_ms"] == 20
        assert captured_stream_args[0]["capacity"] == 25
        assert consumer.active_track_sid == "TR_BORROWER_MIC"

        for idx in range(3):
            stream.push_frame(
                rtc.AudioFrame(
                    data=_sine_pcm_bytes(AUDIO_SAMPLES_PER_CHANNEL, amplitude=5000 + idx * 500),
                    sample_rate=AUDIO_SAMPLE_RATE,
                    num_channels=1,
                    samples_per_channel=AUDIO_SAMPLES_PER_CHANNEL,
                )
            )
        await asyncio.sleep(0.05)

        assert consumer.state == AudioConsumerState.STREAMING
        assert len(sink.packets) == 3
        assert [p.sequence_number for p in sink.packets] == [0, 1, 2]
        assert all(p.participant_identity == "caller-call_flt-aaaaaa" for p in sink.packets)
        assert all(p.sample_rate == 16000 and p.channels == 1 for p in sink.packets)
        assert all(p.frame_duration_ms == 20 and p.samples_per_channel == 320 for p in sink.packets)
        assert all(len(p.payload) == AUDIO_PAYLOAD_BYTES == 640 for p in sink.packets)

        await consumer.stop()
        assert stream.closed is True
        assert consumer.state == AudioConsumerState.STOPPED
        assert len(sink.stopped) == 1
        assert sink.stopped[0].ingestion_status == AudioIngestionStatus.STOPPED
        assert sink.stopped[0].frames_received == 3
        assert sink.stopped[0].frames_dropped == 0

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 3. Pre-connect scan, track unsubscription, backpressure, and failure state
# ---------------------------------------------------------------------------


def test_consumer_scans_existing_participants_and_handles_track_unsubscribe() -> None:
    async def _run() -> None:
        cfg = _settings()
        mic_track = _FakeTrack("TR_PRE_MIC")
        mic_pub = _FakePublication(sid="TR_PRE_MIC", track=mic_track, subscribed=True)
        borrower = _FakeParticipant(
            "caller-call_pre-123456",
            publications={"TR_PRE_MIC": mic_pub},
        )
        fake_room = _FakeRoom(
            room_name="nirikshan-call_pre",
            initial_participants={"caller-call_pre-123456": borrower},
        )
        stream = _FakeAudioStream(keep_open=True)
        sink = _RecordingSink()

        consumer = LiveKitAudioConsumer(
            call_id="call_pre",
            room_name="nirikshan-call_pre",
            expected_borrower_identity="caller-call_pre-123456",
            settings=cfg,
            token_service=TokenService(cfg),
            sink=sink,
            room_factory=lambda: fake_room,
            audio_stream_factory=lambda **_: stream,
        )
        await consumer.start()
        assert consumer.active_track_sid == "TR_PRE_MIC"

        stream.push_frame(
            rtc.AudioFrame(
                data=_sine_pcm_bytes(320),
                sample_rate=16000,
                num_channels=1,
                samples_per_channel=320,
            )
        )
        await asyncio.sleep(0.05)
        assert consumer.state == AudioConsumerState.STREAMING
        assert len(sink.packets) == 1

        # Simulate track unsubscribe while call continues
        fake_room.emit("track_unsubscribed", mic_track, mic_pub, borrower)
        await asyncio.sleep(0.05)
        assert stream.closed is True
        assert consumer.active_track_sid is None
        assert consumer.state == AudioConsumerState.WAITING_FOR_BORROWER

        await consumer.stop()
        assert consumer.state == AudioConsumerState.STOPPED

    asyncio.run(_run())


def test_consumer_bounded_buffer_backpressure_and_connect_failure() -> None:
    async def _run() -> None:
        # Part A: Backpressure inside BoundedTrackAudioBuffer drops oldest without blocking reader
        cfg = _settings(audio_buffer_max_frames=3)
        mic_track = _FakeTrack("TR_BP_MIC")
        mic_pub = _FakePublication(sid="TR_BP_MIC", track=mic_track, subscribed=True)
        borrower = _FakeParticipant(
            "caller-call_bp-111111",
            publications={"TR_BP_MIC": mic_pub},
        )
        fake_room = _FakeRoom(
            room_name="nirikshan-call_bp",
            initial_participants={"caller-call_bp-111111": borrower},
        )
        stream = _FakeAudioStream(
            frames=[
                rtc.AudioFrame(
                    data=_sine_pcm_bytes(320, amplitude=1000 + i * 200),
                    sample_rate=16000,
                    num_channels=1,
                    samples_per_channel=320,
                )
                for i in range(6)
            ],
            keep_open=False,
        )
        sink = _RecordingSink()
        sink.pause_event = asyncio.Event()  # Pause sink drain until reader overflows buffer

        consumer = LiveKitAudioConsumer(
            call_id="call_bp",
            room_name="nirikshan-call_bp",
            expected_borrower_identity="caller-call_bp-111111",
            settings=cfg,
            token_service=TokenService(cfg),
            sink=sink,
            room_factory=lambda: fake_room,
            audio_stream_factory=lambda **_: stream,
        )
        await consumer.start()
        await asyncio.sleep(0.05)

        metrics_during_pause = await consumer.get_health_snapshot()
        assert metrics_during_pause is not None
        assert metrics_during_pause.frames_received == 6
        assert metrics_during_pause.frames_dropped == 3
        # Frame seq=3 is already popped and waiting on sink.pause_event; seq=4,5 stay queued.
        assert metrics_during_pause.current_queue_depth == 2
        assert metrics_during_pause.peak_queue_depth == 3

        sink.pause_event.set()
        await asyncio.sleep(0.05)
        assert [p.sequence_number for p in sink.packets] == [3, 4, 5]
        assert [p.discontinuity for p in sink.packets] == [True, False, False]
        await consumer.stop()

        # Part B: Initial connection failure enters FAILED state and disconnects cleanly
        failing_room = _FakeRoom(
            room_name="nirikshan-call_fail",
            connect_error=RuntimeError("livekit unreachable"),
        )
        failing_consumer = LiveKitAudioConsumer(
            call_id="call_fail",
            room_name="nirikshan-call_fail",
            expected_borrower_identity="caller-call_fail-222222",
            settings=cfg,
            token_service=TokenService(cfg),
            room_factory=lambda: failing_room,
        )
        with pytest.raises(RuntimeError):
            await failing_consumer.start()
        assert failing_consumer.state == AudioConsumerState.FAILED
        assert failing_room.disconnect_calls == 1

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. Cross-call isolation
# ---------------------------------------------------------------------------


def test_two_concurrent_consumers_keep_strict_buffer_and_sequence_isolation() -> None:
    async def _run() -> None:
        cfg = _settings()

        def _make_setup(call_id: str, borrower_id: str, fill_amplitude: int):
            track = _FakeTrack(f"TR_{call_id}")
            pub = _FakePublication(sid=f"TR_{call_id}", track=track, subscribed=True)
            borrower = _FakeParticipant(borrower_id, publications={track.sid: pub})
            room = _FakeRoom(
                room_name=f"nirikshan-{call_id}",
                initial_participants={borrower_id: borrower},
            )
            frames = [
                rtc.AudioFrame(
                    data=struct.pack("<320h", *([fill_amplitude] * 320)),
                    sample_rate=16000,
                    num_channels=1,
                    samples_per_channel=320,
                )
                for _ in range(2)
            ]
            stream = _FakeAudioStream(frames=frames, keep_open=True)
            sink = _RecordingSink()
            consumer = LiveKitAudioConsumer(
                call_id=call_id,
                room_name=f"nirikshan-{call_id}",
                expected_borrower_identity=borrower_id,
                settings=cfg,
                token_service=TokenService(cfg),
                sink=sink,
                room_factory=lambda r=room: r,
                audio_stream_factory=lambda s=stream, **_: s,
            )
            return consumer, sink

        c1, s1 = _make_setup("call_iso_1", "caller-call_iso_1-111111", 1111)
        c2, s2 = _make_setup("call_iso_2", "caller-call_iso_2-222222", 2222)

        await asyncio.gather(c1.start(), c2.start())
        await asyncio.sleep(0.05)

        assert len(s1.packets) == 2
        assert len(s2.packets) == 2
        assert all(p.call_id == "call_iso_1" for p in s1.packets)
        assert all(p.call_id == "call_iso_2" for p in s2.packets)
        assert all(np.all(np.frombuffer(p.payload, dtype="<i2") == 1111) for p in s1.packets)
        assert all(np.all(np.frombuffer(p.payload, dtype="<i2") == 2222) for p in s2.packets)
        assert [p.sequence_number for p in s1.packets] == [0, 1]
        assert [p.sequence_number for p in s2.packets] == [0, 1]

        await asyncio.gather(c1.stop(), c2.stop())

    asyncio.run(_run())
