# Phase Status

## Phase 0 — Project Foundation & Architecture Setup
**Status:** PASS (approved)

## Phase 1 — Browser Call Initiation and Real-Time Audio Connection
**Status:** AWAITING FORMAL REVIEW (all automated regression, security, configuration, and physical two-browser connectivity tests verified; not yet marked formally approved pending user review)

### Verified Configuration & Physical Testing

1. **Infrastructure (`infrastructure/docker-compose.yml`)**
   - PostgreSQL 16 (`postgres:16-alpine`), Redis 7 (`redis:7-alpine`), and LiveKit Server (`livekit/livekit-server@sha256:25cd902de7cacbd5f1f779f6a6ac1eae20ba8f56b0935934ce6b0ab80d1e3d20`, `v1.13.11`) verified running simultaneously and `healthy` on independently started Docker Desktop.
   - `docker compose --env-file .env -f infrastructure/docker-compose.yml config --quiet` exited `0`.
2. **Persistent Local Configuration**
   - `frontend/vite.config.ts` configured with `envDir: ".."` so Vite loads `VITE_*` variables directly from the root `.env` without temporary shell environment variables.
   - `CORS_ORIGINS` persistently supports `http://localhost:5173`, `http://127.0.0.1:5173`, `http://localhost:5174`, and `http://127.0.0.1:5174` in both `backend/app/config.py`, `.env.example`, and local `.env`.
   - Local `.env` points `BACKEND_PORT=8010` and `VITE_API_BASE_URL=http://127.0.0.1:8010` to match the active host backend port (host port `8000` is occupied by unrelated process PID `15428`).
3. **Physical Manual Testing & Second-Call Participant Investigation**
   - User completed physical two-browser audio test (PostgreSQL, Redis, LiveKit, Browser A + Browser B physical mic/speakers, mute/unmute, sequential calls, `COMPLETED` backend state).
   - Inspected live session record `call_2dffaf536f85`: the two `Test Participant (Dev)` entries correspond to two distinct joins on the same call (`test-call_2dffaf536f85-e005e4` joined `13:14:51Z`, left `13:16:43Z`, `muted=true`; `test-call_2dffaf536f85-5504c3` joined `13:16:48Z`, ended `13:17:23Z`, `muted=false`) — confirming intentional historical participant retention rather than duplicate registration or Call 1 leakage.
4. **Automated Regression & Build Results**
   - Backend `pytest -v`: `17 passed, 0 failed, 0 skipped` (`1.85s`).
   - Frontend `npm test` (`vitest run`): `5 passed, 0 failed, 0 skipped` (`2.95s`).
   - Frontend `npm run build` (`tsc -b && vite build`): passed (`2.50s`).
   - Live Playwright sequential-call E2E on `http://localhost:5174/`: verified `API: ok (0.1.0)`, `call_e10081028628` -> `COMPLETED`, `call_56803d5a822d` -> `COMPLETED`, `0` console errors, `0` page errors.

### Known Limitations

1. **In-Memory Session Store:** `InMemorySessionStore` retains call sessions only for the lifetime of the running backend process (database persistence is deferred to a later phase).
2. **Historical Participant Rows:** `CallResponse.participants` retains disconnected test-participant records for audit history on the same `call_id`, so leaving and rejoining the same call displays multiple disconnected entries after teardown.
3. **Host Port 8000 Conflict:** Unrelated host process PID `15428` listens on `127.0.0.1:8000`; local `.env` uses `8010` (`VITE_API_BASE_URL=http://127.0.0.1:8010`).
4. **Main Bundle Size:** `vite build` reports a Rollup chunk-size warning (`840.37 kB` JS bundle) due to `livekit-client`.

---

## Phase 2 — Real-Time Audio Capture
**Status:** IMPLEMENTATION & AUDIT COMPLETE (Milestones 1, 2A, 2B Gate A/B/C, 2C, and 2D complete; awaiting formal Phase 2 approval before Phase 3)

- **Milestone 1 (Audio Ingestion Foundation & Frame Contract):** **APPROVED AND CLOSED** (`58` Milestone 1 unit tests + `17` Phase 0/1 regression tests).
- **Milestone 2A (Config, Consumer Grants, `PcmFrameChunker`, PCM S16LE & 20 ms Framing):** **APPROVED AND CLOSED** (`88 passed, 0 failed, 0 skipped` across Milestone 2A, Milestone 1, Phase 1, and Phase 0 suites; `pip check` clean).
- **Recorded Conditions & Prerequisites Before Milestone 2B:**
  1. `resample_mono_s16le()` linear-interpolation fallback is strictly a non-production/degraded guard (`12 kHz -> 4 kHz` measured aliasing); native filtered LiveKit resampling (`AudioStream` / `AudioResampler`) is preferred.
  2. Unsigned `livekit_ffi.dll` is blocked on the bare Windows host by Smart App Control (`[WinError 4551]`, `VerifiedAndReputablePolicyState = 1`). Do **not** disable Windows security controls.
  3. Live native LiveKit FFI runtime (`FfiClient.instance`, `rtc.Room.connect`, `rtc.AudioStream`) must be verified in an approved Linux Docker or WSL2 environment before **Milestone 2B** is authorized.
  4. Non-blocking minor improvements noted: explicit byte-order `memoryview` handling (e.g. `">h"`) and optional stateful resampler `flush()` support.
- **Milestone 2B, 2C & 2D:** Implemented and verified end-to-end (live Linux Docker + headless Chrome E2E, `106` host & Linux Docker backend tests, `6` frontend Vitest tests, `tsc -b && vite build`); see [phase2-final-audit.md](./phase2-final-audit.md).
- **Phase 3:** **NOT STARTED** (awaiting formal Phase 2 closure and explicit authorization).
