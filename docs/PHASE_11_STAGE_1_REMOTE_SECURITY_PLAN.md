# Stage 1 Implementation Plan: Remote Security, Pairing & Network Architecture
**Document**: `docs/PHASE_11_STAGE_1_REMOTE_SECURITY_PLAN.md`  
**Milestone**: Phase 11 — Productization: Windows + Android Remote Client  
**Stage**: Stage 1 — Backend Remote Network & Security Hardening  
**Status**: DRAFT FOR APPROVAL (No code modified)

---

## 1. Executive Summary & Objective

The objective of **Stage 1** is to evolve the JARVIS API server and runtime configuration from a development-centric loopback service into an enterprise-grade, secure, remotely accessible host for the upcoming Android client (and remote HUD instances), while strictly preserving all verified core invariants.

### Key Architectural Principles
1. **Zero-Trust Remote Model**: Local loopback (`127.0.0.1`) remains seamless for desktop UI development; any external or LAN interface (`0.0.0.0` or specific IP) enforces strict authentication, origin checks, and device pairing.
2. **Absolute Separation of AI Secrets**: Provider API keys (Groq, Mistral, Gemini, ElevenLabs) are **never** shared, sent, or exposed to the client. Client authentication uses dedicated, server-minted, short-lived session tokens derived from an explicit pairing handshake.
3. **Strict Invariant Guarantees**: Exactly 1 `AgentCore`, exactly 1 `VoicePipeline`, exactly 1 physical microphone capture loop, 67 canonical tools, authoritative `ReasoningEngine`, local OpenWakeWord, and **zero** modifications to the 7 frozen files.

---

## 2. Configurable Bind Host & Network Topologies

### Configuration Parameters
- **`JARVIS_API_HOST`**:
  - **Default**: `"127.0.0.1"` (Secure by default; only local applications can connect).
  - **LAN Mode**: `"0.0.0.0"` or explicit LAN interface IP (e.g. `"192.168.1.150"`).
  - **Constraint**: `0.0.0.0` will **never** be the default.
- **`JARVIS_API_PORT`**:
  - Default: `8765`.
- **`JARVIS_REMOTE_ACCESS_ENABLED`**:
  - Default: `false`. If `false` and host is set to `0.0.0.0`, the server refuses to bind to non-loopback addresses or logs an explicit fatal misconfiguration warning.

### Threat Models & Boundary Definitions
1. **Localhost Mode (`127.0.0.1`)**:
   - Threat Model: Local machine processes.
   - Behavior: Local desktop HUD (Tauri / Vite) connects over loopback. If authentication is not explicitly configured (`JARVIS_API_AUTH_ENABLED=false`), local connections operate with low friction.
2. **LAN Mode (e.g., Home Wi-Fi `192.168.x.x`)**:
   - Threat Model: Other devices, family members, or compromised IoT hardware on the same Wi-Fi subnet.
   - Defense: Explicit pairing flow, client authentication tokens required on all non-public endpoints and WebSockets, CORS origin validation, and rate limiting on pairing attempts.
3. **Public Internet / WAN**:
   - **Status: UNSUPPORTED DIRECTLY**.
   - Threat Model: Port scanning, brute-force attacks, eavesdropping, man-in-the-middle (MitM) credential theft.
   - Directive: Port 8765 **must never** be port-forwarded directly to the public internet without a reverse proxy (e.g., Cloudflare Tunnel, Tailscale, WireGuard VPN, or Nginx with TLS termination). No UPnP or automatic firewall punching will ever be implemented.

---

## 3. Device Pairing & Authentication Architecture

### Credential Segregation
```
┌────────────────────────────────────────────────────────┐
│                   Desktop JARVIS Host                  │
│                                                        │
│  [Provider Keys in .env: Groq, Gemini, ElevenLabs]     │
│                     │ (NEVER EXPOSED)                  │
│                     ▼                                  │
│  [Device Registry: data/auth/paired_devices.json]      │
│  [Pairing Manager: 6-digit rolling code / QR code]     │
│  [Session Store: Short-lived HMAC session tokens]      │
└───────────────▲────────────────────────▲───────────────┘
                │ Pairing Handshake      │ Authenticated REST / WS
                │ (One-time code)        │ (Bearer Session Token)
┌───────────────┴────────────────────────┴───────────────┐
│              Future Android Client                     │
│                                                        │
│  Stores ONLY: device_id, client_token (AES encrypted) │
│  Has ZERO access to LLM / TTS / STT provider keys      │
└────────────────────────────────────────────────────────┘
```

### Pairing Flow (Step-by-Step)
1. **Initiation on Host**:
   - User enables pairing on Desktop (via CLI command or Desktop HUD Settings panel: *"Pair New Device"*).
   - Server generates a cryptographically secure 6-digit PIN (or QR code payload containing `{host, port, pairing_secret, expires_at}`) valid for **120 seconds**.
   - Maximum 3 failed attempts before code invalidation and 5-minute lockout.
