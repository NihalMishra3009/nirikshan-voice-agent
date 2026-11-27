"""Unit tests for Phase 2 Milestone 1: Audio Ingestion Foundation (synthetic PCM only)."""

import asyncio
from datetime import datetime, timezone
import struct

from pydantic import ValidationError
import pytest

from app.media import (
    DEFAULT_AUDIO_BUFFER_CAPACITY,
    AudioFrameSink,
    BoundedTrackAudioBuffer,
    NoopAudioFrameSink,
)
from app.schemas.audio import (
    AUDIO_CHANNELS,
    AUDIO_FRAME_DURATION_MS,
    AUDIO_PAYLOAD_BYTES,
    AUDIO_SAMPLE_FORMAT,
    AUDIO_SAMPLE_RATE,
    AUDIO_SAMPLES_PER_CHANNEL,
    AudioFramePacket,
    AudioIngestionStatus,
    StreamHealthMetrics,
)


def _synthetic_pcm_bytes(fill_value: int = 1000) -> bytes:
    """Create a deterministic 640-byte (320-sample) signed 16-bit LE PCM fixture."""
    return struct.pack(f"<{AUDIO_SAMPLES_PER_CHANNEL}h", *([fill_value] * AUDIO_SAMPLES_PER_CHANNEL))


def _make_packet(
    *,
    call_id: str = "call_test_001",
    room_name: str = "nirikshan-call_test_001",
    participant_identity: str = "caller-call_test_001-abc123",
    track_identity: str = "TR_MIC_1",
    sequence_number: int = 0,
    discontinuity: bool = False,
    sample_rate: int = AUDIO_SAMPLE_RATE,
    channels: int = AUDIO_CHANNELS,
    sample_format: str = AUDIO_SAMPLE_FORMAT,
    frame_duration_ms: int = AUDIO_FRAME_DURATION_MS,
    samples_per_channel: int = AUDIO_SAMPLES_PER_CHANNEL,
    payload: bytes | bytearray | None = None,
    source_timestamp: int | None = None,
) -> AudioFramePacket:
    raw_payload = _synthetic_pcm_bytes() if payload is None else payload
    return AudioFramePacket(
        call_id=call_id,
        room_name=room_name,
        participant_identity=participant_identity,
        track_identity=track_identity,
        sequence_number=sequence_number,
        received_at_utc=datetime(2026, 11, 26, 14, 0, 0, tzinfo=timezone.utc),
        received_at_monotonic_ns=1_000_000_000 + sequence_number * 20_000_000,
        estimated_stream_offset_ms=sequence_number * AUDIO_FRAME_DURATION_MS,
        source_timestamp=source_timestamp,
        discontinuity=discontinuity,
        sample_rate=sample_rate,
        channels=channels,
        sample_format=sample_format,  # type: ignore[arg-type]
        frame_duration_ms=frame_duration_ms,
        samples_per_channel=samples_per_channel,
        payload=raw_payload,  # type: ignore[arg-type]
    )


def test_valid_16khz_mono_pcm_frame_and_privacy_dump() -> None:
    sentinel_pcm = _synthetic_pcm_bytes(fill_value=12345)
    packet = _make_packet(sequence_number=3, payload=sentinel_pcm)

    assert packet.sample_rate == 16000
    assert packet.channels == 1
    assert packet.sample_format == "pcm_s16le"
    assert packet.frame_duration_ms == 20
    assert packet.samples_per_channel == 320
    assert len(packet.payload) == AUDIO_PAYLOAD_BYTES == 640
    assert packet.estimated_stream_offset_ms == 60
    assert packet.source_timestamp is None

    # repr() and model_dump_metadata() must never leak raw audio bytes
    assert str(sentinel_pcm) not in repr(packet)
    meta = packet.model_dump_metadata()
    assert "payload" not in meta
    assert meta["payload_bytes"] == 640


@pytest.mark.parametrize("bad_rate", [8000, 24000, 44100, 48000, 0, -16000, "16000"])
def test_rejects_invalid_sample_rate(bad_rate: object) -> None:
    with pytest.raises(ValidationError):
        _make_packet(sample_rate=bad_rate)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_channels", [0, 2, 4, -1, "1"])
def test_rejects_invalid_channel_count(bad_channels: object) -> None:
    with pytest.raises(ValidationError):
        _make_packet(channels=bad_channels)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_format", ["pcm_f32le", "pcm_s24le", "opus", "", "PCM_S16LE"])
def test_rejects_invalid_sample_format(bad_format: str) -> None:
    with pytest.raises(ValidationError):
        _make_packet(sample_format=bad_format)


