"""20 ms PCM S16LE frame normalization, chunking, and sequence management."""

from datetime import datetime, timezone
import time
from typing import Protocol, runtime_checkable

from livekit import rtc
import numpy as np

from app.core.logging import get_logger
from app.schemas.audio import (
    AUDIO_BYTES_PER_SAMPLE,
    AUDIO_CHANNELS,
    AUDIO_FRAME_DURATION_MS,
    AUDIO_PAYLOAD_BYTES,
    AUDIO_SAMPLE_FORMAT,
    AUDIO_SAMPLE_RATE,
    AUDIO_SAMPLES_PER_CHANNEL,
    AudioFramePacket,
)

logger = get_logger(__name__)

DEFAULT_UPSTREAM_GAP_THRESHOLD_MS = 45


@runtime_checkable
class PcmAudioFrameLike(Protocol):
    """Minimal frame interface satisfied by ``livekit.rtc.AudioFrame`` and fakes."""

    @property
    def data(self) -> bytes | bytearray | memoryview:
        ...

    @property
    def sample_rate(self) -> int:
        ...

    @property
    def num_channels(self) -> int:
        ...

    @property
    def samples_per_channel(self) -> int:
        ...


@runtime_checkable
class AudioResamplerLike(Protocol):
    """Protocol for an optional stateful audio resampler (e.g. ``rtc.AudioResampler``)."""

    def push(self, data: rtc.AudioFrame) -> list[rtc.AudioFrame]:
        ...

    def flush(self) -> list[rtc.AudioFrame]:
        ...


