"""Phase 2 media ingestion package (audio contracts, buffers, and consumer interfaces)."""

from app.media.audio_buffer import (
    DEFAULT_AUDIO_BUFFER_CAPACITY,
    BoundedTrackAudioBuffer,
)
from app.media.audio_consumer import (
    AudioConsumerState,
    BorrowerPresenceStatus,
    LiveKitAudioConsumer,
    fetch_borrower_mic_presence,
    is_authorized_borrower_participant,
    is_borrower_microphone_publication,
)
from app.media.coordinator import AudioIngestionCoordinator
from app.media.frame_chunker import (
    DEFAULT_UPSTREAM_GAP_THRESHOLD_MS,
    PcmFrameChunker,
)
from app.media.sink import AudioFrameSink, NoopAudioFrameSink

__all__ = [
    "AudioConsumerState",
    "AudioFrameSink",
    "AudioIngestionCoordinator",
    "BorrowerPresenceStatus",
    "BoundedTrackAudioBuffer",
    "DEFAULT_AUDIO_BUFFER_CAPACITY",
    "DEFAULT_UPSTREAM_GAP_THRESHOLD_MS",
    "LiveKitAudioConsumer",
    "NoopAudioFrameSink",
    "PcmFrameChunker",
    "fetch_borrower_mic_presence",
    "is_authorized_borrower_participant",
    "is_borrower_microphone_publication",
]
