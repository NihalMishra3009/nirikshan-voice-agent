# Phase 2 Implementation Plan — Real-Time Audio Capture

> **Status:** Planning Only (Revision 2 — incorporates architecture review corrections; implementation unauthorized until approved).

---

## 1. Dependency Verification & Proposed Pinning

### PyPI & Compatibility Audit (Verified Read-Only Against Python 3.11.9 Host)
Inspected `https://pypi.org/pypi/livekit/1.3.0/json` without modifying the environment:
- **Candidate SDK Version:** `livekit==1.3.0` (currently **not** installed locally; planning-only constraint).
- **Python 3.11 Windows Compatibility:** `requires_python: ">=3.9.0"`, publishes prebuilt 64-bit Windows wheel `livekit-1.3.0-py3-none-win_amd64.whl` bundling the native Rust/libwebrtc FFI library (`livekit_ffi`).
- **Transitive Dependencies:** `protobuf>=5`, `types-protobuf>=5`, `aiofiles>=24`, `numpy>=1.26`.
- **Compatibility with Existing `backend/.venv`:**
  - `livekit-api==1.2.3` and `livekit-protocol==1.1.32` are installed alongside `protobuf==7.36.2` and `types-protobuf==7.35.1.20261122`, which satisfy `protobuf>=5` and `types-protobuf>=5` with zero version conflict.
  - Compatible with self-hosted `livekit/livekit-server` `v1.13.11` (`sha256:25cd902de7cacbd5f1f779f6a6ac1eae20ba8f56b0935934ce6b0ab80d1e3d20`).

