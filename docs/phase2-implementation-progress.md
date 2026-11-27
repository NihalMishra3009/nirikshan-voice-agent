# Phase 2 Implementation Progress

## Milestone 1 — Audio Ingestion Foundation and Frame Contract
**Status:** APPROVED AND CLOSED (verified with 58 synthetic PCM unit tests + 17 Phase 0/1 regression tests)

### Implemented Modules
- [`backend/app/schemas/audio.py`](../backend/app/schemas/audio.py):
  - `AudioIngestionStatus` enum (`INITIALIZING`, `STREAMING`, `RECONNECTING`, `DEGRADED`, `STOPPED`).
  - `AudioFramePacket` frozen Pydantic v2 model with strict pre-coercion validation (`16000` Hz, `1` channel mono, `"pcm_s16le"`, `20` ms duration, `320` samples/channel, exact `640`-byte `bytes` payload, non-negative `sequence_number` / `received_at_monotonic_ns` / `estimated_stream_offset_ms`, tz-aware `received_at_utc`, optional `source_timestamp`, `discontinuity` flag, non-empty stripped identifiers).
  - Privacy guards: `payload` marked `repr=False`, plus `model_dump_metadata()` excluding raw PCM bytes.
  - `StreamHealthMetrics` metadata-only snapshot schema (never contains raw audio payloads).
- [`backend/app/media/audio_buffer.py`](../backend/app/media/audio_buffer.py):
  - `BoundedTrackAudioBuffer` backed by `asyncio.Queue(maxsize=capacity)` (`DEFAULT_AUDIO_BUFFER_CAPACITY = 25` frames = `500 ms` app queue) and `asyncio.Lock`.
  - Non-blocking `push()` with drop-oldest overflow eviction, unrenumbered `sequence_number` preservation, `discontinuity=True` flagging on post-eviction surviving frames, `peak_queue_depth` tracking, per-track ownership validation, and deterministic `clear(close=True)` teardown.
- [`backend/app/media/sink.py`](../backend/app/media/sink.py):
  - `AudioFrameSink` runtime-checkable `Protocol` (`on_stream_started`, `on_audio_frame`, `on_stream_stopped`) and lightweight `NoopAudioFrameSink`.
- [`backend/app/media/__init__.py`](../backend/app/media/__init__.py):
  - Package exports for Milestone 1 media abstractions.
- [`backend/tests/test_audio_foundation.py`](../backend/tests/test_audio_foundation.py):
  - 58 parameterized and behavioral unit tests covering all Milestone 1 validation (strict `discontinuity` bool, `frozen=True`, naive datetime rejection, binary PCM `model_dump`/`model_dump_json` exclusion), buffer capacity, drop-oldest, sequence preservation, `clear(close=False)` bookkeeping, terminal `mark_status` guard, idempotent `clear(close=True)`, concurrent async producer/consumer safety, track isolation across all 4 identifiers, `AudioFrameSink` dispatch, and `StreamHealthMetrics` payload exclusion using synthetic PCM fixtures only.

### Design Decisions
- Kept `AudioFramePacket` and `StreamHealthMetrics` in `backend/app/schemas/audio.py` to match existing `backend/app/schemas/{health,calls}.py` conventions, while placing runtime buffer and sink abstractions under `backend/app/media/`.
- Applied `mode="before"` strict validators on numeric, `discontinuity` bool, and `bytes` fields so coerced inputs (such as `"16000"`, `1`, `bytearray`) are rejected rather than silently repaired.
- Set `payload: bytes = Field(..., repr=False, exclude=True)` so `repr()`, `model_dump()`, `model_dump_json()`, and `model_dump_metadata()` never expose or fail on raw binary PCM.
- Preserved original ingestion `sequence_number`s through drop-oldest eviction and marked the next popped frame `discontinuity=True` via `model_copy(update={"discontinuity": True})` without mutating frozen packets.
- Documented and implemented `clear(close=False)` drop/discontinuity bookkeeping and terminal `_closed` protection in `mark_status()`.

### Files Created
- `backend/app/schemas/audio.py`
- `backend/app/media/__init__.py`
- `backend/app/media/audio_buffer.py`
- `backend/app/media/sink.py`
- `backend/tests/test_audio_foundation.py`
- `docs/phase2-implementation-progress.md`

### Files Modified
- None (no existing Phase 1 source, configuration, Docker, or frontend files were modified).

### Commands Executed & Test Results
- `.\backend\.venv\Scripts\python.exe -m pip show livekit livekit-api numpy aiofiles` -> `livekit==1.3.0`, `livekit-api==1.2.3`, `numpy==2.4.6`, `aiofiles==25.1.0`
- `.\backend\.venv\Scripts\python.exe -m pip check` -> `No broken requirements found.`
- `.\backend\.venv\Scripts\python.exe -c "from livekit import api, rtc; print('RTC_OK:', rtc.Room, rtc.AudioStream, rtc.AudioResampler)"` -> exit code `0`
- `.\.venv\Scripts\python.exe -m pytest -v` (in `backend/`) -> **75 passed, 0 failed, 0 skipped** in `1.87s` (`PYTEST_EXIT=0`; 58 Milestone 1 tests + 17 Phase 0/1 regression tests)

