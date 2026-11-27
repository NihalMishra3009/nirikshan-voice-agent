# Phase 2 Architecture — Real-Time Audio Capture

> **Status:** Planning Only (Revision 2 — incorporates architecture review corrections; not yet implemented).  
> **Scope Boundary:** Phase 2 introduces server-side LiveKit WebRTC audio subscription, PCM normalization, framing, bounded in-memory buffering, and degradation observability. It intentionally excludes ASR, TTS, LLM dialogue generation, `WavLM Base+` inference, permanent audio recording, and GPU dependencies.

---

## 1. Existing Phase 1 Baseline Inspection

### Observed Runtime & Dependencies
- **LiveKit Server (`infrastructure/docker-compose.yml`):** `livekit/livekit-server@sha256:25cd902de7cacbd5f1f779f6a6ac1eae20ba8f56b0935934ce6b0ab80d1e3d20` (`livekit-server version 1.13.11`), backed by Redis 7 (`redis:6379`), exposing `7880/tcp` (signaling), `7881/tcp` (ICE/TCP), and `7882/udp` (UDP media mux) with `NODE_IP=127.0.0.1`.
- **Backend (`backend/requirements.txt`):** `fastapi==0.165.0`, `uvicorn==0.54.0`, `pydantic==2.14.4`, `pydantic-settings==2.16.3`, `livekit-api==1.2.3`, `livekit-protocol==1.1.32`. The `livekit` Python RTC SDK (`livekit.rtc`) is **not** installed yet.
- **Frontend (`frontend/package.json`):** `react@19.3.1`, `vite@6.4.6`, `livekit-client@2.25.0`.

### Current Browser Audio Path (Phase 1)
1. Browser clicks **Start Call** -> `POST /api/v1/calls` creates a session (`CREATED`) with unique `call_id` and `room_name` (`nirikshan-<call_id>`).
2. Browser obtains microphone access (`createLocalAudioTrack({ echoCancellation: true, noiseSuppression: true, autoGainControl: true })` in `frontend/src/hooks/useLiveKit.ts`).
3. `POST /api/v1/calls/{call_id}/start` creates the room via `LiveKitService.ensure_room()`, issues a room-scoped JWT via `TokenService` (`can_publish_sources=["microphone"]`), and transitions to `CONNECTING`.
4. Browser opens `WS /api/v1/ws/calls/{call_id}?participant_identity=...` for JSON lifecycle events only (binary frames rejected with close code `1003`).
5. Browser connects to `ws://localhost:7880` via `livekit-client` `Room`, publishes Opus-encoded 48 kHz microphone audio to `nirikshan-livekit`, and subscribes to peer audio tracks directly via LiveKit SFU.

---

## 2. Backend Audio Consumer Design & Security Grants

FastAPI will host a server-side LiveKit RTC consumer (`LiveKitCallConsumer`) using `livekit.rtc` (`livekit==1.3.0`, pending Stage 1 install verification).

### Least-Privilege Consumer Identity & Explicit JWT Grants
- **Participant Identity:** `ingest-<call_id>-<hex6>` (unique per call consumer attach attempt; strictly segregated from `caller-` and `test-` identities).
- **Explicit `livekit.api.VideoGrants` Specification:**

| Grant Field | Value | Security Purpose |
| --- | --- | --- |
| `room_join` | `True` | Permits joining LiveKit room |
| `room` | `<exact call room_name>` | Restricts access strictly to one call's room (`nirikshan-<call_id>`) |
| `can_subscribe` | `True` | Allows subscribing to participant microphone tracks |
| `can_publish` | `False` | Read-only consumer; server cannot inject audio into room |
| `can_publish_data` | `False` | Prevents data-channel publishing |
| `room_create` | `False` | Cannot create arbitrary rooms |
| `room_admin` | `False` | Cannot kick participants or mutate room metadata |
| `room_record` | `False` | No egress/recording privilege |
| `hidden` | `True` | Invisible to browser `remoteParticipants` lists and UI peer counters |

- **Secret & Token Isolation:** `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` remain server-side only; the consumer JWT is never returned in any HTTP response, WebSocket message, or log entry.

