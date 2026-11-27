"""Bounded per-track asynchronous audio buffer with drop-oldest overflow policy."""

import asyncio
from datetime import datetime

from app.schemas.audio import (
    AudioFramePacket,
    AudioIngestionStatus,
    StreamHealthMetrics,
)

DEFAULT_AUDIO_BUFFER_CAPACITY = 25


class BoundedTrackAudioBuffer:
    """Async-safe, fixed-capacity per-track queue preserving ingestion sequence numbers.

    Counter semantics:
    - ``frames_received``: total validated frames successfully enqueued.
    - ``frames_dropped``: total frames discarded while the buffer remains active
      (one per drop-oldest eviction when full, plus all frames purged by
      ``clear(close=False)``). Terminal ``clear(close=True)`` closes the stream
      rather than counting mid-stream drops.
    - ``discontinuity_count``: total discontinuity events recorded (one per
      drop-oldest eviction, one per non-empty ``clear(close=False)`` purge when
      no prior unpopped gap is pending, and one per pushed packet with
      ``discontinuity=True``).
    """

    def __init__(
        self,
        *,
        call_id: str,
        room_name: str,
        participant_identity: str,
        track_identity: str,
        capacity: int = DEFAULT_AUDIO_BUFFER_CAPACITY,
    ) -> None:
        for label, value in (
            ("call_id", call_id),
            ("room_name", room_name),
            ("participant_identity", participant_identity),
            ("track_identity", track_identity),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{label} must be a non-empty string")

        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity <= 0:
            raise ValueError("Buffer capacity must be a positive integer")

        self._call_id = call_id.strip()
        self._room_name = room_name.strip()
        self._participant_identity = participant_identity.strip()
        self._track_identity = track_identity.strip()
        self._capacity = capacity

        self._queue: asyncio.Queue[AudioFramePacket] = asyncio.Queue(maxsize=capacity)
        self._lock = asyncio.Lock()
        self._closed = False
        self._gap_before_next_pop = False

        self._status = AudioIngestionStatus.INITIALIZING
        self._frames_received = 0
        self._frames_dropped = 0
        self._peak_queue_depth = 0
        self._discontinuity_count = 0
        self._last_frame_received_at: datetime | None = None
        self._last_error: str | None = None

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _validate_frame_ownership(self, frame: AudioFramePacket) -> None:
        if (
            frame.call_id != self._call_id
            or frame.room_name != self._room_name
            or frame.participant_identity != self._participant_identity
            or frame.track_identity != self._track_identity
        ):
            raise ValueError(
                "AudioFramePacket identifiers do not match this track buffer"
            )

    async def push(self, frame: AudioFramePacket) -> bool:
        """Enqueue a validated frame using non-blocking drop-oldest overflow semantics.

        Returns True if an older frame had to be evicted to make room.
        """
        self._validate_frame_ownership(frame)

        async with self._lock:
            if self._closed:
                raise RuntimeError("Cannot push frame into a closed audio buffer")

            dropped_oldest = False
            if self._queue.full():
                try:
                    self._queue.get_nowait()
                    self._frames_dropped += 1
                    self._discontinuity_count += 1
                    self._gap_before_next_pop = True
                    dropped_oldest = True
                except asyncio.QueueEmpty:
                    pass

            if frame.discontinuity:
                self._discontinuity_count += 1

            # Preserve the frame's original ingestion sequence_number (never renumber).
            self._queue.put_nowait(frame)
            self._frames_received += 1
            self._last_frame_received_at = frame.received_at_utc
            self._status = AudioIngestionStatus.STREAMING

            depth = self._queue.qsize()
            if depth > self._peak_queue_depth:
                self._peak_queue_depth = depth

            return dropped_oldest

    async def pop_nowait(self) -> AudioFramePacket | None:
        """Pop the next buffered frame without blocking, returning None if empty."""
        async with self._lock:
            if self._queue.empty():
                return None

            frame = self._queue.get_nowait()
            if self._gap_before_next_pop:
                self._gap_before_next_pop = False
                if not frame.discontinuity:
                    frame = frame.model_copy(update={"discontinuity": True})
            return frame

    async def drain(self) -> list[AudioFramePacket]:
        """Drain all currently buffered frames in FIFO order without blocking."""
        drained: list[AudioFramePacket] = []
        async with self._lock:
            while not self._queue.empty():
                frame = self._queue.get_nowait()
                if self._gap_before_next_pop:
                    self._gap_before_next_pop = False
                    if not frame.discontinuity:
                        frame = frame.model_copy(update={"discontinuity": True})
                drained.append(frame)
        return drained

    async def mark_status(
        self,
        status: AudioIngestionStatus,
        *,
        error: str | None = None,
    ) -> None:
        """Update ingestion status and optional sanitized error while buffer is open."""
        async with self._lock:
            if self._closed:
                return
            self._status = status
            if error is not None:
                self._last_error = error[:256]

    async def clear(self, *, close: bool = True) -> int:
        """Deterministically purge all buffered audio frames and optionally close.

        When ``close=False`` and queued frames are discarded, every discarded frame
        is counted in ``frames_dropped``, a single discontinuity event is recorded
        (unless a gap is already pending before the next pop), and the next
        subsequently popped frame is marked ``discontinuity=True``.
        """
        cleared = 0
        async with self._lock:
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                    cleared += 1
                except asyncio.QueueEmpty:
                    break
            if close:
                self._gap_before_next_pop = False
                self._closed = True
                self._status = AudioIngestionStatus.STOPPED
            elif cleared > 0:
                self._frames_dropped += cleared
                if not self._gap_before_next_pop:
                    self._discontinuity_count += 1
                    self._gap_before_next_pop = True
        return cleared

    async def get_metrics(self) -> StreamHealthMetrics:
        """Return a metadata-only health snapshot (never contains audio payload bytes)."""
        async with self._lock:
            return StreamHealthMetrics(
                call_id=self._call_id,
                room_name=self._room_name,
                participant_identity=self._participant_identity,
                track_identity=self._track_identity,
                ingestion_status=self._status,
                frames_received=self._frames_received,
                frames_dropped=self._frames_dropped,
                current_queue_depth=self._queue.qsize(),
                peak_queue_depth=self._peak_queue_depth,
                discontinuity_count=self._discontinuity_count,
                last_frame_received_at=self._last_frame_received_at,
                last_error=self._last_error,
            )
