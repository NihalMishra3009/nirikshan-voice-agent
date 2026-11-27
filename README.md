# Nirikshan Voice Agent

Compliant debt-collection voice agent platform combining browser WebRTC media transport (LiveKit) with real-time backend audio ingestion, normalization, and bounded buffering in preparation for downstream acoustic emotion detection.

> **Current Status:** **Phase 2 Complete (Real-Time Audio Ingestion Pipeline + WebSocket Terminal Lifecycle Fix)** — **Phase 3 (WavLM / Acoustic Emotion Detection) has NOT started.**  
> ASR, LLM dialogue, TTS, acoustic emotion inference, compliance safety engine, human escalation, recording persistence, and telephony integration remain future phases.

---

## 1. Project Overview & Problem Statement

In compliant debt-collection conversations, acoustic cues (vocal stress, hesitation, urgency) carry critical context that text-only transcripts miss. **Nirikshan Voice Agent** separates control signaling, WebRTC audio transport, and real-time audio preprocessing cleanly:

- **Objectives:**
  1. Establish a reliable, browser-accessible WebRTC call lifecycle coordinated via FastAPI REST + WebSocket signaling.
  2. Ingest borrower microphone audio server-side with strict participant isolation, least-privilege subscribe-only LiveKit access, normalized `16 kHz / mono / 20 ms / pcm_s16le` (`640`-byte) framing, and bounded queues.
  3. Expose metadata-only ingestion telemetry (`GET /api/v1/calls/{call_id}/audio-health`) with zero raw PCM leakage on REST/WebSocket control planes.
  4. Provide a clean `AudioFramePacket` / `AudioFrameSink` foundation for Phase 3 paralinguistic emotion inference.

---

## 2. Core Features (Implemented Through Phase 2)

- **Browser Call Lifecycle (`Phase 1`):**
  - Session creation, room provisioning, room-scoped LiveKit JWT issuance (`can_publish_sources=["microphone"]`), live microphone capture, real mute/unmute sync, clean call termination, and a development-only second test participant tab (`/?mode=test`).
  - Per-call WebSocket control plane (`/api/v1/ws/calls/{call_id}`) with binary raw-audio frame rejection (`code=1003`) and server + client terminal socket closure on `call.completed` and `call.failed`.
- **Real-Time Backend Audio Ingestion (`Phase 2`):**
  - Per-call `AudioIngestionCoordinator` integrated with `CallManager` and FastAPI `lifespan` (`shutdown_all()`).
  - Hidden, subscribe-only `LiveKitAudioConsumer` (`can_publish=False`, `hidden=True`) filtering exclusively for the authorized borrower identity (`session.primary_identity`, `caller-*`) and microphone source.
  - `PcmFrameChunker` enforcing `16,000 Hz`, `1` channel (mono), `20 ms`, `pcm_s16le` (`320` samples / `640` bytes) `AudioFramePacket`s with monotonic sequence numbering, upstream timing-gap (`> 45 ms`) detection, and discontinuity flags.
  - Bounded buffering (`audio_sdk_queue_capacity=25`, `audio_buffer_max_frames=25`) via `BoundedTrackAudioBuffer` and `AudioFrameSink`.
  - 30-second borrower-join watchdog (`DEGRADED` / `borrower_join_timeout`), bounded single-shot late-borrower recovery (`fetch_borrower_mic_presence` + `_recovery_watch_loop`), and reconnect handling.
  - Live **Backend Audio Ingestion** health UI panel in React displaying consumer state, `MUTED (STREAMING)`, frame counts, drops, discontinuities, queue depth, and WebSocket status.

---

## 3. System Architecture & Audio Ingestion Workflow

```text
Caller Browser (React + livekit-client)
  ├── REST + WS (/api/v1/calls, /api/v1/ws/calls/{call_id}) ──> FastAPI (CallManager + CallEventHub)
  │                                                                  │
  └── WebRTC Opus Mic Track ──> LiveKit SFU (nirikshan-livekit) <────┴─ AudioIngestionCoordinator
                                       │                                    │
                                       └─ Subscribe-only hidden JWT ──> LiveKitAudioConsumer
                                                                            │ (16 kHz mono 20 ms)
                                                                            v
                                                                     PcmFrameChunker
                                                                            │ (AudioFramePacket, 640 B)
                                                                            v
                                                                 BoundedTrackAudioBuffer ──> AudioFrameSink
```