### Proposed `backend/requirements.txt` Addition & Verification Commands
Upon Phase 2 approval (Stage 1), install via Python module invocation (since standalone `pip.exe` is blocked by Windows App Control), verify native FFI import, and pin exact tested versions in `backend/requirements.txt` (including verified `livekit==1.3.0` instead of an open-ended range):

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install livekit==1.3.0
.\.venv\Scripts\python.exe -c "from livekit import api, rtc; print(rtc.Room, rtc.AudioStream, rtc.AudioResampler)"
```

- **Explicitly Excluded:** `torch`, `transformers`, `torchaudio`, `sqlalchemy`, `boto3` (0 GPU/ML dependencies in Phase 2).
- **Frontend / Docker:** No dependency or Docker Compose changes required.

---

## 2. Proposed Backend Module Structure

```text
backend/app/
├── api/
│   ├── dependencies.py           # Wire AudioIngestionCoordinator + FastAPI lifespan
│   └── routes/
│       └── calls.py              # Add metadata-only GET /api/v1/calls/{call_id}/audio-health
├── media/                        # Phase 2 audio ingestion package (isolated from WS control plane)
│   ├── __init__.py
│   ├── frame_chunker.py          # 20ms (320-sample / 640-byte) pcm_s16le chunker + resampler guard + seq/timing-gap detection
│   ├── audio_buffer.py           # Configurable bounded asyncio.Queue(maxsize=25), drop-oldest eviction, occupancy & latency metrics
│   ├── livekit_consumer.py       # rtc.Room subscriber, bounded reconnects, DEGRADED policy, TrackAudioWorker
│   └── coordinator.py            # Per-call consumer registry + sink dispatch + shutdown_all()
├── orchestrator/
│   └── call_manager.py           # Attach on start_call() (non-fatal DEGRADED fallback) + detach on end_call()
├── schemas/
│   └── audio.py                  # AudioFramePacket, StreamHealthMetrics, CallAudioHealthResponse, AudioFrameSink
├── services/
│   └── token_service.py          # Add create_audio_consumer_token() with all 9 explicit least-privilege grants
└── main.py                       # Add lifespan context manager calling coordinator.shutdown_all()
```

---

## 3. Staged Implementation Sequence

1. **Stage 1 — Dependency Pinning, Config & Explicit Consumer Token Grants**
   - Install and verify `livekit==1.3.0` + native FFI on Windows Python 3.11.9; pin exact verified version in `backend/requirements.txt`.
   - Add Phase 2 config parameters to `backend/app/config.py`: `audio_sample_rate=16000`, `audio_channels=1`, `audio_frame_duration_ms=20`, `audio_sdk_queue_capacity=25`, `audio_buffer_max_frames=25`, `audio_upstream_gap_threshold_ms=45`, `audio_consumer_max_reconnects=3`, `enable_audio_ingestion=True`.
   - Implement `TokenService.create_audio_consumer_token()` with explicit grants (`room_join=True`, `room=room_name`, `can_subscribe=True`, `can_publish=False`, `can_publish_data=False`, `room_create=False`, `room_admin=False`, `room_record=False`, `hidden=True`).
2. **Stage 2 — Contracts, Frame Chunker & Two-Tier Bounded Buffer**
   - Implement `AudioFramePacket` (`received_at_utc`, `received_at_monotonic_ns`, `estimated_stream_offset_ms`, `source_timestamp`, `sequence_number`, `discontinuity`), `StreamHealthMetrics`, `CallAudioHealthResponse`, and `AudioFrameSink` in `schemas/audio.py`.
   - Implement `PcmFrameChunker` (`media/frame_chunker.py`) assigning monotonic `sequence_number` at ingestion before queuing, detecting upstream timing gaps (`> 45 ms`), and applying defensive `AudioResampler` / downmix guards.
   - Implement `BoundedTrackBuffer` (`media/audio_buffer.py`) with configurable `maxsize=25`, drop-oldest eviction preserving original `sequence_number`s, `discontinuity=True` marking, occupancy peak tracking, and latency tracking.
3. **Stage 3 — LiveKit Consumer & Failure/Recovery Policy**
   - Implement `LiveKitCallConsumer` (`media/livekit_consumer.py`) using `AudioStream.from_track(track, sample_rate=16000, num_channels=1, capacity=25, frame_size_ms=20)`.
   - Implement bounded initial connect & active reconnect retries (max `3` attempts, exponential backoff) transitioning to `DEGRADED` on exhaustion without killing the active browser call.
   - Implement `AudioIngestionCoordinator` (`media/coordinator.py`) with `shutdown_all()`.
4. **Stage 4 — CallManager, Lifespan & Health Route Integration**
   - Wire `attach_call()` in `CallManager.start_call()`, `detach_call()` in `CallManager.end_call()`, and `lifespan` shutdown in `main.py`.
   - Add `GET /api/v1/calls/{call_id}/audio-health` returning `CallAudioHealthResponse` (metadata only; `404` for unknown `call_id`).
5. **Stage 5 — Verification & Full Regression**
   - Run unit, mocked integration, live token grant validation against `nirikshan-livekit`, live two-browser server-side audio ingestion, backpressure, and Phase 1 regression tests.

---

## 4. Architectural Decisions Requiring Approval

1. **Pin `livekit==1.3.0`** in `backend/requirements.txt` (after running Stage 1 install/import verification on Python 3.11 Windows).
2. **Consumer Attachment & Failure Isolation:** Attach `LiveKitCallConsumer` on `start_call()`, retry up to `3` times, and transition ingestion to `DEGRADED` (exposed via `/audio-health`) rather than terminating an active browser call if ingestion fails.
3. **Two-Tier Buffer Sizing & Overflow Policy:** SDK `capacity=25` (`500 ms`) + configurable app `asyncio.Queue(maxsize=25)` (`500 ms`) = `1.0 s` combined nominal buffer; **drop-oldest** eviction preserving original `sequence_number`s and flagging `discontinuity=True` (with future tuning justified by measured occupancy/drop metrics).
4. **Metadata-Only Endpoint:** Add `GET /api/v1/calls/{call_id}/audio-health` for operational health and buffer occupancy visibility (no raw audio, no tokens).
5. **Single-Process Coordinator Scope:** Host `AudioIngestionCoordinator` inside the FastAPI Uvicorn process for Phase 2.

---

## 5. Risks & Mitigations

| Risk | Mitigation |
| --- | --- |
| **Native FFI DLL load / App Control block on Windows** | Test `from livekit import rtc` immediately in Stage 1 via `.venv\Scripts\python.exe`; verify `AudioStream` & `AudioResampler` instantiate cleanly. |
| **Silent stitching across dropped frames in Phase 3** | Never renumber `sequence_number` after drops; always set `discontinuity=True` on post-drop frames and verify in unit + backpressure tests. |
| **Consumer disconnect during call** | Bounded `3`-attempt reconnect with `DEGRADED` status surfacing in `/audio-health` so operators/monitors never see false `STREAMING` health. |

---

## 6. Estimated Complexity & Acceptance Criteria

- **Estimated Complexity:** Medium (~650–900 LOC backend Python + ~500–650 LOC tests).
- **Measurable Phase 2 Acceptance Criteria:**
  1. `livekit==1.3.0` installed, pinned, and FFI import verified on Windows Python 3.11.9 (`0` GPU/ML deps).
  2. Real `nirikshan-livekit` validates consumer JWT: join succeeds as `hidden=True`, publish is rejected (`can_publish=False`), and wrong-room join is rejected.
  3. Every active mic track produces `16000 Hz`, `1`-channel (`mono`), `pcm_s16le`, strictly `640`-byte (`20 ms`) `AudioFramePacket`s with `received_at_utc`, `received_at_monotonic_ns`, `estimated_stream_offset_ms`, `source_timestamp`, and unrenumbered ingestion `sequence_number`.
  4. Drop-oldest overflow (`> 25` queued frames) preserves newest original `sequence_number`s, increments `dropped_frames_queue`, sets `discontinuity=True`, and updates `app_queue_peak_depth` without blocking; upstream timing gaps (`> 45 ms`) increment `upstream_timing_gaps` and set `discontinuity=True`.
  5. Consumer connection failure transitions `audio-health` to `DEGRADED` without killing active browser WebRTC audio.
  6. Two simultaneous speakers (Browser A + Browser B) produce isolated streams with non-zero PCM RMS energy and clean `aclose()` / `disconnect()` teardown on `end_call` and FastAPI shutdown.
  7. All Phase 1 tests (`17` pytest + `5` Vitest + `vite build`) and new Phase 2 tests pass; zero raw audio bytes cross WebSockets, logs, or disk.
