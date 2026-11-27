# Project Roadmap

This project follows a strictly gated, multi-phase delivery plan. Work on any subsequent phase begins only after explicit sign-off on the current phase.

## Phase 0 — Project Foundation & Architecture Setup (Completed)
- Workspace & hardware audit, modular repository skeleton, `.env.example`, `.gitignore`.
- Minimal React + Vite + TypeScript + Tailwind CSS shell & FastAPI `/health` + `/api/v1/health`.
- Docker Compose PostgreSQL 16 and Redis 7 with persistent volumes and health checks.

## Phase 1 — Browser Call Initiation and Real-Time Audio Connection (Completed — Pending Approval)
- Self-hosted LiveKit server added to `infrastructure/docker-compose.yml` wired to existing Redis.
- Backend call lifecycle REST API (`/api/v1/calls`), state machine, least-privilege LiveKit JWT token service, and WebSocket application events.
- Frontend `LiveCall` console with microphone capture, LiveKit audio publish/subscribe, real track mute/unmute, end-call cleanup, and development-only second test participant mode.
- Verified with backend `pytest` (14 passed), frontend `vitest` (4 passed), production build, and live two-browser Playwright WebRTC integration test.

## Phase 2 — Real-Time Audio Capture & Media Pipeline (Proposed Next)
- Server-side LiveKit room audio subscription/capture boundary for downstream speech recognition and acoustic processing.
- Audio framing, buffering, and streaming pipeline integration without altering Phase 1 call lifecycle guarantees.

## Phase 3 — ASR, Language Orchestration & Paralinguistic Acoustic Emotion Detection
- Streaming ASR, dialogue orchestration, TTS response pipeline, and `WavLM Base+` acoustic emotion inference decoupled from transcript sentiment.

## Phase 4 — Safety, Compliance Guardrails & Human Escalation
- Distress/compliance policy engine (`app/safety/`), live human operator handoff, and private S3-compatible call recording storage (`app/storage/`).

## Phase 5 — Telephony, Database Persistence & Multi-Call Concurrency
- PostgreSQL/SQLAlchemy persistence layer, telephony provider abstraction (Exotel candidate subject to verification), and horizontal multi-call scaling.