### Track Discovery, Mapping & Isolation
- `CallManager.start_call()` schedules `AudioIngestionCoordinator.attach_call(call_id, room_name)` after `ensure_room()` succeeds.
- When `rtc.Room` connects:
  1. Register handlers for `track_subscribed`, `track_unsubscribed`, `participant_disconnected`, `reconnecting`, `reconnected`, and `disconnected`.
  2. Scan `room.remote_participants` immediately after `room.connect()` to catch tracks already published before the consumer completed ICE setup.
  3. Accept only tracks where `track.kind == rtc.TrackKind.KIND_AUDIO` and `publication.source == rtc.TrackSource.SOURCE_MICROPHONE`.
  4. Map each `(participant.identity, publication.sid)` to an isolated `TrackAudioWorker` (`asyncio.Task` + dedicated `rtc.AudioStream` + dedicated `PcmFrameChunker` + dedicated `BoundedTrackBuffer`). Concurrent participants never share mutable queues or sequence counters.

---

## 3. Audio Ingestion Pipeline (Stages A–K)

| Stage | Design & Implementation | Rationale |
| --- | --- | --- |
| **A. Track Subscription** | `rtc.Room` (`auto_subscribe=True`) `track_subscribed` + post-connect participant scan. | Eliminates join-order race conditions between browser and backend consumer. |
| **B. Audio Decoding** | Delegated to `livekit.rtc.AudioStream.from_track(...)` native Rust/libwebrtc Opus decoder. | Avoids Python Opus decoding overhead. |
| **C. PCM Conversion** | `AudioFrame.data` yields signed 16-bit little-endian integer PCM (`pcm_s16le`, 2 bytes/sample). | Lossless 16-bit representation; cleanly normalized to `float32` (`x / 32768.0`) in Phase 3. |
| **D. Sample-Rate Normalization** | Configure `AudioStream.from_track(track, sample_rate=16000, num_channels=1, capacity=25, frame_size_ms=20)`. Include defensive `rtc.AudioResampler` guard if any frame reports `sample_rate != 16000`. | WebRTC transports 48 kHz Opus; `16000 Hz` matches `WavLM Base+` and ASR input requirements while cutting payload size 3x. |
| **E. Mono / Stereo Handling** | `num_channels=1` downmixes inside `AudioStream` FFI; defensive channel-averaging guard if `num_channels > 1`. | Speech models require mono (`1`-channel) waveforms. |
| **F. Fixed-Duration Framing** | `20 ms` fixed frames (`320` samples × `2` bytes = `640` bytes per packet) enforced by per-track `PcmFrameChunker` byte accumulator. | Aligns 1:1 with WebRTC's 20 ms Opus packetization and `WavLM`'s 20 ms stride (`320` samples at 16 kHz). |
| **G. Timestamp & Loss Semantics** | Distinguish three time domains: (1) **Server receipt time** (`received_at_utc`, `received_at_monotonic_ns`), (2) **Estimated stream timeline** (`estimated_stream_offset_ms = sequence_number * 20`, nominal post-ingestion offset only, **not** an authoritative source clock), and (3) **Genuine source timestamp** (`source_timestamp: int \| None`, populated only when genuinely exposed by SDK). Detect **application-level** drops via preserved `sequence_number` gaps, and detect **upstream WebRTC/RTP loss** via SDK/transport stats (`packets_lost` / `concealed_samples` when exposed) plus monotonic `received_at_monotonic_ns` timing-gap detection (e.g., inter-frame delta `> 45 ms` when unmuted). | Ingestion-assigned `sequence_number`s cannot independently detect packets lost before reaching `PcmFrameChunker`; combining `sequence_number`s with transport stats and timing-gap detection covers both upstream and downstream loss while preserving `discontinuity=True`. |
| **H. Two-Tier Bounded Buffering** | **Tier 1 (SDK FFI):** `AudioStream(..., capacity=25)` = `500 ms` (`16 KB`). **Tier 2 (App Queue):** `asyncio.Queue(maxsize=25)` = `500 ms` (`16 KB`). Both capacities configurable via `Settings`. | Combined maximum nominal buffered duration = **1,000 ms (1.0 s)** (`50` frames = `32 KB` raw PCM/track). See Section 5 for justification and future tuning criteria. |
| **I. Backpressure Policy** | Non-blocking `put_nowait()`. When `BoundedTrackBuffer` (`maxsize=25` default) is full, evict oldest frame via `get_nowait()`, increment `dropped_frames_queue`, set `pending_discontinuity = True`, and enqueue newest frame. | Preserves real-time audio freshness and prevents blocking LiveKit's FFI reader or leaking memory. |
| **J. Sequence Integrity & Drop Detection** | Assign `sequence_number` at ingestion (`PcmFrameChunker` output) **before** buffering; preserve original `sequence_number` through queues (never renumber!). Mark `discontinuity = True` on the first frame following any queue eviction, SDK loss, upstream timing gap (`> 45 ms`), reconnect, or track re-subscribe. | Downstream consumers detect both app-level and upstream discontinuities directly and never silently stitch audio across missing frames. |
| **K. Shutdown & Cleanup** | Cancel `TrackAudioWorker` (3.0 s timeout), `await audio_stream.aclose()`, clear `PcmFrameChunker` & queue, `await room.disconnect()`. | Zero dangling tasks, zero retained audio, zero memory growth across sequential calls. |

