# Phase 2 Test Plan — Real-Time Audio Capture

> **Status:** Planning Only (Revision 2 — incorporates architecture review corrections).

---

## 1. Unit Tests (`backend/tests/test_audio_pipeline.py`)

1. **Consumer Token Grants (`TokenService.create_audio_consumer_token`):**
   - Verify via `livekit.api.TokenVerifier` all 9 grants explicitly:
     `room_join=True`, `room=room_name`, `can_subscribe=True`, `can_publish=False`, `can_publish_data=False`, `room_create=False`, `room_admin=False`, `room_record=False`, `hidden=True`.
   - Verify identity starts with `ingest-<call_id>-` and `LIVEKIT_API_SECRET` never leaks.
2. **PCM Chunking, Rate & Channel Normalization (`PcmFrameChunker`):**
   - Feed irregular chunks (`320 B`, `800 B`, `960 B`) at `16000 Hz` mono; assert every emitted `AudioFramePacket` is strictly `640` bytes (`320` samples, `20 ms`, `pcm_s16le`).
   - Feed `48000 Hz` stereo (`2` channels) frames through defensive resampler/downmix guard; assert `16000 Hz` mono `640`-byte output.
3. **Timestamp Semantics, Upstream Gap Detection & Sequence Assignment:**
   - Assert `received_at_utc` is UTC, `received_at_monotonic_ns` is monotonic, `estimated_stream_offset_ms == sequence_number * 20` (explicitly tested as estimated stream offset, not source time), and `source_timestamp` is `None` when not supplied by the SDK (never populated with server receipt time or `sequence_number * 20`).
   - Simulate an upstream arrival timing gap (`> 45 ms` between consecutive SDK frames while unmuted): verify `upstream_timing_gaps` increments and `discontinuity=True` is set on the post-gap frame even when `sequence_number` increments consecutively.
4. **Sequence Preservation, Bounded Buffer & Discontinuity Marking (`BoundedTrackBuffer`):**
   - Configure `maxsize=5` (and verify default config uses `25`), push `8` frames (`seq=0..7`) without draining:
     - Assert queue holds exactly `[3, 4, 5, 6, 7]` (original ingestion `sequence_number`s preserved — **never renumbered** to `0..4`).
     - Assert `dropped_frames_queue == 3`, `app_queue_depth == 5`, `app_queue_peak_depth == 5`.
     - Assert frame `3` carries `discontinuity=True` (`discontinuity_count >= 1`) so downstream Phase 3 window aggregators cannot silently stitch across missing `0..2`.
5. **Participant & Call Isolation:**
   - Interleave synthetic audio from two participants (`caller-1`, `test-2`) and two calls (`call_1`, `call_2`); verify zero payload/sequence/metric cross-contamination.

---

## 2. Integration Tests (`backend/tests/test_audio_ingestion_integration.py`)

Uses mocked `rtc.Room` / fake `AudioStream` generators wired into `CallManager` and `TestClient`:

1. **Start -> Stream -> End Lifecycle:**
   - `start_call` attaches `LiveKitCallConsumer`, `track_subscribed` starts isolated `TrackAudioWorker`s, `end_call` cancels workers, awaits `aclose()`, clears queues, and calls `room.disconnect()`.
2. **Consumer Failure & Bounded Reconnect Policy (`DEGRADED`):**
   - Initial attach failure after `3` retries: verify call remains `CONNECTING`/`ACTIVE` (not crashed/terminated), while `GET /api/v1/calls/{call_id}/audio-health` reports `ingestion_status == "DEGRADED"` with non-empty `degraded_reason`.
   - Active-call transient drop recovering on attempt 2: verify `RECONNECTING` -> `STREAMING` and `discontinuity=True` on first resumed frame.
   - Exhausted mid-call reconnects (`> 3`): verify `DEGRADED` without tearing down the browser call.
3. **Multiple Simultaneous Tracks & Single-Participant Disconnect:**
   - Two tracks active concurrently; unsubscribe/disconnect one participant -> its `TrackAudioWorker` closes cleanly while the second speaker continues `STREAMING`.
4. **Slow-Consumer Backpressure Test:**
   - Slow mock sink (`await asyncio.sleep(0.06)` per frame) receiving a `60`-frame burst into default `maxsize=25` -> verify `app_queue_depth <= 25`, `dropped_frames_queue > 0`, `discontinuity=True` emitted, and `TrackAudioWorker` stays non-blocking.
5. **FastAPI Lifespan Shutdown Cleanup:**
   - Shut down FastAPI while calls are streaming; verify `shutdown_all()` leaves `0` active consumers and `0` pending tasks.
6. **Phase 1 Regression & WebSocket Enforcement:**
   - Re-run all `17` Phase 1 `pytest` tests + `5` Vitest tests + `vite build`; verify `WS /api/v1/ws/calls/{call_id}` still rejects binary audio (`1003`).

---

## 3. Live Self-Hosted LiveKit & Browser Ingestion Tests

Run against Docker Compose (`nirikshan-postgres`, `nirikshan-redis`, `nirikshan-livekit` `v1.13.11`):

1. **Live Dependency & FFI Verification (Stage 1):**
   - `.\.venv\Scripts\python.exe -m pip install livekit==1.3.0`
   - `.\.venv\Scripts\python.exe -c "from livekit import api, rtc; print(rtc.Room, rtc.AudioStream, rtc.AudioResampler)"`
2. **Live Server-Side JWT Grant Validation Against `nirikshan-livekit`:**
   - Connect `rtc.Room` with `create_audio_consumer_token()` to an active room -> succeeds (`hidden=True`, invisible in Browser A `remoteParticipants`).
   - Attempt to publish an audio track using that consumer token -> assert LiveKit rejects publication (`can_publish=False`).
   - Attempt to connect to a second room using the first call's consumer token -> assert LiveKit rejects join (`room` scope restriction).
3. **Two-Browser + Backend Consumer Live Audio Test:**
   - Browser A & Browser B (headless Chrome with `--use-fake-device-for-media-stream --use-fake-ui-for-media-stream`) connect to the same room.
   - Verify `GET /api/v1/calls/{call_id}/audio-health` shows `ingestion_status == "STREAMING"`, `2` distinct streams (`caller-*` and `test-*`), `frames_emitted > 50` each, `dropped_frames_queue == 0`, `app_queue_depth < 10`, `ingestion_latency_ms_p95 < 50`, and non-zero PCM RMS energy.
   - End call -> verify `audio-health` transitions to `STOPPED`, `GET /api/v1/calls/{call_id}` is `COMPLETED`, and sequential Call 2 starts cleanly at `sequence_number == 0`.

---

## 4. Buffer Capacity & Performance Verification

- **Bounded Growth Check:** `app_queue_depth` never exceeds configurable `audio_buffer_max_frames` (`25` initial default; `1.0 s` combined with SDK `capacity=25` = `50` frames / `32 KB` PCM per track) regardless of downstream sink stalls.
- **Steady-State Resource Target (60s Two-Participant Call):** `< 5%` CPU on Ryzen 7 5800HS, `< 5 MB` incremental RSS memory, `0` GPU/VRAM usage, `< 50 ms` p95 ingestion latency, and `0` dropped frames under normal consumer speed.
- **Future Capacity Tuning Basis:** Any post-Phase 2 increase of `audio_buffer_max_frames` (e.g., for Phase 3 WavLM inference batching) must be backed by recorded `app_queue_peak_depth`, `dropped_frames_queue`, and p95 latency telemetry from this suite.
