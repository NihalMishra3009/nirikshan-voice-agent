"""Typed Phase 2 audio ingestion frame contracts and metadata-only health schemas."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

AUDIO_SAMPLE_RATE = 16000
AUDIO_CHANNELS = 1
AUDIO_SAMPLE_FORMAT = "pcm_s16le"
AUDIO_FRAME_DURATION_MS = 20
AUDIO_SAMPLES_PER_CHANNEL = 320
AUDIO_BYTES_PER_SAMPLE = 2
AUDIO_PAYLOAD_BYTES = (
    AUDIO_SAMPLES_PER_CHANNEL * AUDIO_CHANNELS * AUDIO_BYTES_PER_SAMPLE
)


class AudioIngestionStatus(str, Enum):
    """Lifecycle states for a per-track audio ingestion stream."""

    INITIALIZING = "INITIALIZING"
    STREAMING = "STREAMING"
    RECONNECTING = "RECONNECTING"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"


class AudioFramePacket(BaseModel):
    """Validated, immutable 20 ms 16 kHz mono pcm_s16le frame packet.

    Raw PCM payload stays strictly in memory and is excluded from repr/metadata dumps.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    call_id: str
    room_name: str
    participant_identity: str
    track_identity: str
    sequence_number: int
    received_at_utc: datetime
    received_at_monotonic_ns: int
    estimated_stream_offset_ms: int
    source_timestamp: int | None = None
    discontinuity: bool = False
    sample_rate: int
    channels: int
    sample_format: Literal["pcm_s16le"]
    frame_duration_ms: int
    samples_per_channel: int
    payload: bytes = Field(..., repr=False, exclude=True)

    @field_validator("discontinuity", mode="before")
    @classmethod
    def _validate_strict_bool(cls, value: bool) -> bool:
        if not isinstance(value, bool):
            raise ValueError("discontinuity must be an explicit bool")
        return value

    @field_validator(
        "call_id",
        "room_name",
        "participant_identity",
        "track_identity",
    )
    @classmethod
    def _validate_non_empty_identifier(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Identifier must be a non-empty string")
        return value.strip()

    @field_validator(
        "sequence_number",
        "received_at_monotonic_ns",
        "estimated_stream_offset_ms",
        mode="before",
    )
    @classmethod
    def _validate_non_negative_strict_int(cls, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("Value must be a non-negative integer")
        return value

    @field_validator("source_timestamp", mode="before")
    @classmethod
    def _validate_optional_source_timestamp(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("source_timestamp must be a non-negative integer when set")
        return value

    @field_validator("received_at_utc")
    @classmethod
    def _validate_utc_datetime(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("received_at_utc must be timezone-aware")
        return value.astimezone(timezone.utc)

    @field_validator("sample_rate", mode="before")
    @classmethod
    def _validate_sample_rate(cls, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value != AUDIO_SAMPLE_RATE:
            raise ValueError(f"sample_rate must be exactly {AUDIO_SAMPLE_RATE} Hz")
        return value

    @field_validator("channels", mode="before")
    @classmethod
    def _validate_channels(cls, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value != AUDIO_CHANNELS:
            raise ValueError(f"channels must be exactly {AUDIO_CHANNELS} (mono)")
        return value

    @field_validator("frame_duration_ms", mode="before")
    @classmethod
    def _validate_frame_duration_ms(cls, value: int) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value != AUDIO_FRAME_DURATION_MS
        ):
            raise ValueError(
                f"frame_duration_ms must be exactly {AUDIO_FRAME_DURATION_MS} ms"
            )
        return value

    @field_validator("samples_per_channel", mode="before")
    @classmethod
    def _validate_samples_per_channel(cls, value: int) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value != AUDIO_SAMPLES_PER_CHANNEL
        ):
            raise ValueError(
                f"samples_per_channel must be exactly {AUDIO_SAMPLES_PER_CHANNEL}"
            )
        return value

    @field_validator("payload", mode="before")
    @classmethod
    def _validate_payload(cls, value: bytes) -> bytes:
        if not isinstance(value, bytes):
            raise ValueError("payload must be raw bytes")
        if len(value) != AUDIO_PAYLOAD_BYTES:
            raise ValueError(
                f"payload must be exactly {AUDIO_PAYLOAD_BYTES} bytes, got {len(value)}"
            )
        return value

    def model_dump_metadata(self) -> dict[str, Any]:
        """Serialize metadata fields only, explicitly excluding raw PCM payload bytes."""
        data = self.model_dump(exclude={"payload"})
        data["payload_bytes"] = len(self.payload)
        return data


class StreamHealthMetrics(BaseModel):
    """Metadata-only health and buffer occupancy snapshot for a single audio track."""

    model_config = ConfigDict(extra="forbid")

    call_id: str
    room_name: str
    participant_identity: str
    track_identity: str
    ingestion_status: AudioIngestionStatus
    frames_received: int = Field(ge=0)
    frames_dropped: int = Field(ge=0)
    current_queue_depth: int = Field(ge=0)
    peak_queue_depth: int = Field(ge=0)
    discontinuity_count: int = Field(ge=0)
    last_frame_received_at: datetime | None = None
    last_error: str | None = None


ConsumerStateLiteral = Literal[
    "STOPPED",
    "CONNECTING",
    "WAITING_FOR_BORROWER",
    "SUBSCRIBING",
    "STREAMING",
    "DEGRADED",
    "STOPPING",
    "FAILED",
]


class CallAudioHealthResponse(BaseModel):
    """Metadata-only call-level audio ingestion health response (no raw PCM or tokens)."""

    model_config = ConfigDict(extra="forbid")

    call_id: str
    room_name: str
    expected_borrower_identity: str
    consumer_identity: str | None = None
    consumer_state: ConsumerStateLiteral = "STOPPED"
    ingestion_status: AudioIngestionStatus = AudioIngestionStatus.STOPPED
    degraded_reason: str | None = None
    last_error: str | None = None
    recovery_attempts: int = Field(ge=0, default=0)
    reconnect_attempts: int = Field(ge=0, default=0)
    recovery_in_flight: bool = False
    active_track_sid: str | None = None
    frames_received: int = Field(ge=0, default=0)
    frames_dropped: int = Field(ge=0, default=0)
    current_queue_depth: int = Field(ge=0, default=0)
    peak_queue_depth: int = Field(ge=0, default=0)
    sdk_queue_capacity: int = Field(ge=1, default=25)
    app_queue_capacity: int = Field(ge=1, default=25)
    discontinuity_count: int = Field(ge=0, default=0)
    upstream_timing_gaps: int = Field(ge=0, default=0)
    last_frame_received_at: datetime | None = None
    first_frame_received_at: datetime | None = None
    time_to_first_frame_ms: float | None = Field(ge=0.0, default=None)
    last_recovery_duration_ms: float | None = Field(ge=0.0, default=None)
    ingestion_latency_ms_avg: float | None = Field(ge=0.0, default=None)
    ingestion_latency_ms_p95: float | None = Field(ge=0.0, default=None)
    streams: list[StreamHealthMetrics] = Field(default_factory=list)
