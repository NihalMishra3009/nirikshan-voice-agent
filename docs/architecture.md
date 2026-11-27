# Nirikshan Voice Agent — System Architecture

## 1. High-Level Purpose

Nirikshan Voice Agent is a SaaS-oriented AI Voice Agent platform designed for compliant debt collection conversations. It separates **paralinguistic acoustic emotion recognition** (from raw audio signals, independent of transcript sentiment) from **speech recognition and intent understanding**, enabling empathetic, policy-safe responses and human-operator escalation during distress or sensitive scenarios.

## 2. Locked Technology Stack

| Layer | Technology | Phase Introduced |
| --- | --- | --- |
| Frontend | React, Vite, TypeScript, Tailwind CSS, `livekit-client` | Phase 0 (shell); Phase 1 (`LiveCall` WebRTC) |
| Backend API | Python 3.11+, FastAPI, Pydantic, `livekit-api` | Phase 0 (API shell); Phase 1 (call lifecycle & tokens) |
| Persistence (Planned) | SQLAlchemy + PostgreSQL 16 | Phase 0 (Compose); future DB phase |
| Machine Learning | PyTorch, Hugging Face Transformers (`WavLM Base+` candidate) | Future ML phase |
| Infrastructure | PostgreSQL 16 (`postgres:16-alpine`), Redis 7 (`redis:7-alpine`), LiveKit Server (`livekit/livekit-server` v1.13.11 pinned by digest), Docker Compose | Phase 0 (`postgres`, `redis`); Phase 1 (`livekit`) |
| Real-time & Media | LiveKit/WebRTC (audio media), FastAPI WebSockets (lifecycle events) | Phase 1 |
| Storage | S3-compatible private object storage (recordings/artifacts) | Future storage phase |
| Telephony | Provider abstraction with Exotel integration candidate | Future telephony phase |

## 3. Component Responsibilities

### Frontend (`frontend/`)
- React + Vite + TypeScript + Tailwind CSS console (`src/pages/LiveCall.tsx`, `src/components/call/`), configured with `envDir: ".."` in `vite.config.ts` so `VITE_*` variables load directly from the repository root `.env`.
- Uses `livekit-client` via `useLiveKit.ts` for microphone permission, WebRTC audio publication/subscription, and real `LocalAudioTrack` mute/unmute.
- Uses `CallWebSocketClient` (`src/services/websocket.ts`) and REST client (`src/services/calls.ts`) via `useCallSession.ts` for call lifecycle control.
- Includes a clearly labeled development-only **Dev Test Participant** mode (`?mode=test&callId=...`) for two-browser WebRTC connectivity validation. Note that each join issues a distinct `test-<call_id>-<hex6>` identity and retains historical disconnected participant records in `session.participants` for that call.

### Backend (`backend/`)
- **Control Plane (`app/api/routes/calls.py`, `app/api/websocket.py`):** REST endpoints for creating, starting, listing, inspecting, and ending calls, plus a per-`call_id` WebSocket (`WS /api/v1/ws/calls/{call_id}`) for JSON lifecycle events only (binary audio frames are rejected with close code `1003`).
- **Orchestration (`app/orchestrator/`):**
  - `conversation_state.py`: strict state machine (`CREATED` -> `CONNECTING` -> `ACTIVE` -> `ENDING` -> `COMPLETED` / `FAILED`).
  - `session_manager.py`: `SessionStore` protocol + development `InMemorySessionStore` + `CallEventHub` for session-isolated WebSocket broadcasts.
  - `call_manager.py`: authoritative call lifecycle coordinator.
- **LiveKit Services (`app/services/`):**
  - `livekit_service.py`: room creation and deletion via `livekit.api.LiveKitAPI`.
  - `token_service.py`: room-scoped, least-privilege JWT token generation (`room_join=True`, `can_publish=True`, `can_subscribe=True`, `can_publish_data=False`, `can_publish_sources=["microphone"]`, `room_create=False`, `room_admin=False`).
- **Reserved Future Packages:** `app/models/`, `app/safety/`, `app/storage/` remain unpopulated until their respective phases.

### Infrastructure (`infrastructure/`)
- `docker-compose.yml` runs PostgreSQL 16 (persistent volume `postgres_data`), Redis 7 (persistent volume `redis_data`), and self-hosted LiveKit Server (`nirikshan-livekit`, pinned to immutable digest `sha256:25cd902de7cacbd5f1f779f6a6ac1eae20ba8f56b0935934ce6b0ab80d1e3d20` / `v1.13.11`, connected to `redis:6379` with `REDIS_PASSWORD`, exposing `7880/tcp`, `7881/tcp`, and `7882/udp`).

## 4. Media vs. Control Plane Separation

1. **Audio Media (LiveKit / WebRTC):** Browser microphone capture, Opus encoding, ICE/RTC transport, and remote audio subscription run exclusively over LiveKit (`ws://localhost:7880` + TCP `7881` / UDP `7882`).
2. **Application Control (FastAPI REST + WebSocket):** FastAPI owns session creation, state transitions, room provisioning, least-privilege token issuance, and lifecycle events (`call.created`, `call.connecting`, `call.participant.joined`, `call.active`, `call.muted`, `call.unmuted`, `call.ending`, `call.completed`, `call.failed`).