---

## 4. WavLM Compatibility & Phase 3 Window Aggregation

Phase 2 intentionally outputs **20 ms transport/ingestion frames** (`320` samples / `640` bytes at 16 kHz mono `pcm_s16le`), **not** full ML inference windows:
- **Why 20 ms in Phase 2:** 20 ms matches WebRTC's native Opus frame cadence, yields an exact integer sample count at 16 kHz (`320` samples), and equals the 20 ms (`320`-sample) stride of `WavLM Base+`'s convolutional feature encoder.
- **How Phase 3 Aggregates Frames (Not Implemented in Phase 2):**
  1. Phase 3's window aggregator will subscribe to `AudioFrameSink` and accumulate `N` contiguous 20 ms `AudioFramePacket`s into longer inference windows (typically **1.0 s – 3.0 s**, i.e., `50–150` frames = `16,000–48,000` samples) using a sliding hop overlap (e.g., `200 ms–500 ms` = `10–25` frames) to preserve acoustic prosodic context across window boundaries.
  2. Each frame's `pcm_s16le` payload is converted to `float32` normalized to `[-1.0, 1.0]`.
  3. **Discontinuity Handling Rule:** Before appending a frame to an inference window, the Phase 3 aggregator MUST verify `not frame.discontinuity` and `frame.sequence_number == last_seq + 1`. If a gap or `discontinuity=True` occurs, the aggregator **must not silently stitch across missing audio**; it must reset/discard the partial window (or close a shorter valid pre-gap segment if minimum length is met) and begin a clean new window at the post-gap frame.

---

## 5. Buffering, Latency Budget & Consumer Failure Policy

### Buffering & Latency Budget Justification

