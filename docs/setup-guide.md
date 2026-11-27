# Local Development Setup Guide

## 1. Prerequisites

- **Python**: 3.11+
- **Node.js & npm**: Node 20+ (verified on v26.4.0 / npm 12.2.0)
- **Git**: 2.x
- **Docker Desktop / Docker Engine with Compose v2**: Required to run PostgreSQL 16, Redis 7, and self-hosted LiveKit Server locally via `infrastructure/docker-compose.yml`

## 2. Environment Variables

Copy `.env.example` to `.env` at the repository root and set strong local development secrets before starting services:

```bash
cp .env.example .env
```

| Variable | Purpose | Example / Default |
| --- | --- | --- |
| `APP_NAME` | Service identifier | `nirikshan-voice-agent` |
| `APP_ENV` | Runtime environment (`development`, `test`, `production`) | `development` |
| `APP_VERSION` | Semantic version reported by health endpoints | `0.1.0` |
| `LOG_LEVEL` | Python logging threshold | `INFO` |
| `BACKEND_HOST` | Uvicorn bind host | `0.0.0.0` |
| `BACKEND_PORT` | Uvicorn bind port (`8000` default; set `8010` locally if `8000` is occupied) | `8000` |
| `CORS_ORIGINS` | Comma-separated allowed frontend origins (persistently includes `5173` and `5174`) | `http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174` |
| `VITE_APP_NAME` | Display title in frontend shell | `Nirikshan Voice Agent` |
| `VITE_API_BASE_URL` | Backend base URL loaded by Vite from root `.env` (`envDir: ".."`) | `http://localhost:8000` |
| `VITE_LIVEKIT_URL` | LiveKit signaling WebSocket URL for browser | `ws://localhost:7880` |
| `POSTGRES_USER` | PostgreSQL username (Compose) | `nirikshan` |
| `POSTGRES_PASSWORD` | PostgreSQL password (Compose, required) | `replace_with_local_dev_password` |
| `POSTGRES_DB` | PostgreSQL database name (Compose) | `nirikshan_db` |
| `POSTGRES_HOST` | PostgreSQL host | `localhost` |
| `POSTGRES_PORT` | PostgreSQL exposed port | `5432` |
| `REDIS_HOST` | Redis host | `localhost` |
| `REDIS_PORT` | Redis exposed port | `6379` |
| `REDIS_PASSWORD` | Redis password (Compose & LiveKit, required) | `replace_with_local_redis_password` |
| `LIVEKIT_URL` | LiveKit URL used by FastAPI backend & returned to browser | `ws://localhost:7880` |
| `LIVEKIT_API_KEY` | LiveKit API key (never exposed to browser) | `replace_with_local_livekit_api_key` |
| `LIVEKIT_API_SECRET` | LiveKit API secret, min 32 chars (never exposed to browser) | `replace_with_local_livekit_api_secret_min_32_chars` |
| `ENABLE_DEV_TEST_PARTICIPANT` | Enables dev test-participant endpoint outside production (always forced disabled when `APP_ENV=production`) | `true` |
| `LIVEKIT_PORT` | LiveKit HTTP/WebSocket signaling port | `7880` |
| `LIVEKIT_RTC_TCP_PORT` | LiveKit WebRTC-over-TCP port | `7881` |
| `LIVEKIT_RTC_UDP_PORT` | LiveKit WebRTC UDP media mux port | `7882` |
| `LIVEKIT_NODE_IP` | Advertised ICE node IP for local Docker Desktop | `127.0.0.1` |

Never commit `.env` or real credentials.

## 3. Running Infrastructure (PostgreSQL, Redis & Self-Hosted LiveKit)

Launch Docker Desktop on Windows, then from the repository root:

```powershell
docker compose --env-file .env -f infrastructure/docker-compose.yml config --quiet
docker compose --env-file .env -f infrastructure/docker-compose.yml up -d --wait
docker compose --env-file .env -f infrastructure/docker-compose.yml ps
```

## 4. Running the Backend (FastAPI)

From `backend/`:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

> **Windows Note:** If Windows Application Control blocks direct `pip.exe` or `uvicorn.exe`, invoke tools via `.\.venv\Scripts\python.exe -m <module>`. If port `8000` is occupied on your host, run on `--port 8010` and set `VITE_API_BASE_URL=http://127.0.0.1:8010`.

Run backend tests:

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## 5. Running the Frontend (React + Vite + Tailwind + LiveKit)

From `frontend/`:

```powershell
npm install
npm run dev
```

Run frontend tests and build:

```powershell
npm test
npm run build
```

## 6. Two-Browser Audio Connectivity Test

1. Open `http://localhost:5173/` (Browser A) and click **Start Call**, granting microphone permission.
2. Click **Open Test Participant Tab** (or open `http://localhost:5173/?mode=test&callId=<CALL_ID>` in Browser B).
3. Click **Join as Test Participant** in Browser B and grant microphone permission.
4. Verify both tabs show `LiveKit Connection: connected`, `Local Mic Publishing: publishing`, and `Subscribed Remote Audio: 1`.
5. Test **Mute Microphone** / **Unmute Microphone** and **End Call**.