### Known Limitations
- Milestone 1 tests use synthetic `struct.pack` PCM fixtures only; live LiveKit server-side `rtc.Room` / `AudioStream` microphone ingestion belongs to Milestone 2.
- No audio is written to disk, sent over FastAPI WebSockets, or processed by ML models.

### Remaining Work (Milestone 2B–2D & Phase 3 — Not Started)
- LiveKit FFI verification in an approved Linux Docker or WSL2 environment (`FfiClient.instance`, `rtc.Room.connect()`, `rtc.AudioStream`).
- `LiveKitCallConsumer` (`media/livekit_consumer.py`) and `AudioIngestionCoordinator` (`media/coordinator.py`).
- `CallManager` + FastAPI `lifespan` integration and `GET /api/v1/calls/{call_id}/audio-health`.

---

## Milestone 2A — Config, Subscribe-Only Token Grants, and `PcmFrameChunker`
**Status:** APPROVED AND CLOSED (audit passed with conditions; Milestone 2B–2D and Phase 3 not started)

### Implemented Modules
- [`backend/app/config.py`](../backend/app/config.py):
  - Added Phase 2 audio configuration (`enable_audio_ingestion=True`, `audio_sample_rate=16000`, `audio_channels=1`, `audio_frame_duration_ms=20`, `audio_sdk_queue_capacity=25`, `audio_buffer_max_frames=25`, `audio_upstream_gap_threshold_ms=45`, `audio_consumer_max_reconnects=3`) with numeric constraints and computed properties (`audio_samples_per_frame=320`, `audio_bytes_per_frame=640`, `audio_nominal_buffer_ms=1000`).
- [`backend/app/services/token_service.py`](../backend/app/services/token_service.py):
  - Added `TokenService.create_audio_consumer_token()` issuing HS256 JWTs scoped to one room with explicit least-privilege `VideoGrants` (`room_join=True`, `can_subscribe=True`, `can_publish=False`, `can_publish_sources=[]`, `can_publish_data=False`, `room_create=False`, `room_list=False`, `room_admin=False`, `room_record=False`, `hidden=True`) and segregation rejecting `caller-`/`test-` prefixes.
- [`backend/app/media/frame_chunker.py`](../backend/app/media/frame_chunker.py) and [`backend/app/media/__init__.py`](../backend/app/media/__init__.py):
  - Implemented `convert_pcm_to_s16le_array()`, overflow-safe `downmix_to_mono_s16le()`, `resample_mono_s16le()` fallback guard, and per-track `PcmFrameChunker` enforcing strict `640`-byte (`20 ms` / `320`-sample) `16000 Hz` mono `pcm_s16le` `AudioFramePacket` framing, monotonic ingestion `sequence_number` assignment preserved across `reset()`/`mark_discontinuity()`, upstream arrival timing-gap detection (`> 45 ms`) with orphan-tail discard, separated `received_at_utc` / `received_at_monotonic_ns` / `estimated_stream_offset_ms` / `source_timestamp` semantics, and native `rtc.AudioResampler` `ImportError`/`OSError` fallback resilience.
- [`backend/tests/test_milestone_2a.py`](../backend/tests/test_milestone_2a.py):
  - Added 13 unit and integration tests covering Settings defaults/overrides/rejections, consumer JWT grants and validation, explicit `<i2` endian conversion and bad-format rejection, overflow-safe stereo downmixing, sub/super-20 ms accumulation, `> 45 ms` gap detection, `reset()`, `48 kHz -> 16 kHz` resampling guards, `[WinError 4551]` fallback caching, per-track isolation, and full `Settings -> TokenService -> rtc.AudioFrame -> PcmFrameChunker -> BoundedTrackAudioBuffer -> AudioFrameSink` integration.

### Verification Results (At Closure)
- `.\.venv\Scripts\python.exe -m pytest -v` (in `backend/`) -> **`88 passed, 0 failed, 0 skipped`** in `1.45s` (`PYTEST_EXIT=0`; 58 Milestone 1 + 17 Phase 0/1 + 13 Milestone 2A).
- `.\.venv\Scripts\python.exe -m pip check` -> **`No broken requirements found.`** (`PIP_CHECK_EXIT=0`).