| Metric / Parameter | Specification | Justification |
| --- | --- | --- |
| **Tier 1: SDK `AudioStream` `capacity`** | `25` frames (`500 ms`, `16 KB` PCM, configurable) | Absorbs Windows asyncio loop jitter and minor OS scheduling delays (~50–200 ms) inside native FFI without accumulating multi-second latency in unmanaged buffers. |
| **Tier 2: App `BoundedTrackBuffer` `maxsize`** | `25` frames (`500 ms`, `16 KB` PCM, configurable) | Initial balanced real-time buffer (`500 ms`) limiting worst-case application queuing delay to half a second while absorbing short consumer scheduling jitter. |
| **Combined Max Nominal Buffered Duration** | **1,000 ms (1.0 s)** (`50` frames / `32 KB` PCM per track) | Caps end-to-end buffering lag at 1.0 s nominal; ten concurrent tracks consume `< 1.5 MB` RAM on the 16 GB Ryzen 7 5800HS host, leaving `0` GPU VRAM consumed in Phase 2. |
| **Future Capacity Tuning Criteria** | Configurable via `AUDIO_SDK_QUEUE_CAPACITY` and `AUDIO_BUFFER_MAX_FRAMES` | Future increases (e.g., to `50–100` frames in Phase 3) must be justified empirically by measured `app_queue_peak_depth`, `dropped_frames_queue > 0` during real ASR/WavLM inference bursts, and acceptable p95 end-to-end latency. |
| **Target End-to-End Ingestion Latency** | **~25–35 ms median**, **< 50 ms p95** (steady state) | 20 ms Opus frame + `< 5 ms` local signaling/RTP + `< 5 ms` FFI decode/resample + `< 5 ms` chunker/queue dispatch (`measured via received_at_monotonic_ns`). |
| **Buffer Occupancy & Drop Metrics** | `sdk_queue_capacity` (`25`), `app_queue_capacity` (`25`), `app_queue_depth`, `app_queue_peak_depth`, `buffer_fill_pct`, `dropped_frames_queue`, `dropped_frames_sdk`, `upstream_timing_gaps`, `discontinuity_count` | Exposed per track in `StreamHealthMetrics`. |

### Consumer Failure & Recovery Policy

Audio ingestion is an **analytics/observability pipeline** and must never silently appear healthy when broken, nor automatically drop an otherwise active browser call:

| Scenario | Behavior | Health State (`audio-health`) |
| --- | --- | --- |
| **Initial Consumer Connection Failure (`start_call`)** | Retry room connect up to `3` times with bounded backoff (`0.5 s`, `1.0 s`, `2.0 s`). If LiveKit itself is unreachable for `ensure_room()`, fail call `503` -> `FAILED`. If `ensure_room()` succeeded and only the backend consumer fails, log structured error and **allow the browser call to proceed**. | `DEGRADED` (with `degraded_reason`, never reported as `HEALTHY`/`STREAMING`) |
| **Consumer Failure During Active Call** | Transition ingestion status to `RECONNECTING`, attempt bounded recovery; if recovery fails, transition to `DEGRADED`. Active browser WebRTC call continues undisturbed. | `RECONNECTING` -> `DEGRADED` |
| **Bounded Reconnect Attempts** | Maximum `3` reconnect attempts (`1.0 s`, `2.0 s`, `4.0 s` backoff). On successful reconnect, scan remote tracks, set `discontinuity=True` on first resumed frame, and resume `STREAMING`. After `3` failed attempts, stop retrying and stay `DEGRADED`. | `RECONNECTING` -> `STREAMING` or terminal `DEGRADED` |
| **Track Unsubscribe / Re-subscribe** | `track_unsubscribed` cancels only that `TrackAudioWorker` and calls `aclose()`; re-subscribe (e.g., mic device change) starts a clean worker and flags `discontinuity=True` if reusing participant slot. | Per-track `CLOSED` -> `STREAMING` |
| **Call Termination (`end_call`)** | `CallManager.end_call()` awaits `detach_call()` (cancels workers, closes streams, clears queues, disconnects `rtc.Room`) before `delete_room()`. | `STOPPED` |
| **FastAPI Shutdown (`lifespan`)** | `AudioIngestionCoordinator.shutdown_all()` cleanly detaches all active call consumers within a bounded 3.0 s timeout per call. | `STOPPED` |

---

