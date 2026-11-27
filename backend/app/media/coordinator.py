"""Per-call audio ingestion coordinator managing consumer lifecycle and health telemetry."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timezone
from typing import Any

from app.config import Settings
from app.core.logging import get_logger
from app.media.audio_consumer import (
    AudioConsumerState,
    LiveKitAudioConsumer,
)
from app.media.sink import AudioFrameSink
from app.orchestrator.session_manager import CallEventHub
from app.schemas.audio import AudioIngestionStatus, CallAudioHealthResponse
from app.schemas.calls import CallEventMessage
from app.services.token_service import TokenService

logger = get_logger(__name__)

_SHUTDOWN_TIMEOUT_SECONDS = 3.0


ConsumerFactory = Callable[..., LiveKitAudioConsumer]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class _ManagedCallAudio:
    """Tracks one call's consumer instance, start task, and last frozen health snapshot."""

    def __init__(
        self,
        *,
        call_id: str,
        room_name: str,
        expected_borrower_identity: str,
        consumer: LiveKitAudioConsumer | None,
        initial_snapshot: CallAudioHealthResponse,
    ) -> None:
        self.call_id = call_id
        self.room_name = room_name
        self.expected_borrower_identity = expected_borrower_identity
        self.consumer = consumer
        self.attach_task: asyncio.Task[None] | None = None
        self.detaching = False
        self.detached = False
        self.final_snapshot: CallAudioHealthResponse = initial_snapshot
        self.lock = asyncio.Lock()


