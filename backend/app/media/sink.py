"""Abstract sink interface for downstream audio consumers (e.g., Phase 3 inference)."""

from typing import Protocol, runtime_checkable

from app.schemas.audio import AudioFramePacket, StreamHealthMetrics


@runtime_checkable
class AudioFrameSink(Protocol):
    """Decoupled consumer boundary receiving validated in-memory audio packets."""

    async def on_stream_started(self, metrics: StreamHealthMetrics) -> None:
        """Called when a track ingestion stream begins."""
        ...

    async def on_audio_frame(self, frame: AudioFramePacket) -> None:
        """Consume a single validated 20 ms AudioFramePacket."""
        ...

    async def on_stream_stopped(self, metrics: StreamHealthMetrics) -> None:
        """Called when a track ingestion stream stops or closes."""
        ...


class NoopAudioFrameSink:
    """Lightweight Phase 2 sink that validates interface dispatch without storing audio."""

    def __init__(self) -> None:
        self.started_tracks: set[str] = set()
        self.stopped_tracks: set[str] = set()
        self.frames_seen: int = 0

    async def on_stream_started(self, metrics: StreamHealthMetrics) -> None:
        self.started_tracks.add(metrics.track_identity)

    async def on_audio_frame(self, frame: AudioFramePacket) -> None:
        self.frames_seen += 1

    async def on_stream_stopped(self, metrics: StreamHealthMetrics) -> None:
        self.stopped_tracks.add(metrics.track_identity)