2. **Client Submission (`POST /api/auth/pair`)**:
   - Client sends:
     ```json
     {
       "device_name": "Pixel 8 Pro",
       "device_id": "uuid-v4-client-generated",
       "pairing_code": "481920",
       "client_public_key": "..." (optional for asymmetric exchange)
     }
     ```
3. **Validation & Registration**:
   - Server validates code in constant time (`hmac.compare_digest`).
   - Generates a permanent `device_secret` (high entropy 32-byte hex) saved to `data/auth/paired_devices.json`.
   - Issues a short-lived `access_token` (JWT or HMAC-signed bearer token, 1-hour expiry) and `refresh_token` (30-day expiry).
4. **Revocation & Management**:
   - Host can view all registered devices via `GET /api/auth/devices` (requires host authorization).
   - Host can revoke any device instantly via `POST /api/auth/revoke { "device_id": "..." }`, which immediately invalidates all active sessions for that device.
5. **No Credential Leakage**:
   - Authentication tokens, pairing codes, and refresh tokens are strictly masked in all logging (`logger.info("Pairing successful for device %s", device_name)`).

---

## 4. REST Authentication Specification

### Route Classification

| Endpoint | Method | Access Level | Description |
| :--- | :--- | :--- | :--- |
| `/api/health` | GET | **Public** | Lightweight liveness probe (returns `{ "ok": true, "message": "JARVIS online" }`). No internal system data or state exposed. |
| `/api/auth/pair` | POST | **Public (Rate-Limited)** | One-time device registration endpoint using active pairing PIN. |
| `/api/auth/refresh` | POST | **Public (Token-Gated)** | Exchange valid `refresh_token` + `device_id` for a new short-lived `access_token`. |
| `/api/status` | GET | **Protected** | Requires valid `Bearer <access_token>`. Returns pipeline state & engine details. |
| `/api/devices` | GET | **Protected** | Requires valid `Bearer <access_token>`. Lists hardware audio devices. |
| `/api/settings` | GET/PATCH | **Protected** | Requires valid `Bearer <access_token>`. Runtime config snapshot / modification. |
| `/api/restart` | POST | **Protected** | Requires valid `Bearer <access_token>`. Restarts pipeline. |
| `/api/system/metrics`| GET | **Protected (LAN) / Public (Loopback)** | Hardware telemetry (CPU/RAM/Battery). Public only on `127.0.0.1`. |
| `/api/memory/*` | GET | **Protected** | Requires valid `Bearer <access_token>`. Memory queries. |
| `/api/speak` | POST | **Protected** | Requires valid `Bearer <access_token>`. Trigger TTS. |
| `/api/chat` | POST | **Protected** | Requires valid `Bearer <access_token>`. Text command execution. |
| `/api/interrupt` | POST | **Protected** | Requires valid `Bearer <access_token>`. Interrupt audio. |
| `/api/wake-words` | GET | **Protected** | Requires valid `Bearer <access_token>`. Active wake words list. |

### Error Responses
- Missing token: `401 Unauthorized` with `{"ok": false, "error": "missing_token", "message": "Authentication required"}`
- Expired token: `401 Unauthorized` with `{"ok": false, "error": "token_expired", "message": "Token expired, please refresh"}`
- Invalid/revoked token: `401 Unauthorized` with `{"ok": false, "error": "invalid_token", "message": "Invalid authentication credentials"}`
- Rate-limited pairing attempt: `429 Too Many Requests`

---

## 5. WebSocket Authentication Specification

### Connection & Handshake Architecture
- **Route**: `GET /ws`
- **Mechanism**:
  1. **Query Parameter Handshake**: `ws://<host>:8765/ws?token=<access_token>&device_id=<id>&label=AndroidClient`
  2. **Alternative Initial Message Handshake**: For clients unable to pass query tokens securely, allow connection with immediate 5-second auth window where the client must emit `{"type": "auth", "token": "..."}` as the first frame before receiving any telemetry or sending commands.
- **Verification Logic**:
  1. If token is invalid or device is revoked:
     - Send WS error frame: `{"type": "error", "code": "unauthorized", "message": "Authentication failed"}`
     - Immediately close WebSocket with standard close code `4001` (Unauthorized).
     - No telemetry or event bus data is broadcast to this connection.
  2. If token is valid:
     - Register client in `WSHub` with authenticated device metadata.
     - Emit welcome event and initial telemetry snapshot.
- **Token Expiry during Active Session**:
  - Long-lived WebSockets periodically re-verify token validity (e.g. every 15 minutes) or require refresh re-auth frame, preventing zombie connections from revoked devices.