class AudioIngestionCoordinator:
    """Coordinates isolated per-call LiveKit audio consumers across the FastAPI lifespan."""

    def __init__(
        self,
        *,
        settings: Settings,
        token_service: TokenService,
        event_hub: CallEventHub | None = None,
        consumer_factory: ConsumerFactory | None = None,
    ) -> None:
        self._settings = settings
        self._tokens = token_service
        self._hub = event_hub
        self._consumer_factory = consumer_factory
        self._entries: dict[str, _ManagedCallAudio] = {}
        self._registry_lock = asyncio.Lock()

    async def _emit_audio_event(
        self,
        call_id: str,
        event_name: str,
        data: dict[str, Any],
    ) -> None:
        if self._hub is None:
            return
        message = CallEventMessage(
            event=event_name,
            call_id=call_id,
            timestamp=_utc_now_iso(),
            data=data,
        )
        with suppress(Exception):
            await self._hub.broadcast(message)

    def _build_consumer(
        self,
        *,
        call_id: str,
        room_name: str,
        expected_borrower_identity: str,
        sink: AudioFrameSink | None,
    ) -> LiveKitAudioConsumer:
        async def _on_state_change(
            cid: str,
            consumer_state: AudioConsumerState,
            ingestion_status: AudioIngestionStatus,
            degraded_reason: str | None,
            last_error: str | None,
        ) -> None:
            await self._emit_audio_event(
                cid,
                "audio.state_changed",
                {
                    "consumer_state": consumer_state.value,
                    "ingestion_status": ingestion_status.value,
                    "degraded_reason": degraded_reason,
                    "last_error": last_error,
                },
            )

        if self._consumer_factory is not None:
            return self._consumer_factory(
                call_id=call_id,
                room_name=room_name,
                expected_borrower_identity=expected_borrower_identity,
                settings=self._settings,
                token_service=self._tokens,
                sink=sink,
                on_state_change=_on_state_change,
            )

        return LiveKitAudioConsumer(
            call_id=call_id,
            room_name=room_name,
            expected_borrower_identity=expected_borrower_identity,
            settings=self._settings,
            token_service=self._tokens,
            sink=sink,
            on_state_change=_on_state_change,
        )

    async def attach_call(
        self,
        *,
        call_id: str,
        room_name: str,
        expected_borrower_identity: str,
        sink: AudioFrameSink | None = None,
        await_start: bool = False,
    ) -> CallAudioHealthResponse:
        """Register and start a single non-duplicate audio consumer for an active call."""
        async with self._registry_lock:
            existing = self._entries.get(call_id)
            if existing is not None and not existing.detached:
                if (
                    existing.room_name != room_name
                    or existing.expected_borrower_identity != expected_borrower_identity
                ):
                    raise ValueError(
                        f"Call '{call_id}' already attached with mismatched room or borrower"
                    )
                if existing.consumer is not None:
                    return await existing.consumer.get_call_health()
                return existing.final_snapshot

            if not self._settings.enable_audio_ingestion:
                disabled_snapshot = CallAudioHealthResponse(
                    call_id=call_id,
                    room_name=room_name,
                    expected_borrower_identity=expected_borrower_identity,
                    consumer_state="STOPPED",
                    ingestion_status=AudioIngestionStatus.STOPPED,
                    degraded_reason="audio_ingestion_disabled",
                    sdk_queue_capacity=self._settings.audio_sdk_queue_capacity,
                    app_queue_capacity=self._settings.audio_buffer_max_frames,
                )
                self._entries[call_id] = _ManagedCallAudio(
                    call_id=call_id,
                    room_name=room_name,
                    expected_borrower_identity=expected_borrower_identity,
                    consumer=None,
                    initial_snapshot=disabled_snapshot,
                )
                return disabled_snapshot

            consumer = self._build_consumer(
                call_id=call_id,
                room_name=room_name,
                expected_borrower_identity=expected_borrower_identity,
                sink=sink,
            )
            initial_snapshot = CallAudioHealthResponse(
                call_id=call_id,
                room_name=room_name,
                expected_borrower_identity=expected_borrower_identity,
                consumer_identity=consumer.consumer_identity,
                consumer_state="CONNECTING",
                ingestion_status=AudioIngestionStatus.INITIALIZING,
                sdk_queue_capacity=self._settings.audio_sdk_queue_capacity,
                app_queue_capacity=self._settings.audio_buffer_max_frames,
            )
            entry = _ManagedCallAudio(
                call_id=call_id,
                room_name=room_name,
                expected_borrower_identity=expected_borrower_identity,
                consumer=consumer,
                initial_snapshot=initial_snapshot,
            )
            self._entries[call_id] = entry

            async def _run_start() -> None:
                try:
                    await consumer.start()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # Non-fatal to Phase 1 call: consumer state becomes FAILED/DEGRADED cleanly.
                    logger.warning(
                        "Non-fatal audio consumer attach failure call_id=%s (%s)",
                        call_id,
                        type(exc).__name__,
                    )
                    if not entry.detaching and not entry.detached:
                        snap = await consumer.get_call_health()
                        entry.final_snapshot = snap
                        await self._emit_audio_event(
                            call_id,
                            "audio.state_changed",
                            {
                                "consumer_state": snap.consumer_state,
                                "ingestion_status": snap.ingestion_status.value,
                                "degraded_reason": snap.degraded_reason or "consumer_start_failed",
                                "last_error": snap.last_error or type(exc).__name__,
                            },
                        )

            entry.attach_task = asyncio.create_task(_run_start())

        if await_start and entry.attach_task is not None:
            with suppress(asyncio.CancelledError):
                await entry.attach_task
            if entry.consumer is not None:
                return await entry.consumer.get_call_health()
        return initial_snapshot

    async def wait_for_attach(self, call_id: str) -> None:
        """Await any pending background consumer startup task (test helper)."""
        async with self._registry_lock:
            entry = self._entries.get(call_id)
        if entry is not None and entry.attach_task is not None:
            with suppress(asyncio.CancelledError):
                await entry.attach_task

    async def notify_borrower_signal(
        self,
        *,
        call_id: str,
        participant_identity: str,
        event_name: str,
    ) -> bool:
        """Notify coordinator of an authenticated borrower join/audio event for recovery."""
        async with self._registry_lock:
            entry = self._entries.get(call_id)
        if entry is None or entry.detaching or entry.detached or entry.consumer is None:
            return False
        if participant_identity != entry.expected_borrower_identity:
            return False
        return await entry.consumer.trigger_late_recovery(source=event_name)

    async def detach_call(
        self,
        call_id: str,
        *,
        reason: str | None = None,
    ) -> CallAudioHealthResponse | None:
        """Cancel pending startup, stop the call consumer cleanly, and retain final health."""
        async with self._registry_lock:
            entry = self._entries.get(call_id)
        if entry is None:
            return None

        async with entry.lock:
            if entry.detached:
                return entry.final_snapshot
            entry.detaching = True

            if entry.attach_task is not None and not entry.attach_task.done():
                entry.attach_task.cancel()
                with suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(
                        entry.attach_task,
                        timeout=_SHUTDOWN_TIMEOUT_SECONDS,
                    )

            if entry.consumer is not None:
                with suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(
                        entry.consumer.stop(),
                        timeout=_SHUTDOWN_TIMEOUT_SECONDS,
                    )
                entry.final_snapshot = await entry.consumer.get_call_health()
            elif reason and entry.final_snapshot.degraded_reason is None:
                entry.final_snapshot = entry.final_snapshot.model_copy(
                    update={"degraded_reason": reason}
                )

            entry.detached = True
            return entry.final_snapshot

    async def get_audio_health(self, call_id: str) -> CallAudioHealthResponse | None:
        """Return metadata-only audio ingestion health for an active or completed call."""
        async with self._registry_lock:
            entry = self._entries.get(call_id)
        if entry is None:
            return None
        if entry.consumer is not None and not entry.detached:
            return await entry.consumer.get_call_health()
        return entry.final_snapshot

    async def shutdown_all(self) -> None:
        """Detach and clean up all active call consumers during backend shutdown."""
        async with self._registry_lock:
            call_ids = [
                cid for cid, entry in self._entries.items() if not entry.detached
            ]
        if not call_ids:
            return
        await asyncio.gather(
            *(self.detach_call(cid, reason="backend_shutdown") for cid in call_ids),
            return_exceptions=True,
        )
