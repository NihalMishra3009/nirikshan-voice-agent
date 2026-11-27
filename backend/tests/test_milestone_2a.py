"""Unit and integration tests for Phase 2 Milestone 2A."""

import asyncio
from datetime import datetime, timezone
import struct

from livekit import api, rtc
import numpy as np
from pydantic import ValidationError
import pytest

from app.config import Settings
from app.core.errors import AppError
from app.media import (
    BoundedTrackAudioBuffer,
    NoopAudioFrameSink,
    PcmFrameChunker,
)
from app.media.frame_chunker import (
    convert_pcm_to_s16le_array,
    downmix_to_mono_s16le,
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
BASE_UTC = datetime(2026, 11, 26, 15, 30, 0, tzinfo=timezone.utc)
BASE_MONO_NS = 10_000_000_000


def _pcm_s16le_samples(count: int, *, amplitude: int = 1200) -> bytes:
    """Create deterministic signed 16-bit LE PCM samples."""
    values = [int(((i % 16) - 8) * (amplitude // 8)) for i in range(count)]
    return struct.pack(f"<{count}h", *values)


def _chunker(
    *,
    call_id: str = "call_m2a_001",
    room_name: str = "nirikshan-call_m2a_001",
    participant_identity: str = "caller-call_m2a_001-abc123",
    track_identity: str = "TR_MIC_2A",
    upstream_gap_threshold_ms: int = 45,
    use_native_resampler: bool = True,
    resampler=None,
) -> PcmFrameChunker:
    return PcmFrameChunker(
        call_id=call_id,
        room_name=room_name,
        participant_identity=participant_identity,
        track_identity=track_identity,
        upstream_gap_threshold_ms=upstream_gap_threshold_ms,
        use_native_resampler=use_native_resampler,
        resampler=resampler,
    )


# ---------------------------------------------------------------------------
# 1. Audio configuration tests
# ---------------------------------------------------------------------------


def test_audio_settings_defaults_and_nominal_buffer_duration() -> None:
    settings = Settings(app_env="test")

    assert settings.enable_audio_ingestion is True
    assert settings.audio_sample_rate == 16000
    assert settings.audio_channels == 1
    assert settings.audio_frame_duration_ms == 20
    assert settings.audio_sdk_queue_capacity == 25
    assert settings.audio_buffer_max_frames == 25
    assert settings.audio_upstream_gap_threshold_ms == 45
    assert settings.audio_consumer_max_reconnects == 3
    assert settings.audio_samples_per_frame == 320
    assert settings.audio_bytes_per_frame == 640
    assert settings.audio_nominal_buffer_ms == 1000


def test_audio_settings_env_overrides_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENABLE_AUDIO_INGESTION", "false")
    monkeypatch.setenv("AUDIO_SDK_QUEUE_CAPACITY", "40")
    monkeypatch.setenv("AUDIO_BUFFER_MAX_FRAMES", "60")
    monkeypatch.setenv("AUDIO_UPSTREAM_GAP_THRESHOLD_MS", "80")
    monkeypatch.setenv("AUDIO_CONSUMER_MAX_RECONNECTS", "2")

    configured = Settings(app_env="test")
    assert configured.enable_audio_ingestion is False
    assert configured.audio_sdk_queue_capacity == 40
    assert configured.audio_buffer_max_frames == 60
    assert configured.audio_upstream_gap_threshold_ms == 80
    assert configured.audio_consumer_max_reconnects == 2
    assert configured.audio_nominal_buffer_ms == 2000

    for invalid_kwargs in (
        {"audio_sample_rate": 48000},
        {"audio_channels": 2},
        {"audio_frame_duration_ms": 10},
        {"audio_sdk_queue_capacity": 0},
        {"audio_buffer_max_frames": 0},
        {"audio_upstream_gap_threshold_ms": 20},
        {"audio_consumer_max_reconnects": -1},
    ):
        with pytest.raises(ValidationError):
            Settings(app_env="test", **invalid_kwargs)


# ---------------------------------------------------------------------------
# 2. Subscribe-only backend consumer token grants
# ---------------------------------------------------------------------------


def test_create_audio_consumer_token_enforces_least_privilege_grants() -> None:
    settings = Settings(
        app_env="test",
        livekit_api_key=TEST_API_KEY,
        livekit_api_secret=TEST_API_SECRET,
        livekit_token_ttl_seconds=900,
    )
    service = TokenService(settings)

    jwt_token = service.create_audio_consumer_token(
        room_name="nirikshan-call_1234",
        consumer_identity="ingest-call_1234-a1b2c3",
        metadata='{"role":"audio_ingest"}',
    )

    claims = api.TokenVerifier(api_key=TEST_API_KEY, api_secret=TEST_API_SECRET).verify(
        jwt_token
    )
    assert claims.identity == "ingest-call_1234-a1b2c3"
    assert claims.name == "Nirikshan Audio Ingest"
    assert claims.metadata == '{"role":"audio_ingest"}'

    grants = claims.video
    assert grants.room_join is True
    assert grants.room == "nirikshan-call_1234"
    assert grants.can_subscribe is True
    assert grants.can_publish is False
    assert grants.can_publish_data is False
    assert list(grants.can_publish_sources) == []
    assert grants.room_create is False
    assert grants.room_list is False
    assert grants.room_admin is False
    assert grants.room_record is False
    assert grants.hidden is True


def test_create_audio_consumer_token_validation_and_segregation() -> None:
    settings = Settings(
        app_env="test",
        livekit_api_key=TEST_API_KEY,
        livekit_api_secret=TEST_API_SECRET,
    )
    service = TokenService(settings)

    for bad_room, bad_id in (
        ("", "ingest-123"),
        ("   ", "ingest-123"),
        ("nirikshan-1", ""),
        ("nirikshan-1", "caller-call_1-abc123"),
        ("nirikshan-1", "test-call_1-abc123"),
    ):
        with pytest.raises(AppError) as exc_info:
            service.create_audio_consumer_token(
                room_name=bad_room,
                consumer_identity=bad_id,
            )
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "invalid_token_request"

    unconfigured = TokenService(Settings(app_env="test", livekit_api_key="", livekit_api_secret=""))
    with pytest.raises(AppError) as cred_exc:
        unconfigured.create_audio_consumer_token(
            room_name="nirikshan-1",
            consumer_identity="ingest-1-abc123",
        )
    assert cred_exc.value.status_code == 503
    assert cred_exc.value.code == "livekit_not_configured"


# ---------------------------------------------------------------------------
# 3. Explicit PCM S16LE conversion & mono downmixing
# ---------------------------------------------------------------------------


def test_explicit_pcm_s16le_conversion_handles_endianness_and_rejects_bad_formats() -> None:
    expected_vals = np.array([-32768, -1, 0, 1, 32767], dtype="<i2")
    big_endian = expected_vals.astype(">i2")
    assert big_endian.tobytes() != expected_vals.tobytes()

    converted_be = convert_pcm_to_s16le_array(big_endian, expected_samples=5)
    assert converted_be.dtype == np.dtype("<i2")
    assert converted_be.tobytes() == expected_vals.tobytes()

    frame = rtc.AudioFrame(
        data=expected_vals.tobytes(),
        sample_rate=16000,
        num_channels=1,
        samples_per_channel=5,
    )
    converted_mv = convert_pcm_to_s16le_array(frame.data, expected_samples=5)
    assert converted_mv.dtype == np.dtype("<i2")
    assert converted_mv.tobytes() == expected_vals.tobytes()

    converted_bytes = convert_pcm_to_s16le_array(
        bytearray(expected_vals.tobytes()),
        expected_samples=5,
    )
    assert converted_bytes.tobytes() == expected_vals.tobytes()

    with pytest.raises(ValueError):
        convert_pcm_to_s16le_array(np.zeros(5, dtype=np.float32), expected_samples=5)
    with pytest.raises(ValueError):
        convert_pcm_to_s16le_array(memoryview(bytearray(10)).cast("H"), expected_samples=5)
    with pytest.raises(ValueError):
        convert_pcm_to_s16le_array(b"\x00\x00", expected_samples=5)


def test_downmix_to_mono_avoids_int16_overflow() -> None:
    stereo = np.array([32767, 32767, 30000, -30000, 1000, 3000], dtype="<i2")
    mono = downmix_to_mono_s16le(stereo, num_channels=2, samples_per_channel=3)
    assert mono.dtype == np.dtype("<i2")
    assert mono.tolist() == [32767, 0, 2000]


# ---------------------------------------------------------------------------
# 4. PcmFrameChunker 20 ms framing, sequence management, gaps & resampling
# ---------------------------------------------------------------------------


def test_chunker_emits_exact_20ms_packets_across_sub_and_super_frames() -> None:
    chunker = _chunker()

    # 10 ms frame (160 samples = 320 bytes): buffered, emits nothing yet
    p0 = chunker.ingest_pcm_bytes(
        _pcm_s16le_samples(160, amplitude=800),
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS,
    )
    assert p0 == []
    assert chunker.buffered_bytes == 320
    assert chunker.next_sequence_number == 0

    # 50 ms frame (800 samples = 1600 bytes): 320 + 1600 = 1920 bytes -> 3 packets (0 bytes left)
    p1 = chunker.ingest_pcm_bytes(
        _pcm_s16le_samples(800, amplitude=1600),
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS + 10_000_000,
    )
    assert [pkt.sequence_number for pkt in p1] == [0, 1, 2]
    assert [pkt.estimated_stream_offset_ms for pkt in p1] == [0, 20, 40]
    assert all(pkt.source_timestamp is None for pkt in p1)
    assert all(pkt.discontinuity is False for pkt in p1)
    assert all(len(pkt.payload) == AUDIO_PAYLOAD_BYTES == 640 for pkt in p1)
    assert chunker.buffered_bytes == 0
    assert chunker.frames_emitted == 3


def test_chunker_detects_upstream_timing_gap_and_discards_orphan_partial_tail() -> None:
    chunker = _chunker(upstream_gap_threshold_ms=45)

    # Emit seq=0 from 20 ms, then leave 10 ms (320 bytes) partial tail
    first = chunker.ingest_pcm_bytes(
        _pcm_s16le_samples(480, amplitude=1000),
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS,
        source_timestamp=123456,
    )
    assert len(first) == 1
    assert first[0].sequence_number == 0
    assert first[0].source_timestamp == 123456
    assert chunker.buffered_bytes == 320

    # Arrival after 60 ms (> 45 ms): orphan 320B tail discarded, sentinel post-gap bytes start cleanly
    post_gap_pcm = struct.pack(f"<{AUDIO_SAMPLES_PER_CHANNEL * 2}h", *([7777] * (AUDIO_SAMPLES_PER_CHANNEL * 2)))
    recovered = chunker.ingest_pcm_bytes(
        post_gap_pcm,
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS + 60_000_000,
    )
    assert len(recovered) == 2
    assert recovered[0].sequence_number == 1
    assert recovered[0].discontinuity is True
    assert recovered[1].sequence_number == 2
    assert recovered[1].discontinuity is False
    # Verify orphan pre-gap samples were NOT spliced into seq=1
    decoded = np.frombuffer(recovered[0].payload, dtype="<i2")
    assert np.all(decoded == 7777)
    assert chunker.upstream_timing_gaps == 1
    assert chunker.discontinuities_flagged == 1


def test_chunker_reset_and_mark_discontinuity_preserve_sequence_numbers() -> None:
    chunker = _chunker()
    p0 = chunker.ingest_pcm_bytes(
        _pcm_s16le_samples(400),
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS,
    )
    assert len(p0) == 1
    assert chunker.buffered_bytes == 160

    discarded = chunker.reset()
    assert discarded == 160
    assert chunker.buffered_bytes == 0
    assert chunker.next_sequence_number == 1

    resumed = chunker.ingest_pcm_bytes(
        _pcm_s16le_samples(320),
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS + 500_000_000,
    )
    assert len(resumed) == 1
    assert resumed[0].sequence_number == 1
    assert resumed[0].discontinuity is True


def test_chunker_resampling_and_stereo_downmix_guards() -> None:
    # Simulate 48 kHz stereo 20 ms frame (960 samples/channel, 2 channels) with NumPy fallback
    t = np.arange(960, dtype=np.float64) / 48000.0
    sine_wave = np.rint(12000.0 * np.sin(2.0 * np.pi * 440.0 * t)).astype("<i2")
    stereo_interleaved = np.column_stack([sine_wave, sine_wave]).reshape(-1)
    frame_48k_stereo = rtc.AudioFrame(
        data=stereo_interleaved.tobytes(),
        sample_rate=48000,
        num_channels=2,
        samples_per_channel=960,
    )

    chunker = _chunker(use_native_resampler=False)
    packets = chunker.ingest_frame(
        frame_48k_stereo,
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS,
    )
    assert len(packets) == 1
    pkt = packets[0]
    assert pkt.sample_rate == AUDIO_SAMPLE_RATE == 16000
    assert pkt.channels == 1
    assert pkt.samples_per_channel == 320
    assert len(pkt.payload) == 640
    assert chunker.resampler_invocations == 1
    out_samples = np.frombuffer(pkt.payload, dtype="<i2").astype(np.float64)
    assert np.sqrt(np.mean(out_samples**2)) > 5000.0

    # Also test injected AudioResamplerLike path
    class _FakeResampler:
        def __init__(self) -> None:
            self.pushed = 0

        def push(self, data: rtc.AudioFrame) -> list[rtc.AudioFrame]:
            self.pushed += 1
            return [
                rtc.AudioFrame(
                    data=_pcm_s16le_samples(320, amplitude=2400),
                    sample_rate=16000,
                    num_channels=1,
                    samples_per_channel=320,
                )
            ]

        def flush(self) -> list[rtc.AudioFrame]:
            return []

    fake_resampler = _FakeResampler()
    injected_chunker = _chunker(resampler=fake_resampler)
    packets_injected = injected_chunker.ingest_frame(
        frame_48k_stereo,
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS,
    )
    assert fake_resampler.pushed == 1
    assert len(packets_injected) == 1
    assert len(packets_injected[0].payload) == 640


def test_chunker_rejects_invalid_timestamps_and_isolated_per_track() -> None:
    chunker_a = _chunker(participant_identity="caller-1-aaaaaa", track_identity="TR_A")
    chunker_b = _chunker(participant_identity="caller-1-bbbbbb", track_identity="TR_B")

    with pytest.raises(ValueError):
        chunker_a.ingest_pcm_bytes(
            _pcm_s16le_samples(320),
            received_at_utc=datetime(2026, 11, 26, 15, 30, 0),  # naive
            received_at_monotonic_ns=BASE_MONO_NS,
        )

    assert len(
        chunker_a.ingest_pcm_bytes(
            _pcm_s16le_samples(320),
            received_at_utc=BASE_UTC,
            received_at_monotonic_ns=BASE_MONO_NS,
        )
    ) == 1
    with pytest.raises(ValueError):
        chunker_a.ingest_pcm_bytes(
            _pcm_s16le_samples(320),
            received_at_utc=BASE_UTC,
            received_at_monotonic_ns=BASE_MONO_NS - 1,  # non-monotonic
        )

    pkt_b = chunker_b.ingest_pcm_bytes(
        _pcm_s16le_samples(320),
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS,
    )
    assert pkt_b[0].sequence_number == 0
    assert pkt_b[0].track_identity == "TR_B"


# ---------------------------------------------------------------------------
# 5. Milestone 2A end-to-end integration test (config -> token -> chunker -> buffer -> sink)
# ---------------------------------------------------------------------------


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


def test_milestone_2a_pipeline_integration_with_bounded_buffer_and_sink() -> None:
    async def _run() -> None:
        settings = Settings(
            app_env="test",
            livekit_api_key=TEST_API_KEY,
            livekit_api_secret=TEST_API_SECRET,
            audio_buffer_max_frames=3,
            audio_upstream_gap_threshold_ms=45,
        )
        token_service = TokenService(settings)
        consumer_jwt = token_service.create_audio_consumer_token(
            room_name="nirikshan-call_int_2a",
            consumer_identity="ingest-call_int_2a-deadbe",
        )
        claims = api.TokenVerifier(api_key=TEST_API_KEY, api_secret=TEST_API_SECRET).verify(
            consumer_jwt
        )
        assert claims.video.hidden is True
        assert claims.video.can_subscribe is True
        assert claims.video.can_publish is False

        chunker = PcmFrameChunker(
            call_id="call_int_2a",
            room_name="nirikshan-call_int_2a",
            participant_identity="caller-call_int_2a-112233",
            track_identity="TR_CALLER_MIC",
            sample_rate=settings.audio_sample_rate,
            channels=settings.audio_channels,
            frame_duration_ms=settings.audio_frame_duration_ms,
            upstream_gap_threshold_ms=settings.audio_upstream_gap_threshold_ms,
        )
        buffer = BoundedTrackAudioBuffer(
            call_id=chunker.call_id,
            room_name=chunker.room_name,
            participant_identity=chunker.participant_identity,
            track_identity=chunker.track_identity,
            capacity=settings.audio_buffer_max_frames,
        )
        sink = _RecordingSink()
        noop_sink = NoopAudioFrameSink()
        await sink.on_stream_started(await buffer.get_metrics())

        # Push 5 frames into capacity=3 buffer (first 2 frames dropped oldest)
        for idx in range(5):
            rtc_frame = rtc.AudioFrame(
                data=_pcm_s16le_samples(settings.audio_samples_per_frame, amplitude=900 + idx * 100),
                sample_rate=settings.audio_sample_rate,
                num_channels=settings.audio_channels,
                samples_per_channel=settings.audio_samples_per_frame,
            )
            packets = chunker.ingest_frame(
                rtc_frame,
                received_at_utc=BASE_UTC,
                received_at_monotonic_ns=BASE_MONO_NS + idx * 20_000_000,
            )
            assert len(packets) == 1
            await buffer.push(packets[0])

        while True:
            popped = await buffer.pop_nowait()
            if popped is None:
                break
            await sink.on_audio_frame(popped)
            await noop_sink.on_audio_frame(popped)

        await buffer.clear(close=True)
        metrics = await buffer.get_metrics()
        await sink.on_stream_stopped(metrics)

        assert metrics.ingestion_status == AudioIngestionStatus.STOPPED
        assert metrics.frames_received == 5
        assert metrics.frames_dropped == 2
        assert metrics.peak_queue_depth == 3
        assert [p.sequence_number for p in sink.packets] == [2, 3, 4]
        assert [p.discontinuity for p in sink.packets] == [True, False, False]
        assert noop_sink.frames_seen == 3

        # Metadata-only dump never exposes payload bytes
        meta = sink.packets[0].model_dump_metadata()
        assert "payload" not in meta
        assert meta["payload_bytes"] == AUDIO_PAYLOAD_BYTES

    asyncio.run(_run())


def test_chunker_falls_back_cleanly_when_native_resampler_raises_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def _blocked_resampler(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise ImportError("failed to load livekit_ffi.dll: [WinError 4551]")

    monkeypatch.setattr(rtc, "AudioResampler", _blocked_resampler)

    chunker = _chunker(use_native_resampler=True)
    frame_48k = rtc.AudioFrame(
        data=_pcm_s16le_samples(960, amplitude=3000),
        sample_rate=48000,
        num_channels=1,
        samples_per_channel=960,
    )

    p1 = chunker.ingest_frame(
        frame_48k,
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS,
    )
    p2 = chunker.ingest_frame(
        frame_48k,
        received_at_utc=BASE_UTC,
        received_at_monotonic_ns=BASE_MONO_NS + 20_000_000,
    )

    assert len(p1) == 1
    assert len(p2) == 1
    assert p1[0].sequence_number == 0
    assert p2[0].sequence_number == 1
    assert calls == 1  # Attempted once, then cached fallback without repeated failing loads