@pytest.mark.parametrize("bad_duration", [10, 15, 30, 40, 0, -20])
def test_rejects_invalid_frame_duration(bad_duration: int) -> None:
    with pytest.raises(ValidationError):
        _make_packet(frame_duration_ms=bad_duration)


@pytest.mark.parametrize("bad_samples", [160, 319, 321, 480, 960, 0])
def test_rejects_incorrect_sample_count(bad_samples: int) -> None:
    with pytest.raises(ValidationError):
        _make_packet(samples_per_channel=bad_samples)


@pytest.mark.parametrize(
    "bad_payload",
    [b"", b"\x00" * 320, b"\x00" * 639, b"\x00" * 641, b"\x00" * 1280, bytearray(640)],
)
def test_rejects_incorrect_payload_size_or_type(bad_payload: bytes | bytearray) -> None:
    with pytest.raises(ValidationError):
        _make_packet(payload=bad_payload)


@pytest.mark.parametrize("bad_seq", [-1, -100, True])
def test_rejects_negative_or_bool_sequence_number(bad_seq: int | bool) -> None:
    with pytest.raises(ValidationError):
        _make_packet(sequence_number=bad_seq)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "field_name",
    ["call_id", "room_name", "participant_identity", "track_identity"],
)
def test_rejects_missing_or_blank_identifiers(field_name: str) -> None:
    with pytest.raises(ValidationError):
        _make_packet(**{field_name: "   "})  # type: ignore[arg-type]


def test_buffer_default_capacity_and_rejects_unbounded() -> None:
    assert DEFAULT_AUDIO_BUFFER_CAPACITY == 25

    buf = BoundedTrackAudioBuffer(
        call_id="call_test_001",
        room_name="nirikshan-call_test_001",
        participant_identity="caller-call_test_001-abc123",
        track_identity="TR_MIC_1",
    )
    assert buf.capacity == 25

    for invalid_cap in (0, -5, True):
        with pytest.raises(ValueError):
            BoundedTrackAudioBuffer(
                call_id="call_test_001",
                room_name="nirikshan-call_test_001",
                participant_identity="caller-call_test_001-abc123",
                track_identity="TR_MIC_1",
                capacity=invalid_cap,  # type: ignore[arg-type]
            )


def test_buffer_drop_oldest_preserves_sequence_numbers_and_tracks_depths() -> None:
    async def run() -> None:
        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
        )

        # Push 30 frames (0..29) into default 25-frame buffer without draining
        for seq in range(30):
            dropped = await buf.push(
                _make_packet(
                    sequence_number=seq,
                    payload=_synthetic_pcm_bytes(fill_value=seq),
                )
            )
            assert dropped is (seq >= 25)

        metrics = await buf.get_metrics()
        assert metrics.ingestion_status == AudioIngestionStatus.STREAMING
        assert metrics.frames_received == 30
        assert metrics.frames_dropped == 5
        assert metrics.current_queue_depth == 25
        assert metrics.peak_queue_depth == 25
        assert metrics.discontinuity_count == 5

        drained = await buf.drain()
        # Must preserve original ingestion sequence numbers 5..29 (never renumbered)
        assert [frame.sequence_number for frame in drained] == list(range(5, 30))
        # First surviving frame after eviction carries discontinuity=True
        assert drained[0].discontinuity is True
        assert all(frame.discontinuity is False for frame in drained[1:])

        after_drain = await buf.get_metrics()
        assert after_drain.current_queue_depth == 0
        assert after_drain.peak_queue_depth == 25

    asyncio.run(run())


def test_buffer_counts_upstream_discontinuity_and_enforces_track_isolation() -> None:
    async def run() -> None:
        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
            capacity=5,
        )

        await buf.push(_make_packet(sequence_number=0, discontinuity=False))
        await buf.push(_make_packet(sequence_number=1, discontinuity=True))

        metrics = await buf.get_metrics()
        assert metrics.discontinuity_count == 1
        assert metrics.frames_dropped == 0

        # Frame belonging to another participant must be rejected
        with pytest.raises(ValueError):
            await buf.push(
                _make_packet(
                    participant_identity="test-call_test_001-other",
                    sequence_number=2,
                )
            )

    asyncio.run(run())


