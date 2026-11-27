"""LiveKit RTC subscribe-only borrower audio consumer (Phase 2 Milestone 2B)."""

import argparse
import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import sys
import time
from typing import Any, Protocol
from uuid import uuid4

from livekit import api, rtc
from livekit.protocol import models as lk_models

from app.config import Settings, get_settings
from app.core.logging import get_logger
from app.media.audio_buffer import BoundedTrackAudioBuffer
from app.media.frame_chunker import PcmFrameChunker
from app.media.sink import AudioFrameSink, NoopAudioFrameSink
from app.schemas.audio import (
    AudioIngestionStatus,
    CallAudioHealthResponse,
    StreamHealthMetrics,
)
from app.services.token_service import TokenService

logger = get_logger(__name__)

_TASK_CANCEL_TIMEOUT_SECONDS = 3.0
_STREAM_CLOSE_TIMEOUT_SECONDS = 2.0
_DEFAULT_CONNECT_RETRY_BACKOFFS = (0.5, 1.0, 2.0)
_DEFAULT_RECONNECT_BACKOFFS = (1.0, 2.0, 4.0)
_DEFAULT_BORROWER_JOIN_TIMEOUT_SECONDS = 30.0
_DEFAULT_RECOVERY_TRACK_WAIT_SECONDS = 15.0
_DEFAULT_RECOVERY_PROBE_INTERVALS_SECONDS = (5.0, 10.0, 15.0, 30.0)


class AudioConsumerState(str, Enum):
    """Explicit runtime states for a single-call LiveKit audio consumer."""

    STOPPED = "STOPPED"
    CONNECTING = "CONNECTING"
    WAITING_FOR_BORROWER = "WAITING_FOR_BORROWER"
    SUBSCRIBING = "SUBSCRIBING"
    STREAMING = "STREAMING"
    DEGRADED = "DEGRADED"
    STOPPING = "STOPPING"
    FAILED = "FAILED"


@dataclass(frozen=True)
class BorrowerPresenceStatus:
    """Server-verified presence and microphone track status for a participant."""

    in_room: bool
    has_microphone_track: bool


class AudioStreamLike(Protocol):
    """Minimal async-iterable audio stream interface matching ``rtc.AudioStream``."""

    def __aiter__(self) -> AsyncIterator[Any]:
        ...

    async def aclose(self) -> None:
        ...


RoomFactory = Callable[[], Any]
AudioStreamFactory = Callable[..., AudioStreamLike]
ParticipantPresenceChecker = Callable[[str, str], Awaitable[BorrowerPresenceStatus]]
ConsumerStateCallback = Callable[
    [str, AudioConsumerState, AudioIngestionStatus, str | None, str | None],
    Awaitable[None] | None,
]