---

## 6. CORS & CSP Hardening

### CORS Specification
- **Rule**: `allow_origins=["*"]` is strictly **forbidden** when `JARVIS_REMOTE_ACCESS_ENABLED=true` or in production.
- **Configurable Origins (`JARVIS_API_CORS_ORIGINS`)**:
  - Default:
    ```json
    [
      "tauri://localhost",
      "http://localhost:1420",
      "http://localhost:5173",
      "http://127.0.0.1:1420",
      "http://127.0.0.1:5173"
    ]
    ```
  - Mobile Apps: Native Android apps using native HTTP/WebSocket libraries (OkHttp / Ktor) do not enforce browser CORS. However, if Android utilizes a WebView or PWA client, the origin (e.g., `https://jarvis.android` or custom scheme) must be explicitly listed.
  - Allowed Headers: `["Authorization", "Content-Type", "X-Device-ID"]`.
  - Allowed Methods: `["GET", "POST", "PATCH", "OPTIONS"]`.

### Content Security Policy (CSP) Review
- Existing Desktop HUD CSP in `ui/src-tauri/tauri.conf.json`:
  ```
  default-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-src 'self'; connect-src 'self' ws://localhost:8765 http://localhost:8765 ws://127.0.0.1:8765 http://127.0.0.1:8765; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; img-src 'self' data: https:;
  ```
- **Analysis**:
  - The CSP is tightly scoped to localhost (`ws://localhost:8765`, `ws://127.0.0.1:8765`).
  - It does **not** allow arbitrary external origins.
  - For remote desktop HUD instances connecting to a LAN server, a configurable CSP template will be supported without weakening base security (e.g., dynamically injecting the user-specified server IP in development builds).
  - No `unsafe-eval` is used or permitted.

---

## 7. Proposed Configuration Variables

| Variable Name | Type | Default Value | Description |
| :--- | :--- | :--- | :--- |
| `JARVIS_API_HOST` | `string` | `"127.0.0.1"` | Bind address. Must be explicitly changed to `0.0.0.0` for LAN access. |
| `JARVIS_API_PORT` | `int` | `8765` | TCP port for HTTP and WebSocket. |
| `JARVIS_REMOTE_ACCESS_ENABLED` | `bool` | `false` | Master gate for non-loopback network access. |
| `JARVIS_API_AUTH_ENABLED` | `bool` | `true` (when remote) / `false` (dev localhost default if empty) | Enforces authentication check on all non-public endpoints. |
| `JARVIS_API_TOKEN` | `string` | `""` | Static master API token (optional fallback). |
| `JARVIS_AUTH_SECRET_KEY` | `string` | `""` (auto-generated) | Cryptographic key used to sign session tokens. Auto-generated and stored in `data/auth/` if empty. |
| `JARVIS_TOKEN_EXPIRE_MINUTES` | `int` | `60` | Lifespan of short-lived session access tokens. |
| `JARVIS_PAIRING_CODE_TIMEOUT_S`| `int` | `120` | Timeout window for 6-digit device pairing codes. |
| `JARVIS_API_CORS_ORIGINS` | `list` | `["tauri://localhost", ...]` | Allowed HTTP/WS origins. |

---

## 8. Android Client Protocol Compatibility

The protocol is architected to support future Android phases seamlessly:
1. **Discovery & Pairing**:
   - Android client prompts for Host IP + Port (or scans LAN mDNS if enabled).
   - User inputs 6-digit PIN displayed on Desktop.
   - Client stores `device_id` and `refresh_token` in Android Keystore / EncryptedSharedPreferences.
2. **Session Lifecycle & Reconnect**:
   - Connection state machine: `DISCONNECTED` -> `CONNECTING` -> `AUTHENTICATING` -> `CONNECTED` -> `RECONNECTING`.
   - Exponential backoff with jitter on network transitions (Wi-Fi to Cellular to Wi-Fi).
   - Client pings every 15s; server drops silent connections after 30s (`ws_ping_timeout`).
3. **Telemetry & Interaction**:
   - Real-time event streams: `pipeline.state`, `pipeline.audio_energy`, `pipeline.transcript`, `agent.response`, `system.stats`.
   - Text commands via WS frame `{"type": "chat", "data": {"text": "..."}}` or REST `POST /api/chat`.
   - Audio streaming (Phase 4): Dedicated binary WebSocket channel or chunked Opus/PCM upload endpoint for remote voice ingestion.

---

## 9. Backward Compatibility & Localhost Operation

- When running locally (`127.0.0.1`) without remote access enabled, the desktop experience remains 100% frictionless.
- Existing tests (`tests/test_real_world_remediation.py`, `tests/test_phase10_2_31_production_hardening.py`) pass without needing to configure or supply authentication tokens.
- Desktop HUD (Tauri/Vite) automatically connects to `ws://127.0.0.1:8765/ws`.