def test_buffer_cleanup_and_health_metrics_exclude_payload() -> None:
    async def run() -> None:
        sentinel_payload = _synthetic_pcm_bytes(fill_value=22222)
        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
        )

        await buf.push(_make_packet(sequence_number=0, payload=sentinel_payload))
        await buf.push(_make_packet(sequence_number=1, payload=sentinel_payload))

        cleared_count = await buf.clear(close=True)
        assert cleared_count == 2
        assert buf.is_closed is True

        metrics = await buf.get_metrics()
        assert isinstance(metrics, StreamHealthMetrics)
        assert metrics.ingestion_status == AudioIngestionStatus.STOPPED
        assert metrics.current_queue_depth == 0
        assert metrics.peak_queue_depth == 2

        dumped = metrics.model_dump()
        dumped_json = metrics.model_dump_json()
        assert "payload" not in dumped
        assert "payload" not in dumped_json
        assert repr(sentinel_payload) not in dumped_json

        # Pushing after close must fail
        with pytest.raises(RuntimeError):
            await buf.push(_make_packet(sequence_number=2))

    asyncio.run(run())


def test_audio_frame_sink_protocol_and_noop_sink() -> None:
    async def run() -> None:
        sink = NoopAudioFrameSink()
        assert isinstance(sink, AudioFrameSink)

        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
        )
        frame = _make_packet(sequence_number=0)
        await buf.push(frame)

        await sink.on_stream_started(await buf.get_metrics())
        popped = await buf.pop_nowait()
        assert popped is not None
        await sink.on_audio_frame(popped)
        await buf.clear(close=True)
        await sink.on_stream_stopped(await buf.get_metrics())

        assert sink.frames_seen == 1
        assert "TR_MIC_1" in sink.started_tracks
        assert "TR_MIC_1" in sink.stopped_tracks

    asyncio.run(run())


def test_packet_immutability_naive_datetime_and_serialization_privacy() -> None:
    binary_pcm = b"\xff\xfe" * 320
    packet = _make_packet(sequence_number=4, payload=binary_pcm)

    # Frozen immutability
    with pytest.raises(ValidationError):
        packet.sequence_number = 99  # type: ignore[misc]

    # model_dump() and model_dump_json() must exclude binary payload and succeed
    dumped = packet.model_dump()
    dumped_json = packet.model_dump_json()
    assert "payload" not in dumped
    assert "payload" not in dumped_json
    assert repr(binary_pcm) not in repr(packet)

    # model_dump_metadata() continues returning safe metadata + byte count
    meta = packet.model_dump_metadata()
    assert meta["payload_bytes"] == 640
    assert "payload" not in meta

    # Naive datetime rejected
    with pytest.raises(ValidationError):
        AudioFramePacket(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
            sequence_number=0,
            received_at_utc=datetime(2026, 11, 26, 14, 0, 0),
            received_at_monotonic_ns=1_000_000_000,
            estimated_stream_offset_ms=0,
            sample_rate=AUDIO_SAMPLE_RATE,
            channels=AUDIO_CHANNELS,
            sample_format=AUDIO_SAMPLE_FORMAT,
            frame_duration_ms=AUDIO_FRAME_DURATION_MS,
            samples_per_channel=AUDIO_SAMPLES_PER_CHANNEL,
            payload=binary_pcm,
        )


def test_strict_discontinuity_boolean_validation() -> None:
    default_packet = AudioFramePacket(
        call_id="call_test_001",
        room_name="nirikshan-call_test_001",
        participant_identity="caller-call_test_001-abc123",
        track_identity="TR_MIC_1",
        sequence_number=0,
        received_at_utc=datetime(2026, 11, 26, 14, 0, 0, tzinfo=timezone.utc),
        received_at_monotonic_ns=1_000_000_000,
        estimated_stream_offset_ms=0,
        sample_rate=AUDIO_SAMPLE_RATE,
        channels=AUDIO_CHANNELS,
        sample_format=AUDIO_SAMPLE_FORMAT,
        frame_duration_ms=AUDIO_FRAME_DURATION_MS,
        samples_per_channel=AUDIO_SAMPLES_PER_CHANNEL,
        payload=_synthetic_pcm_bytes(),
    )
    assert default_packet.discontinuity is False
    assert _make_packet(discontinuity=True).discontinuity is True

    for invalid_flag in (0, 1, "true", "false", None):
        with pytest.raises(ValidationError):
            _make_packet(discontinuity=invalid_flag)  # type: ignore[arg-type]


def test_stream_health_metrics_rejects_extra_payload_field() -> None:
    with pytest.raises(ValidationError):
        StreamHealthMetrics(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
            ingestion_status=AudioIngestionStatus.STREAMING,
            frames_received=1,
            frames_dropped=0,
            current_queue_depth=1,
            peak_queue_depth=1,
            discontinuity_count=0,
            payload=b"\x00" * 640,  # type: ignore[call-arg]
        )