### Accepted Conditions & Recorded Limitations
1. **NumPy Resampling Fallback Quality:** `resample_mono_s16le()` uses linear interpolation without an anti-aliasing low-pass filter (`12 kHz -> 4 kHz` measured aliasing at `48 kHz -> 16 kHz`) and must **not** be treated as production-grade downsampling; native filtered LiveKit resampling (`rtc.AudioStream` / `rtc.AudioResampler`) is preferred.
2. **Windows Native LiveKit FFI Blocker:** Unsigned `livekit_ffi.dll` (`livekit==1.3.0`) is blocked on the bare Windows host by Windows Smart App Control (`[WinError 4551]`, `VerifiedAndReputablePolicyState = 1`). Windows security controls must **not** be disabled.
3. **Mandatory Pre-2B Prerequisite:** Live native LiveKit FFI execution (`FfiClient.instance`, `rtc.Room.connect()`, `rtc.AudioStream`) must be verified inside an approved Linux Docker or WSL2 environment before **Milestone 2B** implementation begins.
4. **Non-Blocking Improvements Deferred:** Explicit non-native endian `memoryview.format` (e.g., `">h"`) handling and an external stateful resampler `flush()` helper are recorded as optional future enhancements.

---

## Milestones 2B, 2C, and 2D — LiveKit Consumer, Coordinator, Health API & Browser UI
**Status:** COMPLETE & AUDITED (see [`docs/phase2-final-audit.md`](./phase2-final-audit.md); Phase 3 not started)

### Implemented Modules
- **Milestone 2B (`backend/app/media/audio_consumer.py`, `backend/Dockerfile.consumer`, `infrastructure/docker-compose.yml`):** Dedicated Linux Docker FFI consumer, hidden subscribe-only room connection, borrower microphone filtering, `rtc.AudioStream.from_track()` 16 kHz mono PCM S16LE ingestion into `PcmFrameChunker` -> `BoundedTrackAudioBuffer` -> `AudioFrameSink`, 30 s borrower-join watchdog, bounded single-shot late-borrower recovery (`max_recovery_attempts=1`, `fetch_borrower_mic_presence()` + `_recovery_watch_loop()`), reconnect loop, and ordered idempotent teardown.
- **Milestone 2C (`backend/app/media/coordinator.py`, `backend/app/orchestrator/call_manager.py`, `backend/app/api/routes/calls.py`, `backend/app/api/dependencies.py`, `backend/app/main.py`, `backend/app/config.py`, `backend/app/schemas/audio.py`, `backend/tests/test_milestone_2c.py`):** Per-call `AudioIngestionCoordinator`, `CallAudioHealthResponse` + `GET /api/v1/calls/{call_id}/audio-health`, `CallManager` + `lifespan` integration (`detach_call` before `delete_room`, `shutdown_all()`), split `livekit_url`/`livekit_public_url`, authenticated `call.audio.published` WS handling (403 spoofing rejection), WS `"audio.state_changed"` emission, and `backend` Docker Compose service.
- **Milestone 2D (`frontend/src/types/calls.ts`, `frontend/src/services/calls.ts`, `frontend/src/hooks/useLiveKit.ts`, `frontend/src/hooks/useCallSession.ts`, `frontend/src/components/call/CallStatus.tsx`, `frontend/src/components/call/CallPanel.tsx`, `frontend/src/components/call/__tests__/CallPanel.test.tsx`):** Backend Audio Ingestion health panel (`consumer_state`, `MUTED (STREAMING)`, frame/drop/discontinuity/queue counters, degraded error display, WS connection state), `call.audio.published` event emission, 2000 ms health polling, WS state sync, and sequential call session reset.

### Final Verification Summary
- Host backend (`backend\.venv\Scripts\python.exe -m pytest backend/tests -v`): **`106 passed, 1 warning`** (`HOST_PYTEST_EXIT=0`), `pip check` clean.
- Linux Docker backend (`docker compose --env-file .env -f infrastructure/docker-compose.yml --profile backend run --rm --no-deps backend python -m pytest -v`): **`106 passed, 2 warnings`** (`DOCKER_PYTEST_EXIT=0`), `pip check` clean, `docker compose config --quiet` valid.
- Frontend (`npm --prefix frontend test -- --run` & `npm --prefix frontend run build`): **`6 passed (6)`** (`VITEST_EXIT=0`), production build clean (`FRONTEND_BUILD_EXIT=0`).
- Live Chrome + LiveKit + Linux Docker E2E: Single call + `test-*` isolation (`517` frames, 440 Hz, `0` drops), mute/unmute (`MUTED (STREAMING)` -> `STREAMING`), sequential calls (`call2 !== call1`, `84` frames), 2 simultaneous calls (`112` & `113` frames, `0` drops), 30 s watchdog (`DEGRADED` / `borrower_join_timeout`), live post-watchdog recovery (`STREAMING`, `recovery_attempts=1`, `last_recovery_duration_ms=288.429 ms`, `discontinuity_count=1`), and graceful backend stop (`ExitCode=0`) with UI `disconnected` status.
- Full technical audit recorded in [`docs/phase2-final-audit.md`](./phase2-final-audit.md). **Phase 3 remains NOT STARTED.**