## 6. Pipeline Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    participant Browser as Browser Caller (livekit-client)
    participant API as FastAPI (CallManager + TokenService)
    participant LK as LiveKit Server (nirikshan-livekit v1.13.11)
    participant Consumer as Backend AudioConsumer (livekit.rtc)
    participant Pipeline as PcmFrameChunker + BoundedTrackBuffer
    participant Sink as AudioFrameSink (Phase 2 Noop / Phase 3 Consumer)

    Browser->>API: POST /api/v1/calls/{call_id}/start
    API->>LK: RoomService.CreateRoom(nirikshan-{call_id})
    API->>Consumer: attach_call(call_id, room_name) + hidden subscribe-only JWT
    alt Consumer connect succeeds (<= 3 retries)
        Consumer->>LK: rtc.Room.connect(LIVEKIT_URL, consumer_token)
    else Consumer connect exhausts retries
        Consumer-->>API: Mark audio ingestion DEGRADED (browser call continues)
    end
    API-->>Browser: StartCallResponse(caller_token, livekit_url)
    Browser->>LK: Connect + Publish Microphone (Opus 48kHz)
    LK-->>Consumer: RoomEvent: track_subscribed(RemoteAudioTrack)
    Consumer->>Consumer: AudioStream.from_track(16kHz, mono, capacity=25, frame_size_ms=20)
    loop Every 20ms frame
        Consumer->>Pipeline: Raw PCM -> PcmFrameChunker (640B) + seq + received_at_*
        alt App queue full (maxsize=25)
            Pipeline->>Pipeline: Evict oldest, increment dropped_frames_queue, flag discontinuity=True
        end
        Pipeline->>Sink: Dispatch AudioFramePacket (preserved sequence_number)
    end
    Note over Browser,API: Raw audio NEVER crosses WS /api/v1/ws/calls/{call_id}
    Browser->>API: POST /api/v1/calls/{call_id}/end
    API->>Consumer: detach_call(call_id) -> aclose(), clear buffers, room.disconnect()
    API->>LK: RoomService.DeleteRoom(nirikshan-{call_id})
    API-->>Browser: CallResponse(status=COMPLETED)
```

---

## 7. Revised Audio Data Contracts

### `AudioFramePacket` (Internal In-Memory Only)
- `call_id: str` — Authoritative call session ID.
- `room_name: str` — Exact LiveKit room name (`nirikshan-<call_id>`).
- `participant_identity: str` — Speaker identity (`caller-*` or `test-*`).
- `track_identity: str` — LiveKit `publication.sid` / `track.sid`.
- `sequence_number: int` — Monotonic `0, 1, 2, ...` assigned at ingestion **before** queuing; detects application-level queue drops (cannot detect upstream packet loss alone); never renumbered on drop.
- `received_at_utc: datetime` — Server UTC receipt timestamp (`datetime.now(timezone.utc)`); never treated as mic capture time.
- `received_at_monotonic_ns: int` — Server monotonic receipt timestamp (`time.monotonic_ns()`); used for latency and upstream timing-gap detection.
- `estimated_stream_offset_ms: int` — Estimated post-ingestion stream timeline (`sequence_number * 20`); **not** an authoritative source clock or capture timestamp.
- `source_timestamp: int | None` — Genuine source/RTP timestamp populated **only** when exposed by the LiveKit SDK (`None` otherwise; never synthesized from `sequence_number` or server receipt time).
- `discontinuity: bool` — `True` when this frame follows an application queue eviction, SDK discontinuity, upstream transport/timing gap, or reconnect.
- `sample_rate: int` — `16000`.
- `channels: int` — `1`.
- `sample_format: Literal["pcm_s16le"]` — `"pcm_s16le"`.
- `frame_duration_ms: int` — `20`.
- `samples_per_channel: int` — `320`.
- `payload: bytes` — `640` raw PCM bytes (strictly never sent over FastAPI WebSockets, logged, or persisted to disk/DB).

### `CallAudioHealthResponse` (Metadata-Only Inspection)
- `call_id: str`
- `ingestion_status: Literal["INITIALIZING", "STREAMING", "RECONNECTING", "DEGRADED", "STOPPED"]`
- `degraded_reason: str | None`
- `reconnect_attempts: int`
- `streams: list[StreamHealthMetrics]` (each containing `participant_identity`, `track_identity`, `sdk_queue_capacity`, `app_queue_capacity`, `app_queue_depth`, `app_queue_peak_depth`, `frames_received`, `frames_emitted`, `dropped_frames_queue`, `dropped_frames_sdk`, `upstream_timing_gaps`, `discontinuity_count`, `bytes_processed`, `last_frame_received_at_utc`, `ingestion_latency_ms_avg`, `ingestion_latency_ms_p95`)