def test_buffer_clear_open_bookkeeping_and_idempotent_close() -> None:
    async def run() -> None:
        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
            capacity=10,
        )

        # Empty pop_nowait returns None; empty clear(close=False) invents no discontinuity
        assert await buf.pop_nowait() is None
        assert await buf.clear(close=False) == 0
        empty_metrics = await buf.get_metrics()
        assert empty_metrics.frames_dropped == 0
        assert empty_metrics.discontinuity_count == 0

        await buf.push(_make_packet(sequence_number=0))
        popped_zero = await buf.pop_nowait()
        assert popped_zero is not None and popped_zero.discontinuity is False

        # Push 3 frames then clear(close=False) -> buffer remains open & tracks drops
        for seq in (1, 2, 3):
            await buf.push(_make_packet(sequence_number=seq))

        discarded = await buf.clear(close=False)
        assert discarded == 3
        assert buf.is_closed is False

        after_open_clear = await buf.get_metrics()
        assert after_open_clear.frames_dropped == 3
        assert after_open_clear.discontinuity_count == 1
        assert after_open_clear.current_queue_depth == 0

        # Calling clear(close=False) again while empty does not double-count
        assert await buf.clear(close=False) == 0
        assert (await buf.get_metrics()).discontinuity_count == 1

        # Pushing after open clear succeeds and next popped frame is marked discontinuous
        await buf.push(_make_packet(sequence_number=4, discontinuity=False))
        next_frame = await buf.pop_nowait()
        assert next_frame is not None
        assert next_frame.sequence_number == 4
        assert next_frame.discontinuity is True

        # Idempotent repeated clear(close=True)
        await buf.push(_make_packet(sequence_number=5))
        assert await buf.clear(close=True) == 1
        assert await buf.clear(close=True) == 0
        assert (await buf.get_metrics()).ingestion_status == AudioIngestionStatus.STOPPED

    asyncio.run(run())


def test_mark_status_truncates_error_and_ignores_updates_after_close() -> None:
    async def run() -> None:
        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
        )
        long_err = "E" * 300
        await buf.mark_status(AudioIngestionStatus.DEGRADED, error=long_err)
        m_open = await buf.get_metrics()
        assert m_open.ingestion_status == AudioIngestionStatus.DEGRADED
        assert m_open.last_error == "E" * 256

        await buf.clear(close=True)
        # Late status callbacks must never overwrite terminal STOPPED state
        await buf.mark_status(AudioIngestionStatus.DEGRADED, error="late error")
        await buf.mark_status(AudioIngestionStatus.STREAMING)
        m_closed = await buf.get_metrics()
        assert m_closed.ingestion_status == AudioIngestionStatus.STOPPED
        assert m_closed.last_error == "E" * 256

    asyncio.run(run())


@pytest.mark.parametrize(
    "override",
    [
        {"call_id": "call_other"},
        {"room_name": "nirikshan-call_other"},
        {"participant_identity": "test-other"},
        {"track_identity": "TR_MIC_OTHER"},
    ],
)
def test_buffer_rejects_mismatched_identifiers(override: dict[str, str]) -> None:
    async def run() -> None:
        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
        )
        with pytest.raises(ValueError):
            await buf.push(_make_packet(**override))  # type: ignore[arg-type]

    asyncio.run(run())


def test_buffer_concurrent_async_producers_and_consumer() -> None:
    async def run() -> None:
        buf = BoundedTrackAudioBuffer(
            call_id="call_test_001",
            room_name="nirikshan-call_test_001",
            participant_identity="caller-call_test_001-abc123",
            track_identity="TR_MIC_1",
            capacity=10,
        )
        consumed: list[int] = []

        async def producer(start: int, count: int) -> None:
            for idx in range(start, start + count):
                await buf.push(_make_packet(sequence_number=idx))
                if idx % 5 == 0:
                    await asyncio.sleep(0)

        async def consumer() -> None:
            for _ in range(40):
                frame = await buf.pop_nowait()
                if frame is not None:
                    consumed.append(frame.sequence_number)
                await asyncio.sleep(0)

        await asyncio.gather(producer(0, 40), producer(100, 40), consumer())
        remaining = await buf.drain()
        consumed.extend(frame.sequence_number for frame in remaining)

        metrics = await buf.get_metrics()
        assert metrics.frames_received == 80
        assert metrics.current_queue_depth == 0
        assert metrics.peak_queue_depth <= 10
        assert len(consumed) + metrics.frames_dropped == 80

    asyncio.run(run())