1. **Call Start:** `POST /api/v1/calls/{call_id}/start` provisions the LiveKit room and calls `AudioIngestionCoordinator.attach_call()` asynchronously.
2. **Subscribe & Normalize:** `LiveKitAudioConsumer` connects to `livekit_url` (`ws://livekit:7880` in Docker), ignores `test-*` and hidden participants, subscribes exclusively to the borrower microphone track (`rtc.AudioStream.from_track`), and feeds `PcmFrameChunker` -> `BoundedTrackAudioBuffer` -> `AudioFrameSink`.
3. **Health & Control Sync:** Consumers emit `audio.state_changed` over `CallEventHub`; frontend polls `GET /api/v1/calls/{call_id}/audio-health` every `2000 ms` and emits authenticated `call.audio.published` on local track publish.
4. **Termination:** Ending (`POST /api/v1/calls/{call_id}/end`) or failing (`call.failed`) detaches the audio consumer before `delete_room()`, broadcasts the terminal event, closes all remaining subscriber WebSockets (`code=1000`), and cleans up client media/WebSocket state.

---

## 4. Technology Stack

- **Backend:** Python `3.11`, FastAPI, Uvicorn, Pydantic v2 (`pydantic-settings`), `livekit==1.3.0`, `livekit-api`, PyYAML, Pytest (`109` tests).
- **Frontend:** React `19`, TypeScript `5.7`, Vite `6`, Tailwind CSS `4`, `livekit-client`, Vitest + Testing Library (`7` tests).
- **Media & Infrastructure:** Self-hosted `livekit-server` (`v1.13.11`), Redis `7`, PostgreSQL `16`, Docker Compose (`python:3.11-slim` backend runtime).

---

## 5. Repository Directory Structure

```text
.
├── backend/
│   ├── app/
│   │   ├── api/            # Dependencies, REST routes (/health, /calls), WebSocket handler
│   │   ├── core/           # Structured error types and logging
│   │   ├── media/          # LiveKitAudioConsumer, AudioIngestionCoordinator, PcmFrameChunker, buffer, sink
│   │   ├── orchestrator/   # CallManager, CallStatus state machine, InMemorySessionStore, CallEventHub
│   │   ├── schemas/        # Pydantic models for calls, audio health, and health checks
│   │   ├── services/       # LiveKitService and TokenService
│   │   ├── config.py       # Settings (split livekit_url / livekit_public_url + audio config)
│   │   └── main.py         # FastAPI app factory and lifespan shutdown hook
│   ├── tests/              # 109 pytest tests across Phase 0, Phase 1, and Phase 2
│   ├── Dockerfile.consumer # Linux Python 3.11 container image for native LiveKit FFI runtime
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── components/call/# CallPanel, CallControls, CallStatus, ParticipantStatus + Vitest suite
│   │   ├── hooks/          # useCallSession, useLiveKit
│   │   ├── pages/          # LiveCall, DashboardPlaceholder
│   │   ├── services/       # REST API and WebSocket clients
│   │   └── types/          # TypeScript interfaces for calls and audio health
│   ├── package.json
│   └── vite.config.ts
├── infrastructure/
│   └── docker-compose.yml  # postgres, redis, livekit, audio-consumer check, and backend profile
├── ml/                     # Reserved (Phase 3+ .gitkeep directories only)
├── shared/                 # Reserved for shared schemas and constants (.gitkeep)
├── scripts/                # Reserved for automation scripts (.gitkeep)
├── docs/                   # Architecture, roadmap, setup guide, test plan, status, Phase 2 audit
├── .env.example            # Safe environment variable template
├── .gitignore
└── .dockerignore
```

---

## 6. Setup & Running Locally

### Environment Configuration

Copy `.env.example` to `.env` at the repository root and replace placeholder secrets before starting services (never commit `.env`):

```bash
cp .env.example .env
```

Key settings (see [docs/setup-guide.md](docs/setup-guide.md) for the full table):
- `BACKEND_PORT`, `CORS_ORIGINS`, `VITE_API_BASE_URL`
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`
- `REDIS_PASSWORD`
- `LIVEKIT_URL`, `LIVEKIT_PUBLIC_URL` (`VITE_LIVEKIT_URL`), `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`

### Docker Infrastructure & Linux Backend (Recommended for Live WebRTC Ingestion)

Live backend audio ingestion requires native Linux LiveKit FFI (`livekit_ffi`). Start PostgreSQL, Redis, LiveKit, and the containerized FastAPI backend from the repository root:

```bash
docker compose --env-file .env -f infrastructure/docker-compose.yml config --quiet
docker compose --env-file .env -f infrastructure/docker-compose.yml --profile backend up -d --build
```

*(Base infrastructure only without the containerized backend: `docker compose --env-file .env -f infrastructure/docker-compose.yml up -d --wait`.)*

### Host Backend Setup (Unit Tests / Local API Dev Without Host FFI on Windows)

```bash
cd backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### Frontend Setup