def _validate_non_empty(label: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def is_authorized_borrower_participant(
    participant: Any,
    *,
    expected_borrower_identity: str,
    consumer_identity: str,
) -> bool:
    """Return True iff ``participant`` is the exact expected non-hidden borrower."""
    if participant is None:
        return False

    identity = getattr(participant, "identity", None)
    if not isinstance(identity, str) or not identity:
        return False
    if identity != expected_borrower_identity:
        return False
    if identity == consumer_identity:
        return False
    if identity.startswith(("test-", "ingest-")):
        return False

    permissions = getattr(participant, "permissions", None)
    if bool(getattr(permissions, "hidden", False)):
        return False

    return True


def is_borrower_microphone_publication(
    publication: Any,
    participant: Any,
    *,
    expected_borrower_identity: str,
    consumer_identity: str,
) -> bool:
    """Return True iff ``publication`` is the authorized borrower's microphone audio track."""
    if publication is None:
        return False
    if not is_authorized_borrower_participant(
        participant,
        expected_borrower_identity=expected_borrower_identity,
        consumer_identity=consumer_identity,
    ):
        return False

    kind = getattr(publication, "kind", None)
    source = getattr(publication, "source", None)
    return (
        kind == rtc.TrackKind.KIND_AUDIO
        and source == rtc.TrackSource.SOURCE_MICROPHONE
    )


async def fetch_borrower_mic_presence(
    settings: Settings,
    room_name: str,
    participant_identity: str,
) -> BorrowerPresenceStatus:
    """Query LiveKit Server API for authoritative borrower presence and mic track status."""
    http_url = settings.livekit_http_url.strip()
    api_key = settings.livekit_api_key.strip()
    api_secret = settings.livekit_api_secret.strip()
    if not http_url or not api_key or not api_secret:
        return BorrowerPresenceStatus(in_room=False, has_microphone_track=False)

    try:
        async with api.LiveKitAPI(
            url=http_url,
            api_key=api_key,
            api_secret=api_secret,
        ) as client:
            info = await client.room.get_participant(
                api.RoomParticipantIdentity(
                    room=room_name,
                    identity=participant_identity,
                )
            )
    except Exception:
        return BorrowerPresenceStatus(in_room=False, has_microphone_track=False)

    in_room = info.state in {
        lk_models.ParticipantInfo.State.JOINED,
        lk_models.ParticipantInfo.State.ACTIVE,
    }
    has_mic = any(
        track.type == lk_models.TrackType.AUDIO
        and track.source == lk_models.TrackSource.MICROPHONE
        for track in info.tracks
    )
    return BorrowerPresenceStatus(in_room=in_room, has_microphone_track=has_mic)


def _default_audio_stream_factory(
    *,
    track: rtc.Track,
    loop: asyncio.AbstractEventLoop,
    capacity: int,
    sample_rate: int,
    num_channels: int,
    frame_size_ms: int,
) -> rtc.AudioStream:
    """Create a native LiveKit ``AudioStream`` using verified keyword arguments."""
    return rtc.AudioStream.from_track(
        track=track,
        loop=loop,
        capacity=capacity,
        sample_rate=sample_rate,
        num_channels=num_channels,
        frame_size_ms=frame_size_ms,
    )


def _map_buffer_status(state: AudioConsumerState) -> AudioIngestionStatus:
    if state == AudioConsumerState.STREAMING:
        return AudioIngestionStatus.STREAMING
    if state in {AudioConsumerState.DEGRADED, AudioConsumerState.FAILED}:
        return AudioIngestionStatus.DEGRADED
    if state in {AudioConsumerState.STOPPING, AudioConsumerState.STOPPED}:
        return AudioIngestionStatus.STOPPED
    return AudioIngestionStatus.INITIALIZING


class LiveKitAudioConsumer:
    """Hidden, subscribe-only LiveKit RTC audio consumer with bounded Gate B recovery."""

    def __init__(
        self,
        *,
        call_id: str,
        room_name: str,
        expected_borrower_identity: str,
        settings: Settings,
        token_service: TokenService,
        sink: AudioFrameSink | None = None,
        consumer_identity: str | None = None,
        room_factory: RoomFactory | None = None,
        audio_stream_factory: AudioStreamFactory | None = None,
        presence_checker: ParticipantPresenceChecker | None = None,
        max_connect_retries: int | None = None,
        connect_retry_backoffs: tuple[float, ...] = _DEFAULT_CONNECT_RETRY_BACKOFFS,
        reconnect_backoffs: tuple[float, ...] = _DEFAULT_RECONNECT_BACKOFFS,
        borrower_join_timeout_seconds: float | None = _DEFAULT_BORROWER_JOIN_TIMEOUT_SECONDS,
        recovery_track_wait_seconds: float = _DEFAULT_RECOVERY_TRACK_WAIT_SECONDS,
        max_recovery_attempts: int = 1,
        recovery_probe_intervals_seconds: tuple[float, ...] = _DEFAULT_RECOVERY_PROBE_INTERVALS_SECONDS,
        on_state_change: ConsumerStateCallback | None = None,
    ) -> None:
        self._call_id = _validate_non_empty("call_id", call_id)
        self._room_name = _validate_non_empty("room_name", room_name)
        self._expected_borrower_identity = _validate_non_empty(
            "expected_borrower_identity",
            expected_borrower_identity,
        )
        if self._expected_borrower_identity.startswith(("test-", "ingest-")):
            raise ValueError(
                "expected_borrower_identity must not use a test or ingest prefix"
            )

        resolved_consumer_id = (
            f"ingest-{self._call_id}-{uuid4().hex[:6]}"
            if consumer_identity is None
            else _validate_non_empty("consumer_identity", consumer_identity)
        )
        if resolved_consumer_id.startswith(("caller-", "test-")):
            raise ValueError(
                "consumer_identity must not reuse a caller or test participant prefix"
            )
        if resolved_consumer_id == self._expected_borrower_identity:
            raise ValueError("consumer_identity must differ from expected_borrower_identity")

        if max_recovery_attempts < 0 or max_recovery_attempts > 1:
            raise ValueError("max_recovery_attempts must be 0 or 1")
        if recovery_track_wait_seconds <= 0:
            raise ValueError("recovery_track_wait_seconds must be positive")
        if borrower_join_timeout_seconds is not None and borrower_join_timeout_seconds <= 0:
            raise ValueError("borrower_join_timeout_seconds must be positive when set")

        self._consumer_identity = resolved_consumer_id
        self._previous_consumer_identities: list[str] = []
        self._settings = settings
        self._token_service = token_service
        self._sink: AudioFrameSink = sink or NoopAudioFrameSink()
        self._room_factory: RoomFactory = room_factory or rtc.Room
        self._audio_stream_factory: AudioStreamFactory = (
            audio_stream_factory or _default_audio_stream_factory
        )
        self._presence_checker: ParticipantPresenceChecker = (
            presence_checker
            or (lambda room, identity: fetch_borrower_mic_presence(self._settings, room, identity))
        )

        self._max_connect_retries = (
            settings.audio_consumer_max_reconnects
            if max_connect_retries is None
            else max(0, max_connect_retries)
        )
        self._connect_retry_backoffs = connect_retry_backoffs
        self._reconnect_backoffs = reconnect_backoffs
        self._borrower_join_timeout_seconds = borrower_join_timeout_seconds
        self._recovery_track_wait_seconds = recovery_track_wait_seconds
        self._max_recovery_attempts = max_recovery_attempts
        self._recovery_probe_intervals_seconds = recovery_probe_intervals_seconds

        self._state = AudioConsumerState.STOPPED
        self._last_error: str | None = None
        self._degraded_reason: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lifecycle_lock = asyncio.Lock()

        self._room: Any | None = None
        self._active_track_sid: str | None = None
        self._audio_stream: AudioStreamLike | None = None
        self._chunker: PcmFrameChunker | None = None
        self._buffer: BoundedTrackAudioBuffer | None = None

        self._reader_task: asyncio.Task[None] | None = None
        self._drain_task: asyncio.Task[None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._recovery_watch_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._frame_ready = asyncio.Event()
        self._stream_finished = False
        self._stopped_notified = False
        self._pending_tasks: set[asyncio.Task[Any]] = set()

        # Sequence continuity and bounded recovery tracking (preserved across streams/reconnects).
        self._preserved_next_sequence = 0
        self._chunker_sequence_offset = 0
        self._force_first_frame_discontinuity = False
        self._connect_attempts_used = 0
        self._reconnect_attempts_used = 0
        self._recovery_attempts = 0
        self._recovery_in_flight = False
        self._reconnect_in_flight = False
        self._stopping = False

        self._on_state_change = on_state_change
        self._started_monotonic_ns: int | None = None
        self._first_frame_received_at: datetime | None = None
        self._time_to_first_frame_ms: float | None = None
        self._recovery_started_monotonic_ns: int | None = None
        self._last_recovery_duration_ms: float | None = None
        self._latencies_ms: deque[float] = deque(maxlen=200)
        self._last_closed_metrics: StreamHealthMetrics | None = None

    @property
    def call_id(self) -> str:
        return self._call_id

    @property
    def room_name(self) -> str:
        return self._room_name

    @property
    def expected_borrower_identity(self) -> str:
        return self._expected_borrower_identity

    @property
    def consumer_identity(self) -> str:
        return self._consumer_identity

    @property
    def previous_consumer_identities(self) -> tuple[str, ...]:
        return tuple(self._previous_consumer_identities)

    @property
    def state(self) -> AudioConsumerState:
        return self._state

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def degraded_reason(self) -> str | None:
        return self._degraded_reason

    @property
    def recovery_attempts(self) -> int:
        return self._recovery_attempts

    @property
    def reconnect_attempts_used(self) -> int:
        return self._reconnect_attempts_used

    @property
    def connect_attempts_used(self) -> int:
        return self._connect_attempts_used

    @property
    def preserved_next_sequence(self) -> int:
        return self._preserved_next_sequence

    @property
    def active_track_sid(self) -> str | None:
        return self._active_track_sid

    @property
    def buffer(self) -> BoundedTrackAudioBuffer | None:
        return self._buffer

    @property
    def chunker(self) -> PcmFrameChunker | None:
        return self._chunker

    def _set_state(
        self,
        new_state: AudioConsumerState,
        *,
        error: str | None = None,
        degraded_reason: str | None = None,
    ) -> None:
        prev_state = self._state
        prev_reason = self._degraded_reason
        prev_err = self._last_error

        self._state = new_state
        if error is not None:
            self._last_error = error[:256]
        if degraded_reason is not None:
            self._degraded_reason = degraded_reason
        elif new_state == AudioConsumerState.STREAMING:
            self._degraded_reason = None

        if (
            self._on_state_change is not None
            and self._loop is not None
            and not self._loop.is_closed()
            and (
                self._state != prev_state
                or self._degraded_reason != prev_reason
                or self._last_error != prev_err
            )
        ):
            status = _map_buffer_status(self._state)
            try:
                res = self._on_state_change(
                    self._call_id,
                    self._state,
                    status,
                    self._degraded_reason,
                    self._last_error,
                )
                if asyncio.iscoroutine(res):
                    self._track_background_task(res)
            except Exception:
                pass

    def _rotate_consumer_identity(self) -> str:
        """Issue a fresh consumer identity for recreated/reconnected room sessions."""
        self._previous_consumer_identities.append(self._consumer_identity)
        while True:
            candidate = f"ingest-{self._call_id}-{uuid4().hex[:6]}"
            if (
                candidate != self._consumer_identity
                and candidate not in self._previous_consumer_identities
            ):
                self._consumer_identity = candidate
                return candidate

    def _track_background_task(self, coro: Any) -> asyncio.Task[Any]:
        if self._loop is None:
            raise RuntimeError("Consumer event loop is not active")
        task = self._loop.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)
        return task

    def _cancel_task_nowait(self, task: asyncio.Task[Any] | None) -> None:
        if task is None or task.done() or task is asyncio.current_task():
            return
        task.cancel()

    async def _await_task_cleanup(self, task: asyncio.Task[Any] | None) -> None:
        if task is None or task is asyncio.current_task():
            return
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
            await asyncio.wait_for(task, timeout=_TASK_CANCEL_TIMEOUT_SECONDS)

    def _arm_watchdog_locked(self, timeout_seconds: float | None, *, is_recovery: bool) -> None:
        self._cancel_task_nowait(self._watchdog_task)
        self._watchdog_task = None
        if timeout_seconds is None or self._loop is None or self._stopping:
            return
        self._watchdog_task = self._loop.create_task(
            self._pre_stream_watchdog_loop(timeout_seconds, is_recovery=is_recovery)
        )

    def _disarm_watchdog_locked(self) -> None:
        self._cancel_task_nowait(self._watchdog_task)
        self._watchdog_task = None

    def is_borrower_microphone(self, publication: Any, participant: Any) -> bool:
        """Check whether a remote publication belongs to this call's borrower mic."""
        return is_borrower_microphone_publication(
            publication,
            participant,
            expected_borrower_identity=self._expected_borrower_identity,
            consumer_identity=self._consumer_identity,
        )

    async def _connect_with_bounded_retries(
        self,
        *,
        backoffs: tuple[float, ...],
        max_retries: int,
    ) -> Any:
        """Connect to LiveKit with bounded retry attempts and safe cleanup of failed rooms."""
        attempted_rooms: dict[int, Any] = {}
        last_exc: Exception | None = None
        total_attempts = 1 + max(0, max_retries)

        for attempt in range(total_attempts):
            if self._stopping:
                raise asyncio.CancelledError("Consumer is stopping")

            self._connect_attempts_used += 1
            room = self._room_factory()
            attempted_rooms[id(room)] = room
            self._register_room_handlers(room)

            token = self._token_service.create_audio_consumer_token(
                room_name=self._room_name,
                consumer_identity=self._consumer_identity,
                metadata=f'{{"role":"audio_ingest","call_id":"{self._call_id}"}}',
            )

            try:
                await room.connect(
                    self._settings.livekit_url,
                    token,
                    options=rtc.RoomOptions(auto_subscribe=False),
                )
            except asyncio.CancelledError:
                for failed_room in attempted_rooms.values():
                    with suppress(Exception):
                        await failed_room.disconnect()
                raise
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "Audio consumer connect attempt %d/%d failed call_id=%s room=%s (%s)",
                    attempt + 1,
                    total_attempts,
                    self._call_id,
                    self._room_name,
                    type(exc).__name__,
                )
                if attempt < max_retries:
                    delay = (
                        backoffs[min(attempt, len(backoffs) - 1)]
                        if backoffs
                        else 0.0
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    # Rotate consumer identity before retrying a recreated participant.
                    self._rotate_consumer_identity()
                continue

            connected_room_name = getattr(room, "name", None)
            if (
                isinstance(connected_room_name, str)
                and connected_room_name
                and connected_room_name != self._room_name
            ):
                with suppress(Exception):
                    await room.disconnect()
                raise RuntimeError(
                    f"Connected to unexpected room {connected_room_name!r}, expected {self._room_name!r}"
                )

            return room

        # Deduplicate by object identity so mocked singleton rooms receive a single disconnect.
        for failed_room in attempted_rooms.values():
            with suppress(Exception):
                await failed_room.disconnect()

        assert last_exc is not None
        raise last_exc

    async def start(self) -> None:
        """Connect to the LiveKit room and begin selective borrower mic subscription."""
        async with self._lifecycle_lock:
            if self._state not in {AudioConsumerState.STOPPED, AudioConsumerState.FAILED}:
                return

            self._stopping = False
            self._loop = asyncio.get_running_loop()
            self._started_monotonic_ns = time.monotonic_ns()
            self._last_error = None
            self._degraded_reason = None
            self._set_state(AudioConsumerState.CONNECTING)

            try:
                room = await self._connect_with_bounded_retries(
                    backoffs=self._connect_retry_backoffs,
                    max_retries=self._max_connect_retries,
                )
            except Exception as exc:
                self._set_state(
                    AudioConsumerState.FAILED,
                    error=f"Room connection failed: {type(exc).__name__}",
                )
                self._room = None
                raise

            self._room = room
            self._set_state(AudioConsumerState.WAITING_FOR_BORROWER)
            logger.info(
                "Audio consumer connected call_id=%s room=%s consumer=%s target_borrower=%s",
                self._call_id,
                self._room_name,
                self._consumer_identity,
                self._expected_borrower_identity,
            )

            await self._scan_existing_participants(room)
            if self._state in {
                AudioConsumerState.WAITING_FOR_BORROWER,
                AudioConsumerState.SUBSCRIBING,
            }:
                self._arm_watchdog_locked(
                    self._borrower_join_timeout_seconds,
                    is_recovery=False,
                )

    def _register_room_handlers(self, room: Any) -> None:
        """Bind synchronous LiveKit Room callbacks onto consumer lifecycle handlers."""

        def _on_track_published(publication: Any, participant: Any) -> None:
            if room is not self._room:
                return
            if self._stopping or self._state in {
                AudioConsumerState.STOPPING,
                AudioConsumerState.STOPPED,
                AudioConsumerState.DEGRADED,
                AudioConsumerState.FAILED,
            }:
                return
            if not self.is_borrower_microphone(publication, participant):
                logger.debug(
                    "Ignoring non-borrower or non-mic publication call_id=%s identity=%s kind=%s source=%s",
                    self._call_id,
                    getattr(participant, "identity", None),
                    getattr(publication, "kind", None),
                    getattr(publication, "source", None),
                )
                return
            if not getattr(publication, "subscribed", False):
                if self._state == AudioConsumerState.WAITING_FOR_BORROWER:
                    self._set_state(AudioConsumerState.SUBSCRIBING)
                publication.set_subscribed(True)

        def _on_track_subscribed(track: Any, publication: Any, participant: Any) -> None:
            if room is not self._room:
                return
            if self._stopping or self._state in {
                AudioConsumerState.STOPPING,
                AudioConsumerState.STOPPED,
                AudioConsumerState.DEGRADED,
                AudioConsumerState.FAILED,
            }:
                return
            if not self.is_borrower_microphone(publication, participant):
                with suppress(Exception):
                    if hasattr(publication, "set_subscribed"):
                        publication.set_subscribed(False)
                return
            self._track_background_task(
                self._activate_borrower_track(track, publication, participant)
            )

        def _on_track_unsubscribed(track: Any, publication: Any, participant: Any) -> None:
            if room is not self._room:
                return
            pub_sid = getattr(publication, "sid", None) or getattr(track, "sid", None)
            if (
                is_authorized_borrower_participant(
                    participant,
                    expected_borrower_identity=self._expected_borrower_identity,
                    consumer_identity=self._consumer_identity,
                )
                and pub_sid
                and pub_sid == self._active_track_sid
            ):
                self._track_background_task(self._handle_borrower_track_ended(pub_sid))

        def _on_participant_disconnected(participant: Any) -> None:
            if room is not self._room:
                return
            if is_authorized_borrower_participant(
                participant,
                expected_borrower_identity=self._expected_borrower_identity,
                consumer_identity=self._consumer_identity,
            ):
                self._track_background_task(
                    self._handle_borrower_track_ended(self._active_track_sid)
                )

        def _on_disconnected(reason: Any = None) -> None:
            if room is not self._room:
                return
            if self._stopping or self._state in {
                AudioConsumerState.STOPPING,
                AudioConsumerState.STOPPED,
                AudioConsumerState.DEGRADED,
                AudioConsumerState.FAILED,
            }:
                return
            if not self._reconnect_in_flight and self._loop is not None:
                self._reconnect_in_flight = True
                self._reconnect_task = self._loop.create_task(
                    self._handle_unexpected_disconnect(reason)
                )

        room.on("track_published", _on_track_published)
        room.on("track_subscribed", _on_track_subscribed)
        room.on("track_unsubscribed", _on_track_unsubscribed)
        room.on("participant_disconnected", _on_participant_disconnected)
        room.on("disconnected", _on_disconnected)

    async def _scan_existing_participants(self, room: Any) -> None:
        """Inspect remote participants already in the room prior to connect completion."""
        remote_participants = getattr(room, "remote_participants", {}) or {}
        for participant in list(remote_participants.values()):
            if not is_authorized_borrower_participant(
                participant,
                expected_borrower_identity=self._expected_borrower_identity,
                consumer_identity=self._consumer_identity,
            ):
                continue

            publications = getattr(participant, "track_publications", {}) or {}
            for publication in list(publications.values()):
                if not self.is_borrower_microphone(publication, participant):
                    continue

                track = getattr(publication, "track", None)
                if getattr(publication, "subscribed", False) and track is not None:
                    await self._activate_borrower_track_locked(
                        track, publication, participant
                    )
                else:
                    self._set_state(AudioConsumerState.SUBSCRIBING)
                    publication.set_subscribed(True)
                return

    async def _activate_borrower_track(
        self,
        track: Any,
        publication: Any,
        participant: Any,
    ) -> None:
        async with self._lifecycle_lock:
            await self._activate_borrower_track_locked(track, publication, participant)

    async def _activate_borrower_track_locked(
        self,
        track: Any,
        publication: Any,
        participant: Any,
    ) -> None:
        if self._stopping or self._state in {
            AudioConsumerState.STOPPING,
            AudioConsumerState.STOPPED,
            AudioConsumerState.DEGRADED,
            AudioConsumerState.FAILED,
        }:
            return
        if not self.is_borrower_microphone(publication, participant):
            return

        track_sid = (
            getattr(publication, "sid", None)
            or getattr(track, "sid", None)
            or f"track-{uuid4().hex[:8]}"
        )
        if self._active_track_sid == track_sid and self._reader_task is not None:
            return

        if self._reader_task is not None:
            await self._teardown_active_stream(close_buffer=True)

        self._set_state(AudioConsumerState.SUBSCRIBING)
        self._active_track_sid = track_sid
        self._stream_finished = False
        self._stopped_notified = False
        self._frame_ready = asyncio.Event()

        # Preserve sequence continuity across track switches, reconnects, and recovery.
        if self._chunker is None or self._chunker.track_identity != track_sid:
            if self._chunker is not None and self._preserved_next_sequence > 0:
                self._force_first_frame_discontinuity = True
            self._chunker_sequence_offset = self._preserved_next_sequence
            self._chunker = PcmFrameChunker(
                call_id=self._call_id,
                room_name=self._room_name,
                participant_identity=participant.identity,
                track_identity=track_sid,
                sample_rate=self._settings.audio_sample_rate,
                channels=self._settings.audio_channels,
                frame_duration_ms=self._settings.audio_frame_duration_ms,
                upstream_gap_threshold_ms=self._settings.audio_upstream_gap_threshold_ms,
                use_native_resampler=True,
            )
        else:
            if self._preserved_next_sequence > 0:
                self._chunker.reset()
                self._force_first_frame_discontinuity = True

        self._buffer = BoundedTrackAudioBuffer(
            call_id=self._call_id,
            room_name=self._room_name,
            participant_identity=participant.identity,
            track_identity=track_sid,
            capacity=self._settings.audio_buffer_max_frames,
        )

        loop = self._loop or asyncio.get_running_loop()
        audio_stream = self._audio_stream_factory(
            track=track,
            loop=loop,
            capacity=self._settings.audio_sdk_queue_capacity,
            sample_rate=self._settings.audio_sample_rate,
            num_channels=self._settings.audio_channels,
            frame_size_ms=self._settings.audio_frame_duration_ms,
        )
        self._audio_stream = audio_stream

        await self._sink.on_stream_started(await self._buffer.get_metrics())
        self._drain_task = loop.create_task(self._drain_to_sink_loop())
        self._reader_task = loop.create_task(self._read_audio_stream_loop(audio_stream))

    async def _read_audio_stream_loop(self, audio_stream: AudioStreamLike) -> None:
        assert self._chunker is not None
        assert self._buffer is not None

        try:
            async for event in audio_stream:
                if self._stopping or self._state in {
                    AudioConsumerState.STOPPING,
                    AudioConsumerState.STOPPED,
                }:
                    break

                frame = getattr(event, "frame", event)
                received_utc = datetime.now(timezone.utc)
                received_mono_ns = time.monotonic_ns()
                raw_source_ts = getattr(event, "timestamp", None)
                source_timestamp = (
                    raw_source_ts
                    if isinstance(raw_source_ts, int)
                    and not isinstance(raw_source_ts, bool)
                    and raw_source_ts >= 0
                    else None
                )

                packets = self._chunker.ingest_frame(
                    frame,
                    received_at_utc=received_utc,
                    received_at_monotonic_ns=received_mono_ns,
                    source_timestamp=source_timestamp,
                )
                if not packets:
                    continue

                self._disarm_watchdog_locked()
                now_mono_ns = time.monotonic_ns()
                if self._first_frame_received_at is None:
                    self._first_frame_received_at = packets[0].received_at_utc
                    if self._started_monotonic_ns is not None:
                        self._time_to_first_frame_ms = round(
                            max(0, now_mono_ns - self._started_monotonic_ns) / 1_000_000.0,
                            3,
                        )
                if self._recovery_started_monotonic_ns is not None:
                    self._last_recovery_duration_ms = round(
                        max(0, now_mono_ns - self._recovery_started_monotonic_ns) / 1_000_000.0,
                        3,
                    )
                    self._recovery_started_monotonic_ns = None

                for packet in packets:
                    global_seq = self._chunker_sequence_offset + packet.sequence_number
                    force_disc = self._force_first_frame_discontinuity
                    self._force_first_frame_discontinuity = False
                    effective_disc = packet.discontinuity or force_disc
                    if (
                        global_seq != packet.sequence_number
                        or effective_disc != packet.discontinuity
                    ):
                        packet = packet.model_copy(
                            update={
                                "sequence_number": global_seq,
                                "estimated_stream_offset_ms": (
                                    global_seq * self._settings.audio_frame_duration_ms
                                ),
                                "discontinuity": effective_disc,
                            }
                        )
                    self._preserved_next_sequence = global_seq + 1
                    await self._buffer.push(packet)

                self._set_state(AudioConsumerState.STREAMING)
                self._frame_ready.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._set_state(
                AudioConsumerState.DEGRADED,
                error=f"AudioStream reader failed: {type(exc).__name__}",
                degraded_reason="stream_reader_failed",
            )
            if self._buffer is not None and not self._buffer.is_closed:
                await self._buffer.mark_status(
                    _map_buffer_status(self._state),
                    error=self._last_error,
                )
            logger.warning(
                "AudioStream loop failed call_id=%s track=%s (%s)",
                self._call_id,
                self._active_track_sid,
                type(exc).__name__,
            )
        finally:
            self._stream_finished = True
            self._frame_ready.set()

    async def _drain_to_sink_loop(self) -> None:
        assert self._buffer is not None
        try:
            while True:
                self._frame_ready.clear()
                drained_any = await self._drain_remaining()

                if self._stream_finished:
                    await self._drain_remaining()
                    break

                if not drained_any:
                    await self._frame_ready.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._set_state(
                AudioConsumerState.DEGRADED,
                error=f"Audio sink failed: {type(exc).__name__}",
                degraded_reason="sink_failed",
            )
            logger.warning(
                "Audio sink dispatch failed call_id=%s track=%s (%s)",
                self._call_id,
                self._active_track_sid,
                type(exc).__name__,
            )

    async def _drain_remaining(self) -> bool:
        if self._buffer is None:
            return False
        drained = False
        while True:
            packet = await self._buffer.pop_nowait()
            if packet is None:
                return drained
            drained = True
            latency_ms = max(
                0.0,
                (time.monotonic_ns() - packet.received_at_monotonic_ns) / 1_000_000.0,
            )
            self._latencies_ms.append(latency_ms)
            await self._sink.on_audio_frame(packet)

    async def _pre_stream_watchdog_loop(
        self,
        timeout_seconds: float,
        *,
        is_recovery: bool,
    ) -> None:
        """Transition cleanly to DEGRADED if borrower audio fails to arrive in time."""
        try:
            await asyncio.sleep(timeout_seconds)
        except asyncio.CancelledError:
            return

        should_start_probe = False
        async with self._lifecycle_lock:
            if self._stopping or self._state not in {
                AudioConsumerState.WAITING_FOR_BORROWER,
                AudioConsumerState.SUBSCRIBING,
            }:
                return

            if is_recovery:
                reason = "recovery_failed"
                err = "Late-borrower recovery timed out waiting for microphone frames"
            else:
                remote = getattr(self._room, "remote_participants", {}) or {}
                borrower_in_room = self._expected_borrower_identity in remote
                if not borrower_in_room:
                    with suppress(Exception):
                        presence = await self._presence_checker(
                            self._room_name,
                            self._expected_borrower_identity,
                        )
                        borrower_in_room = presence.in_room
                if borrower_in_room:
                    reason = "borrower_mic_timeout"
                    err = "Borrower joined room without streaming microphone audio before timeout"
                else:
                    reason = "borrower_join_timeout"
                    err = "Borrower did not join LiveKit room before timeout"

            if self._preserved_next_sequence > 0:
                self._force_first_frame_discontinuity = True

            await self._teardown_active_stream(
                close_buffer=True,
                terminal_status=AudioIngestionStatus.DEGRADED,
                error=err,
            )
            room = self._room
            self._room = None
            if room is not None:
                with suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(
                        room.disconnect(),
                        timeout=_STREAM_CLOSE_TIMEOUT_SECONDS,
                    )

            self._set_state(
                AudioConsumerState.DEGRADED,
                error=err,
                degraded_reason=reason,
            )
            logger.warning(
                "Consumer watchdog expired call_id=%s reason=%s recovery_attempts=%d",
                self._call_id,
                reason,
                self._recovery_attempts,
            )

            should_start_probe = (
                not is_recovery
                and reason in {"borrower_join_timeout", "borrower_mic_timeout"}
                and self._recovery_attempts < self._max_recovery_attempts
                and bool(self._recovery_probe_intervals_seconds)
            )
            if should_start_probe and self._loop is not None:
                self._cancel_task_nowait(self._recovery_watch_task)
                self._recovery_watch_task = self._loop.create_task(
                    self._recovery_watch_loop()
                )

    async def _recovery_watch_loop(self) -> None:
        """Bounded server-side fallback probe detecting late borrower mic publication."""
        for delay in self._recovery_probe_intervals_seconds:
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                return

            if (
                self._stopping
                or self._state != AudioConsumerState.DEGRADED
                or self._recovery_attempts >= self._max_recovery_attempts
            ):
                return

            recovered = await self.trigger_late_recovery(source="presence_probe")
            if recovered or self._recovery_attempts >= self._max_recovery_attempts:
                return

    async def trigger_late_recovery(self, *, source: str = "manual") -> bool:
        """Attempt bounded single-shot recovery from DEGRADED after server verification."""
        async with self._lifecycle_lock:
            if self._stopping or self._state != AudioConsumerState.DEGRADED:
                return False
            if self._degraded_reason not in {"borrower_join_timeout", "borrower_mic_timeout"}:
                return False
            if (
                self._recovery_in_flight
                or self._recovery_attempts >= self._max_recovery_attempts
            ):
                return False
            self._recovery_in_flight = True

        try:
            presence = await self._presence_checker(
                self._room_name,
                self._expected_borrower_identity,
            )
        except asyncio.CancelledError:
            async with self._lifecycle_lock:
                self._recovery_in_flight = False
            raise
        except Exception as exc:
            logger.warning(
                "Presence verification failed during recovery check call_id=%s source=%s (%s)",
                self._call_id,
                source,
                type(exc).__name__,
            )
            async with self._lifecycle_lock:
                self._recovery_in_flight = False
            return False

        if not (presence.in_room and presence.has_microphone_track):
            async with self._lifecycle_lock:
                self._recovery_in_flight = False
            return False

        async with self._lifecycle_lock:
            try:
                if (
                    self._stopping
                    or self._state != AudioConsumerState.DEGRADED
                    or self._recovery_attempts >= self._max_recovery_attempts
                ):
                    return False

                # Spend the single recovery attempt once LiveKit mic presence is verified.
                self._recovery_attempts += 1
                self._recovery_started_monotonic_ns = time.monotonic_ns()
                self._cancel_task_nowait(self._recovery_watch_task)
                self._recovery_watch_task = None

                self._rotate_consumer_identity()
                self._force_first_frame_discontinuity = True
                self._last_error = None
                self._degraded_reason = None
                self._set_state(AudioConsumerState.CONNECTING)

                try:
                    room = await self._connect_with_bounded_retries(
                        backoffs=self._connect_retry_backoffs,
                        max_retries=self._max_connect_retries,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._set_state(
                        AudioConsumerState.DEGRADED,
                        error=f"Late-borrower recovery connect failed: {type(exc).__name__}",
                        degraded_reason="recovery_failed",
                    )
                    return False

                self._room = room
                self._set_state(AudioConsumerState.WAITING_FOR_BORROWER)
                logger.info(
                    "Late-borrower recovery connected call_id=%s room=%s consumer=%s source=%s",
                    self._call_id,
                    self._room_name,
                    self._consumer_identity,
                    source,
                )

                await self._scan_existing_participants(room)
                if self._state in {
                    AudioConsumerState.WAITING_FOR_BORROWER,
                    AudioConsumerState.SUBSCRIBING,
                }:
                    self._arm_watchdog_locked(
                        self._recovery_track_wait_seconds,
                        is_recovery=True,
                    )
                return True
            finally:
                self._recovery_in_flight = False

    async def _handle_unexpected_disconnect(self, reason: Any = None) -> None:
        """Attempt bounded reconnect with fresh identity on unexpected mid-stream disconnect."""
        try:
            async with self._lifecycle_lock:
                if self._stopping or self._state in {
                    AudioConsumerState.STOPPING,
                    AudioConsumerState.STOPPED,
                    AudioConsumerState.DEGRADED,
                    AudioConsumerState.FAILED,
                }:
                    return

                self._disarm_watchdog_locked()
                if self._preserved_next_sequence > 0:
                    self._force_first_frame_discontinuity = True

                await self._teardown_active_stream(
                    close_buffer=True,
                    terminal_status=AudioIngestionStatus.RECONNECTING,
                    error=f"Room disconnected unexpectedly ({reason})",
                )
                old_room = self._room
                self._room = None
                if old_room is not None:
                    with suppress(asyncio.TimeoutError, Exception):
                        await asyncio.wait_for(
                            old_room.disconnect(),
                            timeout=_STREAM_CLOSE_TIMEOUT_SECONDS,
                        )

                if self._max_connect_retries <= 0:
                    self._set_state(
                        AudioConsumerState.DEGRADED,
                        error=f"Room disconnected unexpectedly ({reason})",
                        degraded_reason="reconnect_exhausted",
                    )
                    return

                self._set_state(
                    AudioConsumerState.CONNECTING,
                    error=f"Reconnecting after disconnect ({reason})",
                )

                reconnected_room: Any | None = None
                last_exc: Exception | None = None
                for attempt in range(self._max_connect_retries):
                    if self._stopping:
                        return
                    delay = (
                        self._reconnect_backoffs[
                            min(attempt, len(self._reconnect_backoffs) - 1)
                        ]
                        if self._reconnect_backoffs
                        else 0.0
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
                    if self._stopping:
                        return

                    self._reconnect_attempts_used += 1
                    self._rotate_consumer_identity()
                    try:
                        reconnected_room = await self._connect_with_bounded_retries(
                            backoffs=(),
                            max_retries=0,
                        )
                        break
                    except asyncio.CancelledError:
                        return
                    except Exception as exc:
                        last_exc = exc
                        logger.warning(
                            "Consumer reconnect %d/%d failed call_id=%s (%s)",
                            attempt + 1,
                            self._max_connect_retries,
                            self._call_id,
                            type(exc).__name__,
                        )

                if reconnected_room is None:
                    self._set_state(
                        AudioConsumerState.DEGRADED,
                        error=f"Reconnect retries exhausted ({type(last_exc).__name__ if last_exc else reason})",
                        degraded_reason="reconnect_exhausted",
                    )
                    return

                self._room = reconnected_room
                self._set_state(AudioConsumerState.WAITING_FOR_BORROWER)
                await self._scan_existing_participants(reconnected_room)
                if self._state in {
                    AudioConsumerState.WAITING_FOR_BORROWER,
                    AudioConsumerState.SUBSCRIBING,
                }:
                    self._arm_watchdog_locked(
                        self._recovery_track_wait_seconds,
                        is_recovery=False,
                    )
        except asyncio.CancelledError:
            return
        finally:
            self._reconnect_in_flight = False

    async def _handle_borrower_track_ended(self, track_sid: str | None) -> None:
        async with self._lifecycle_lock:
            if self._stopping or self._state in {
                AudioConsumerState.STOPPING,
                AudioConsumerState.STOPPED,
            }:
                return
            if track_sid is not None and self._active_track_sid not in {None, track_sid}:
                return
            await self._teardown_active_stream(close_buffer=True)
            if self._room is not None and self._state not in {
                AudioConsumerState.DEGRADED,
                AudioConsumerState.FAILED,
                AudioConsumerState.STOPPING,
                AudioConsumerState.STOPPED,
            }:
                self._set_state(AudioConsumerState.WAITING_FOR_BORROWER)

    async def _teardown_active_stream(
        self,
        *,
        close_buffer: bool,
        terminal_status: AudioIngestionStatus | None = None,
        error: str | None = None,
    ) -> None:
        reader_task = self._reader_task
        drain_task = self._drain_task
        audio_stream = self._audio_stream
        buffer = self._buffer

        self._reader_task = None
        self._drain_task = None
        self._audio_stream = None
        self._active_track_sid = None

        await self._await_task_cleanup(reader_task)

        if audio_stream is not None:
            with suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(
                    audio_stream.aclose(),
                    timeout=_STREAM_CLOSE_TIMEOUT_SECONDS,
                )

        self._stream_finished = True
        self._frame_ready.set()

        await self._await_task_cleanup(drain_task)

        if buffer is not None:
            if terminal_status is not None and not buffer.is_closed:
                await buffer.mark_status(terminal_status, error=error)
            if close_buffer:
                if not buffer.is_closed:
                    await buffer.clear(close=True)
                closed_metrics = await buffer.get_metrics()
                self._last_closed_metrics = closed_metrics
                if not self._stopped_notified:
                    self._stopped_notified = True
                    with suppress(Exception):
                        await self._sink.on_stream_stopped(closed_metrics)

    async def stop(self) -> None:
        """Stop stream reading, close buffers, and disconnect cleanly (never deletes room)."""
        self._stopping = True
        self._disarm_watchdog_locked()
        self._cancel_task_nowait(self._recovery_watch_task)
        self._cancel_task_nowait(self._reconnect_task)

        async with self._lifecycle_lock:
            if self._state == AudioConsumerState.STOPPED:
                return

            self._set_state(AudioConsumerState.STOPPING)

            await self._await_task_cleanup(self._watchdog_task)
            self._watchdog_task = None
            await self._await_task_cleanup(self._recovery_watch_task)
            self._recovery_watch_task = None
            await self._await_task_cleanup(self._reconnect_task)
            self._reconnect_task = None

            current_task = asyncio.current_task()
            pending = [
                task
                for task in list(self._pending_tasks)
                if task is not current_task
            ]
            for task in pending:
                self._cancel_task_nowait(task)
            for task in pending:
                await self._await_task_cleanup(task)

            await self._teardown_active_stream(close_buffer=True)

            room = self._room
            self._room = None
            if room is not None:
                with suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(
                        room.disconnect(),
                        timeout=_STREAM_CLOSE_TIMEOUT_SECONDS,
                    )

            self._set_state(AudioConsumerState.STOPPED)

    async def get_health_snapshot(self) -> StreamHealthMetrics | None:
        """Return metadata-only buffer health snapshot if a stream was initialized."""
        if self._buffer is None:
            return self._last_closed_metrics
        return await self._buffer.get_metrics()

    async def get_call_health(self) -> CallAudioHealthResponse:
        """Return metadata-only call-level audio ingestion health (no raw PCM)."""
        stream_metrics = await self.get_health_snapshot()
        streams = [stream_metrics] if stream_metrics is not None else []
        upstream_gaps = self._chunker.upstream_timing_gaps if self._chunker is not None else 0

        latency_avg: float | None = None
        latency_p95: float | None = None
        if self._latencies_ms:
            ordered = sorted(self._latencies_ms)
            latency_avg = round(sum(ordered) / len(ordered), 3)
            p95_idx = min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))
            latency_p95 = round(ordered[p95_idx], 3)

        return CallAudioHealthResponse(
            call_id=self._call_id,
            room_name=self._room_name,
            expected_borrower_identity=self._expected_borrower_identity,
            consumer_identity=self._consumer_identity,
            consumer_state=self._state.value,
            ingestion_status=_map_buffer_status(self._state),
            degraded_reason=self._degraded_reason,
            last_error=self._last_error,
            recovery_attempts=self._recovery_attempts,
            reconnect_attempts=self._reconnect_attempts_used,
            recovery_in_flight=self._recovery_in_flight,
            active_track_sid=self._active_track_sid,
            frames_received=stream_metrics.frames_received if stream_metrics else 0,
            frames_dropped=stream_metrics.frames_dropped if stream_metrics else 0,
            current_queue_depth=stream_metrics.current_queue_depth if stream_metrics else 0,
            peak_queue_depth=stream_metrics.peak_queue_depth if stream_metrics else 0,
            sdk_queue_capacity=self._settings.audio_sdk_queue_capacity,
            app_queue_capacity=self._settings.audio_buffer_max_frames,
            discontinuity_count=stream_metrics.discontinuity_count if stream_metrics else 0,
            upstream_timing_gaps=upstream_gaps,
            last_frame_received_at=stream_metrics.last_frame_received_at if stream_metrics else None,
            first_frame_received_at=self._first_frame_received_at,
            time_to_first_frame_ms=self._time_to_first_frame_ms,
            last_recovery_duration_ms=self._last_recovery_duration_ms,
            ingestion_latency_ms_avg=latency_avg,
            ingestion_latency_ms_p95=latency_p95,
            streams=streams,
        )


def verify_native_ffi() -> dict[str, Any]:
    """Initialize native LiveKit FFI, Room, and AudioResampler for runtime checks."""
    from livekit.rtc._ffi_client import FfiClient

    client = FfiClient.instance
    room = rtc.Room()
    resampler = rtc.AudioResampler(
        16000,
        16000,
        num_channels=1,
    )
    settings = get_settings()
    return {
        "ffi_initialized": client is not None,
        "room_created": room is not None,
        "resampler_created": resampler is not None,
        "livekit_url": settings.livekit_url,
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Nirikshan Phase 2 LiveKit audio consumer runtime entrypoint."
    )
    parser.add_argument(
        "--check-ffi",
        action="store_true",
        help="Initialize native LiveKit FFI and exit cleanly.",
    )
    args = parser.parse_args(argv)
    if args.check_ffi:
        info = verify_native_ffi()
        print(
            f"LIVEKIT_CONSUMER_RUNTIME_OK livekit_url={info['livekit_url']} "
            f"ffi={info['ffi_initialized']}"
        )
        return 0
    info = verify_native_ffi()
    logger.info(
        "Audio consumer runtime ready livekit_url=%s ffi=%s",
        info["livekit_url"],
        info["ffi_initialized"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(_main())