def _validate_non_empty_id(label: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _validate_strict_positive_int(label: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _validate_strict_non_negative_int(label: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def convert_pcm_to_s16le_array(
    data: bytes | bytearray | memoryview | np.ndarray,
    *,
    expected_samples: int,
) -> np.ndarray:
    """Convert raw PCM audio buffer/array explicitly to 1D little-endian ``int16`` (``<i2``).

    Rejects sample-count mismatches and non-int16 numeric arrays so downstream
    framing never silently reinterprets float or 32-bit buffers.
    """
    _validate_strict_non_negative_int("expected_samples", expected_samples)

    if isinstance(data, np.ndarray):
        if data.dtype.kind not in {"i"} or data.dtype.itemsize != AUDIO_BYTES_PER_SAMPLE:
            raise ValueError(
                f"Expected signed 16-bit integer PCM ndarray, got dtype={data.dtype}"
            )
        arr = data.reshape(-1).astype("<i2", copy=False)
    elif isinstance(data, memoryview):
        if data.format in {"h", "H"} and data.itemsize == AUDIO_BYTES_PER_SAMPLE:
            if data.format == "H":
                raise ValueError("Unsigned 16-bit PCM is not supported; expected signed int16")
            arr = np.asarray(data, dtype=np.int16).reshape(-1).astype("<i2", copy=False)
        elif data.format in {"b", "B"} and data.itemsize == 1:
            raw_bytes = data.tobytes()
            if len(raw_bytes) != expected_samples * AUDIO_BYTES_PER_SAMPLE:
                raise ValueError(
                    f"Expected {expected_samples * AUDIO_BYTES_PER_SAMPLE} PCM bytes, "
                    f"got {len(raw_bytes)}"
                )
            arr = np.frombuffer(raw_bytes, dtype="<i2")
        else:
            raise ValueError(
                f"Unsupported memoryview PCM format={data.format!r}, itemsize={data.itemsize}"
            )
    elif isinstance(data, (bytes, bytearray)):
        expected_bytes = expected_samples * AUDIO_BYTES_PER_SAMPLE
        if len(data) != expected_bytes:
            raise ValueError(
                f"Expected {expected_bytes} PCM bytes, got {len(data)}"
            )
        arr = np.frombuffer(bytes(data), dtype="<i2")
    else:
        raise TypeError(
            f"Unsupported PCM data container {type(data).__name__}"
        )

    if arr.size != expected_samples:
        raise ValueError(
            f"Expected {expected_samples} total PCM samples, got {arr.size}"
        )
    return arr


def downmix_to_mono_s16le(
    samples: np.ndarray,
    *,
    num_channels: int,
    samples_per_channel: int,
) -> np.ndarray:
    """Downmix interleaved signed 16-bit PCM to mono ``<i2`` without int16 overflow."""
    _validate_strict_positive_int("num_channels", num_channels)
    _validate_strict_non_negative_int("samples_per_channel", samples_per_channel)

    if samples_per_channel == 0:
        return np.empty(0, dtype="<i2")

    if num_channels == 1:
        return samples.astype("<i2", copy=False)

    matrix = samples.reshape(samples_per_channel, num_channels).astype(np.int32)
    averaged = np.rint(matrix.mean(axis=1)).clip(-32768, 32767)
    return averaged.astype("<i2")


def resample_mono_s16le(
    mono_samples: np.ndarray,
    *,
    input_sample_rate: int,
    output_sample_rate: int,
) -> np.ndarray:
    """Deterministically resample 1D mono PCM S16LE in Python/NumPy as a fallback guard."""
    _validate_strict_positive_int("input_sample_rate", input_sample_rate)
    _validate_strict_positive_int("output_sample_rate", output_sample_rate)

    if mono_samples.size == 0 or input_sample_rate == output_sample_rate:
        return mono_samples.astype("<i2", copy=False)

    in_len = mono_samples.size
    out_len = int(round(in_len * output_sample_rate / input_sample_rate))
    if out_len <= 0:
        return np.empty(0, dtype="<i2")

    src_x = np.arange(in_len, dtype=np.float64)
    dst_x = np.linspace(0.0, float(in_len), num=out_len, endpoint=False)
    interpolated = np.interp(dst_x, src_x, mono_samples.astype(np.float64))
    return np.rint(interpolated).clip(-32768, 32767).astype("<i2")


class PcmFrameChunker:
    """Normalizes incoming audio frames into strictly 20 ms (640-byte) ``AudioFramePacket``s.

    Design guarantees:
    - Assigns strictly monotonic ``sequence_number`` values (0, 1, 2, ...) **at
      ingestion** prior to queuing in ``BoundedTrackAudioBuffer``.
    - Converts audio explicitly to signed 16-bit little-endian PCM (``pcm_s16le``),
      applying defensive mono downmixing and sample-rate normalization if an
      upstream frame arrives non-normalized.
    - Separates three timing concepts per Phase 2 contract:
      1. ``received_at_utc`` / ``received_at_monotonic_ns`` (server receipt time),
      2. ``estimated_stream_offset_ms = sequence_number * 20`` (estimated post-ingestion
         timeline, **not** an authoritative capture clock), and
      3. ``source_timestamp`` (``None`` unless genuinely exposed upstream).
    - Detects upstream arrival timing gaps exceeding ``upstream_gap_threshold_ms``,
      discards any orphan sub-20ms partial tail across the gap so audio is never
      silently spliced, and flags ``discontinuity=True`` on the next emitted packet.
    """

    def __init__(
        self,
        *,
        call_id: str,
        room_name: str,
        participant_identity: str,
        track_identity: str,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        channels: int = AUDIO_CHANNELS,
        frame_duration_ms: int = AUDIO_FRAME_DURATION_MS,
        upstream_gap_threshold_ms: int = DEFAULT_UPSTREAM_GAP_THRESHOLD_MS,
        resampler: AudioResamplerLike | None = None,
        use_native_resampler: bool = True,
    ) -> None:
        self._call_id = _validate_non_empty_id("call_id", call_id)
        self._room_name = _validate_non_empty_id("room_name", room_name)
        self._participant_identity = _validate_non_empty_id(
            "participant_identity", participant_identity
        )
        self._track_identity = _validate_non_empty_id("track_identity", track_identity)

        if _validate_strict_positive_int("sample_rate", sample_rate) != AUDIO_SAMPLE_RATE:
            raise ValueError(f"sample_rate must be {AUDIO_SAMPLE_RATE} Hz")
        if _validate_strict_positive_int("channels", channels) != AUDIO_CHANNELS:
            raise ValueError(f"channels must be {AUDIO_CHANNELS} (mono)")
        if (
            _validate_strict_positive_int("frame_duration_ms", frame_duration_ms)
            != AUDIO_FRAME_DURATION_MS
        ):
            raise ValueError(f"frame_duration_ms must be {AUDIO_FRAME_DURATION_MS} ms")

        _validate_strict_positive_int(
            "upstream_gap_threshold_ms", upstream_gap_threshold_ms
        )
        if upstream_gap_threshold_ms <= frame_duration_ms:
            raise ValueError(
                "upstream_gap_threshold_ms must exceed frame_duration_ms (20 ms)"
            )

        self._sample_rate = sample_rate
        self._channels = channels
        self._frame_duration_ms = frame_duration_ms
        self._upstream_gap_threshold_ns = upstream_gap_threshold_ms * 1_000_000

        self._injected_resampler = resampler
        self._native_resampler: AudioResamplerLike | None = None
        self._native_resampler_input_rate: int | None = None
        self._use_native_resampler = use_native_resampler
        self._native_resampler_unavailable_logged = False

        self._accumulator = bytearray()
        self._next_sequence_number = 0
        self._last_ingest_monotonic_ns: int | None = None
        self._pending_discontinuity = False

        self._frames_emitted = 0
        self._upstream_timing_gaps = 0
        self._discontinuities_flagged = 0
        self._resampler_invocations = 0

    @property
    def call_id(self) -> str:
        return self._call_id

    @property
    def room_name(self) -> str:
        return self._room_name

    @property
    def participant_identity(self) -> str:
        return self._participant_identity

    @property
    def track_identity(self) -> str:
        return self._track_identity

    @property
    def next_sequence_number(self) -> int:
        return self._next_sequence_number

    @property
    def buffered_bytes(self) -> int:
        return len(self._accumulator)

    @property
    def frames_emitted(self) -> int:
        return self._frames_emitted

    @property
    def upstream_timing_gaps(self) -> int:
        return self._upstream_timing_gaps

    @property
    def discontinuities_flagged(self) -> int:
        return self._discontinuities_flagged

    @property
    def resampler_invocations(self) -> int:
        return self._resampler_invocations

    def mark_discontinuity(self, *, clear_partial_frame: bool = True) -> int:
        """Mark the next emitted frame as discontinuous and optionally drop partial bytes.

        Returns the number of discarded partial-frame bytes.
        """
        self._pending_discontinuity = True
        discarded = 0
        if clear_partial_frame and self._accumulator:
            discarded = len(self._accumulator)
            self._accumulator.clear()
        return discarded

    def reset(self) -> int:
        """Clear residual accumulation and timing state on reconnect/track resubscribe.

        Preserves ``next_sequence_number`` so ingestion sequences remain unique and
        monotonic across transient disruptions, while ensuring the first resumed
        frame carries ``discontinuity=True`` if prior frames were emitted.
        """
        self._last_ingest_monotonic_ns = None
        self._native_resampler = None
        self._native_resampler_input_rate = None
        if self._frames_emitted > 0:
            self._pending_discontinuity = True
        discarded = len(self._accumulator)
        self._accumulator.clear()
        return discarded

    def _normalize_sample_rate(
        self,
        mono_s16le: np.ndarray,
        *,
        input_sample_rate: int,
    ) -> np.ndarray:
        if input_sample_rate == self._sample_rate:
            return mono_s16le

        self._resampler_invocations += 1
        active_resampler = self._injected_resampler

        if active_resampler is None and self._use_native_resampler:
            if (
                self._native_resampler is not None
                and self._native_resampler_input_rate == input_sample_rate
            ):
                active_resampler = self._native_resampler
            elif not self._native_resampler_unavailable_logged:
                try:
                    self._native_resampler = rtc.AudioResampler(
                        input_sample_rate,
                        self._sample_rate,
                        num_channels=self._channels,
                    )
                    self._native_resampler_input_rate = input_sample_rate
                    active_resampler = self._native_resampler
                except (ImportError, OSError) as exc:
                    self._native_resampler_unavailable_logged = True
                    logger.warning(
                        "Native rtc.AudioResampler unavailable (%s); using NumPy resampling guard",
                        type(exc).__name__,
                    )

        if active_resampler is not None:
            src_frame = rtc.AudioFrame(
                data=mono_s16le.tobytes(),
                sample_rate=input_sample_rate,
                num_channels=self._channels,
                samples_per_channel=int(mono_s16le.size),
            )
            resampled_frames = active_resampler.push(src_frame)
            if not resampled_frames:
                return np.empty(0, dtype="<i2")
            chunks: list[np.ndarray] = []
            for out in resampled_frames:
                if out.sample_rate != self._sample_rate or out.num_channels != self._channels:
                    raise ValueError(
                        "Resampler output format mismatch: "
                        f"got {out.sample_rate}Hz/{out.num_channels}ch, "
                        f"expected {self._sample_rate}Hz/{self._channels}ch"
                    )
                chunks.append(
                    convert_pcm_to_s16le_array(
                        out.data,
                        expected_samples=out.samples_per_channel * out.num_channels,
                    )
                )
            return np.concatenate(chunks).astype("<i2", copy=False)

        return resample_mono_s16le(
            mono_s16le,
            input_sample_rate=input_sample_rate,
            output_sample_rate=self._sample_rate,
        )

    def ingest_frame(
        self,
        frame: PcmAudioFrameLike,
        *,
        received_at_utc: datetime | None = None,
        received_at_monotonic_ns: int | None = None,
        source_timestamp: int | None = None,
        discontinuity: bool = False,
    ) -> list[AudioFramePacket]:
        """Normalize one incoming audio frame and emit zero or more 20 ms packets."""
        if not isinstance(discontinuity, bool):
            raise ValueError("discontinuity must be an explicit bool")

        in_rate = _validate_strict_positive_int("frame.sample_rate", frame.sample_rate)
        in_channels = _validate_strict_positive_int(
            "frame.num_channels", frame.num_channels
        )
        in_samples = _validate_strict_non_negative_int(
            "frame.samples_per_channel", frame.samples_per_channel
        )

        if source_timestamp is not None:
            _validate_strict_non_negative_int("source_timestamp", source_timestamp)

        utc_now = (
            datetime.now(timezone.utc) if received_at_utc is None else received_at_utc
        )
        if utc_now.tzinfo is None or utc_now.utcoffset() is None:
            raise ValueError("received_at_utc must be timezone-aware")
        utc_now = utc_now.astimezone(timezone.utc)

        mono_ns = (
            time.monotonic_ns()
            if received_at_monotonic_ns is None
            else _validate_strict_non_negative_int(
                "received_at_monotonic_ns", received_at_monotonic_ns
            )
        )

        raw_s16le = convert_pcm_to_s16le_array(
            frame.data,
            expected_samples=in_samples * in_channels,
        )

        if in_samples == 0:
            if discontinuity:
                self.mark_discontinuity(clear_partial_frame=True)
            return []

        if self._last_ingest_monotonic_ns is not None:
            delta_ns = mono_ns - self._last_ingest_monotonic_ns
            if delta_ns < 0:
                raise ValueError(
                    "received_at_monotonic_ns must be monotonically non-decreasing"
                )
            if delta_ns > self._upstream_gap_threshold_ns:
                self._upstream_timing_gaps += 1
                self.mark_discontinuity(clear_partial_frame=True)
        self._last_ingest_monotonic_ns = mono_ns

        if discontinuity:
            self.mark_discontinuity(clear_partial_frame=True)

        mono_s16le = downmix_to_mono_s16le(
            raw_s16le,
            num_channels=in_channels,
            samples_per_channel=in_samples,
        )
        normalized_s16le = self._normalize_sample_rate(
            mono_s16le,
            input_sample_rate=in_rate,
        )

        if normalized_s16le.size > 0:
            self._accumulator.extend(normalized_s16le.tobytes())

        emitted: list[AudioFramePacket] = []
        offset = 0
        total_len = len(self._accumulator)
        while total_len - offset >= AUDIO_PAYLOAD_BYTES:
            payload = bytes(self._accumulator[offset : offset + AUDIO_PAYLOAD_BYTES])
            offset += AUDIO_PAYLOAD_BYTES

            seq = self._next_sequence_number
            self._next_sequence_number += 1

            is_discontinuous = self._pending_discontinuity
            self._pending_discontinuity = False
            if is_discontinuous:
                self._discontinuities_flagged += 1

            packet = AudioFramePacket(
                call_id=self._call_id,
                room_name=self._room_name,
                participant_identity=self._participant_identity,
                track_identity=self._track_identity,
                sequence_number=seq,
                received_at_utc=utc_now,
                received_at_monotonic_ns=mono_ns,
                estimated_stream_offset_ms=seq * self._frame_duration_ms,
                source_timestamp=source_timestamp,
                discontinuity=is_discontinuous,
                sample_rate=AUDIO_SAMPLE_RATE,
                channels=AUDIO_CHANNELS,
                sample_format=AUDIO_SAMPLE_FORMAT,
                frame_duration_ms=AUDIO_FRAME_DURATION_MS,
                samples_per_channel=AUDIO_SAMPLES_PER_CHANNEL,
                payload=payload,
            )
            emitted.append(packet)
            self._frames_emitted += 1

        if offset > 0:
            del self._accumulator[:offset]

        return emitted

    def ingest_pcm_bytes(
        self,
        pcm_bytes: bytes,
        *,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        num_channels: int = AUDIO_CHANNELS,
        received_at_utc: datetime | None = None,
        received_at_monotonic_ns: int | None = None,
        source_timestamp: int | None = None,
        discontinuity: bool = False,
    ) -> list[AudioFramePacket]:
        """Convenience wrapper accepting raw little-endian ``int16`` byte payloads."""
        if not isinstance(pcm_bytes, (bytes, bytearray)):
            raise TypeError("pcm_bytes must be bytes or bytearray")
        _validate_strict_positive_int("num_channels", num_channels)
        bytes_per_frame = num_channels * AUDIO_BYTES_PER_SAMPLE
        if len(pcm_bytes) % bytes_per_frame != 0:
            raise ValueError(
                f"pcm_bytes length {len(pcm_bytes)} is not aligned to {bytes_per_frame}-byte samples"
            )
        samples_per_channel = len(pcm_bytes) // bytes_per_frame
        audio_frame = rtc.AudioFrame(
            data=bytes(pcm_bytes),
            sample_rate=sample_rate,
            num_channels=num_channels,
            samples_per_channel=samples_per_channel,
        )
        return self.ingest_frame(
            audio_frame,
            received_at_utc=received_at_utc,
            received_at_monotonic_ns=received_at_monotonic_ns,
            source_timestamp=source_timestamp,
            discontinuity=discontinuity,
        )