---

## 10. Architectural Invariants Checklist

The implementation of Stage 1 will strictly uphold all core invariants:
- [x] **Single AgentCore**: Exactly 1 `AgentCore` instance managed by `JARVISLauncher` and shared with FastAPI.
- [x] **Single VoicePipeline**: Exactly 1 `VoicePipeline` instance; no duplicate capture loops or competing tasks.
- [x] **Single Microphone Capture Stream**: Physical microphone remains exclusively controlled by the singleton `VoicePipeline`.
- [x] **Authoritative ReasoningEngine**: All commands (`/api/chat` and WS `chat`) route through the existing `ReasoningEngine` and `ToolDispatcher`.
- [x] **Canonical 67 Tools**: Zero tools added, removed, or modified.
- [x] **Local OpenWakeWord**: Preserved without Picovoice dependencies.
- [x] **Zero Frozen File Modifications**:
  - `voice/stt.py` (UNTOUCHED)
  - `voice/wake_word.py` (UNTOUCHED)
  - `ui/presence.py` (UNTOUCHED)
  - `ui/public/three.min.js` (UNTOUCHED)
  - `ui/public/jarvis-core.html` (UNTOUCHED)
  - `ui/jarvis-core.html` (UNTOUCHED)
  - `ui/src/scripts/hologram_visualizer.js` (UNTOUCHED)

---

## 11. Files Impact Analysis

### Files That Would Change (When Stage 1 is Executed)
1. `core/api_config.py` — Add new configuration fields: `remote_access_enabled`, `auth_secret_key`, `token_expire_minutes`, `pairing_code_timeout_s`. Ensure secure defaults.
2. `api/auth.py` — Implement pairing manager, device registry, short-lived token generation, revocation checks, and timing-safe verification.
3. `api/server.py` — Wire updated authentication middleware, route registration, and bind-host validation logic.
4. `api/routes/system.py` — Add `/api/auth/pair`, `/api/auth/refresh`, `/api/auth/devices`, `/api/auth/revoke` endpoints. Keep `/api/health` public.
5. `api/routes/voice.py` — Ensure WebSocket handshake validates session tokens and gracefully closes unauthorized sockets with code `4001`.
6. `.env.example` — Document new configuration variables with secure default documentation.

### Files That Must Remain Untouched
- `voice/stt.py`
- `voice/wake_word.py`
- `ui/presence.py`
- `ui/public/three.min.js`
- `ui/public/jarvis-core.html`
- `ui/jarvis-core.html`
- `ui/src/scripts/hologram_visualizer.js`
- All files in `agent/tools/` (67 canonical tools)
- `agent/core.py`, `agent/dispatcher.py`, `reasoning/`
- All files in `android/` (until Android stages)

---

## 12. Comprehensive Stage 1 Testing Plan

A dedicated test suite `tests/test_phase11_stage1_security.py` will validate:
1. **Default Localhost Binding**: Verify default host is `127.0.0.1` and `remote_access_enabled` is `false`.
2. **Localhost Backward Compatibility**: Verify local requests succeed without credentials when auth is in dev mode.
3. **LAN Enforcement**: When `remote_access_enabled=true` or host is `0.0.0.0`, verify all protected endpoints strictly reject unauthenticated requests (`401 Unauthorized`).
4. **Public Endpoint Liveness**: Verify `/api/health` responds `200 OK` without any auth credentials.
5. **Pairing Handshake**:
   - Generate pairing code.
   - Submit valid code -> receive `access_token` and `refresh_token`.
   - Submit invalid code -> rejected with `401/400`.
   - Submit expired code (>120s) -> rejected.
6. **Token Expiration & Refresh**:
   - Access endpoint with valid token -> `200 OK`.
   - Access endpoint with expired token -> `401 Unauthorized` with `token_expired`.
   - Refresh token exchange -> receive new `access_token`.
7. **Device Revocation**: Revoke device ID -> subsequent requests with previously valid tokens fail immediately.
8. **WebSocket Authentication**:
   - Connect with valid token -> `welcome` event received.
   - Connect with invalid/missing token -> closed with code `4001`.
9. **CORS Enforcement**:
   - Request with allowed origin (`tauri://localhost`) -> allowed headers returned.
   - Request with disallowed origin (`http://malicious-site.com`) -> rejected/disallowed.
10. **Zero Credential Leakage**:
    - Audit log outputs to ensure no tokens, keys, or pairing codes appear in stdout or log files.
11. **Regression Check**:
    - Re-run `pytest tests/test_real_world_remediation.py` (8/8).
    - Re-run `pytest tests/test_phase10_2_31_production_hardening.py` (27/27).