```bash
cd frontend
npm install
npm run dev
```

---

## 7. API & LiveKit Integration Reference

- **Health:** `GET /health`, `GET /api/v1/health`
- **Call Lifecycle:**
  - `POST /api/v1/calls` — Create call session (`CREATED`)
  - `GET /api/v1/calls` — List call sessions
  - `GET /api/v1/calls/{call_id}` — Inspect session state
  - `POST /api/v1/calls/{call_id}/start` — Provision LiveKit room, start backend consumer, return primary caller token & `browser_livekit_url`
  - `POST /api/v1/calls/{call_id}/test-participant` — Issue dev-only second participant token (disabled in production)
  - `GET /api/v1/calls/{call_id}/audio-health` — Metadata-only per-call ingestion health (`CallAudioHealthResponse`)
  - `POST /api/v1/calls/{call_id}/end` — Detach consumer, delete LiveKit room, complete call, close WebSockets
- **Control WebSocket:** `WS /api/v1/ws/calls/{call_id}?participant_identity=...` (JSON lifecycle events `call.snapshot`, `call.participant.joined`, `call.audio.published`, `call.active`, `audio.state_changed`, `call.muted`, `call.unmuted`, `call.ending`, `call.completed`, `call.failed`).

---

## 8. Testing Commands

```bash
# Backend unit & integration tests (109 passed on Windows host and in Python 3.11 environment)
.\backend\.venv\Scripts\python.exe -m pytest backend/tests -v

# Backend dependency & syntax checks
.\backend\.venv\Scripts\python.exe -m compileall -q backend/app backend/tests
.\backend\.venv\Scripts\python.exe -m pip check

# Linux Docker backend tests
docker compose --env-file .env -f infrastructure/docker-compose.yml --profile backend run --rm --no-deps backend python -m pytest -v

# Frontend Vitest suite (7 passed), TypeScript check, and Vite build
npm --prefix frontend test -- --run
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

---

## 9. Known Limitations

1. **Windows Smart App Control & `livekit_ffi.dll`:** Bare Windows hosts with Smart App Control (`VerifiedAndReputablePolicyState = 1`) block unsigned `livekit_ffi.dll` (`[WinError 4551]`). Live WebRTC consumer ingestion must run inside Linux Docker (`--profile backend`) rather than Windows-host `uvicorn`.
2. **In-Memory Call Sessions:** `InMemorySessionStore` and `AudioIngestionCoordinator` currently store call state in-memory within a single backend process (`PostgreSQL` persistence arrives in a later phase).
3. **Resampler Fallback:** The non-FFI linear interpolation fallback (`resample_mono_s16le`) is strictly a test/degraded guard; native `rtc.AudioStream` inside Linux Docker provides production resampling.
4. **Compose `audio-consumer` Profile:** In `infrastructure/docker-compose.yml`, the standalone `audio-consumer` service defaults to `--check-ffi` (a one-shot FFI smoke check that exits `0`); long-running call ingestion runs inside the `backend` profile service.

---

## 10. Current Status & Roadmap

- **Phase 0:** Complete — Foundation, health checks, Compose PostgreSQL + Redis.
- **Phase 1:** Complete — LiveKit server, browser calling UI, REST + WebSocket call lifecycle.
- **Phase 2:** Implementation & audit complete ([docs/phase2-final-audit.md](docs/phase2-final-audit.md)) + WebSocket terminal lifecycle cleanup fix verified (`109` backend tests, `7` frontend tests).
- **Phase 3 (Not Started):** Paralinguistic acoustic emotion detection (`WavLM Base+`), ASR, dialogue orchestration, TTS.
- **Phase 4 (Not Started):** Safety/compliance guardrails, human operator handoff, encrypted call recording storage.
- **Phase 5 (Not Started):** PostgreSQL session persistence, telephony integration, multi-instance horizontal scaling.

## Documentation

- [Architecture](docs/architecture.md)
- [Phase 2 Architecture](docs/phase2-architecture.md)
- [Phase 2 Final Audit](docs/phase2-final-audit.md)
- [Project Roadmap](docs/project-roadmap.md)
- [Setup Guide](docs/setup-guide.md)
- [Phase Status](docs/phase-status.md)
