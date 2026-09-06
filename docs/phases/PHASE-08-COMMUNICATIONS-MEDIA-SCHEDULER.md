# PHASE 8 — UNIVERSAL COMMUNICATIONS, MEDIA INTELLIGENCE & PERSISTENT SCHEDULER

## 1. Executive Summary

Phase 8 elevates J.A.R.V.I.S. from a local workstation tool operator to an **ambient executive assistant, communications hub, and multimedia conductor**. 

Adhering strictly to the foundational Claude architecture and the 120 Movie-JARVIS requirements:
- Inbound communications and web content are treated as **untrusted data** and cannot bypass security controls or execute system commands autonomously.
- Gated outbound mutations (`ACT`) require user confirmation callbacks before delivery.
- External credentials (OAuth tokens, refresh keys) are encrypted on disk via **Windows DPAPI**.
- When the `PersistentScheduler` triggers, it creates a canonical `Mission` within `MissionStore`, maintaining a single unified execution state across the system.

---

## 2. Architectural Subsystems Implemented

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                            PERSISTENT SCHEDULER                             │
│       (Trigger: ONCE / INTERVAL / CRON, Reboot & Misfire Recovery)          │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       │ Instantiates on Trigger
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                           CANONICAL MISSION STORE                           │
│        (Persists Mission & Step DAG to data/missions/{mission_id}.json)     │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       │ Executes via PlanExecutor
                                       ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                         PERSONAL ACTIVITY SUPERVISOR                        │
│                   (Capability & Policy Authorization Matrix)                │
├──────────────────────────────────────┬──────────────────────────────────────┤
│       COMMUNICATION PROVIDERS        │            MEDIA PROVIDERS           │
│   • GmailProvider (OAuth2 REST API)  │   • SpotifyProvider (Connect API)    │
│   • OutlookProvider (MSAL Graph API) │   • YouTubeProvider (Browser Auto)   │
│   • WhatsAppProvider (Deep-link/Obs) │   • SystemMediaProvider (OS Session) │
│   • TelegramProvider & DiscordProv   │                                      │
├──────────────────────────────────────┴──────────────────────────────────────┤
│                       CONTACT & RELATIONSHIP GRAPH                          │
│     (Alias Resolution: 'Appa' -> Father, WhatsApp +919876543210)            │
├─────────────────────────────────────────────────────────────────────────────┤
│                    WINDOWS DPAPI CREDENTIAL VAULT                           │
│               (data/security/credentials.vault - Encrypted)                 │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Subsystem Specifications

### 3.1 Secure Credential Vault (`jarvis/core/credentials.py`)
- **Windows DPAPI Integration**: Uses `win32crypt.CryptProtectData` to bind stored OAuth tokens to the user profile and machine hardware. Falls back cleanly to local Fernet encryption when testing outside Windows.
- **Provider Isolation**: Manages tokens per provider (`spotify`, `gmail`, `outlook`, `telegram`, etc.).
- **Automatic Silent Refresh**: Exposes `get_valid_credential()` which detects token expiration and triggers registered refresh hooks automatically.
- **Secret Redaction & Masking**: Custom `__repr__` and `__str__` implementations on `ProviderCredential` mask `access_token` and `refresh_token` as `'***'`, preventing accidental plaintext leakage into logs, exceptions, and debug traces.

### 3.2 Contact & Relationship Graph (`jarvis/core/contacts.py`)
- **Canonical Model**: `Person`, `ContactChannel` (phone, WhatsApp, email, Discord, Telegram), `ChannelType`, and `aliases`.
- **Ambiguity Detection**: Returns explicit candidate lists requiring clarification if multiple contacts match, preventing dangerous guesswork.
- **Natural Language Matching**: Supports exact aliases ("Appa", "Mom"), relationships ("father", "mother"), and fuzzy matching.

### 3.3 Universal Communication Providers (`jarvis/runtime/communications.py`)
- **Inherits ActivityProvider**: Extends Phase 7 provider framework.
- **GmailProvider**: Google Workspace / Gmail API abstraction.
- **OutlookProvider (Microsoft Graph & MSAL)**:
  - Supports `READ`, `SEARCH`, `SUMMARIZE`, `DRAFT`, and `ACT`.
  - Fully integrated with `CredentialStore` to load Graph OAuth tokens dynamically without hardcoded secrets.
  - Honors auth lifecycle: `DISCONNECTED`, `AUTHENTICATED`, `EXPIRED`, `REVOKED`.
  - Isolated failure handling: If credentials are absent or expired, provider remains disconnected without halting daemon startup.
- **Capability Gating**:
  - `READ`, `SEARCH`, `SUMMARIZE`, `DRAFT`: Autonomous (`ALLOW`).
  - `ACT` (sending emails or messages): Gated (`CONFIRM_REQUIRED`).
- **Prompt Injection Defense**: Inbound messages are treated as untrusted data blocks and cannot inject system directives or bypass confirmation gating.

### 3.4 Media Intelligence Framework (`jarvis/runtime/media.py`)
- **Canonical Media Actions**: `SEARCH`, `PLAY`, `PAUSE`, `RESUME`, `STOP`, `NEXT`, `PREVIOUS`, `VOLUME`, `NOW_PLAYING`.
- **Spotify Provider**: Connects to active devices; enforces state verification so success is only reported if playback actually begins. Handles "no active device" gracefully with actionable user prompts.
- **YouTube Provider**:
  - Honest capability reporting via `YouTubeSessionStatus` (`AVAILABLE`, `UNAVAILABLE`, `REQUIRES_BROWSER_SESSION`).
  - Supports browser-backed playback actions: `SEARCH`, `OPEN`, `PLAY`, `PAUSE`, `RESUME`, `SEEK`, `NOW_PLAYING`.
  - State verification: Inspects session state and verifies browser dispatch before reporting success.
  - Safe error recovery when browser session is closed or unavailable.

### 3.5 Persistent Scheduler & MissionStore Convergence (`jarvis/runtime/scheduler.py`)
- **Atomic Persistence**: Schedules saved to `data/schedules/{schedule_id}.json`.
- **Misfire & Reboot Recovery**: Recovers missed jobs after machine sleep or reboot according to `MisfirePolicy.RUN_ONCE` or `MisfirePolicy.SKIP`.
- **MissionStore Convergence**: When a schedule fires, it constructs and checkpoints a canonical `Mission` with `MissionStep` DAG in `MissionStore`, maintaining task-queue single source of truth.

---

## 4. Proactivity & EventBus Integration

- The `ProactivityEngine` subscribes to `scheduler.triggered` and communication activity events.
- Inbound low-priority emails remain visual HUD feeds in `GAMING` or `CODING` mode; critical alerts (hardware alarms, urgent triggers) interrupt audibly via `VoicePipeline.speak()`.

---

## 5. Known Limitations & Manual Windows Verification Notes

1. **Live Microsoft Graph OAuth Authorization**: Automated test suites use mock Graph API structures and loopback verification. Connecting real Outlook/Office 365 accounts requires entering client credentials in Windows Settings or `.env` and completing live browser OAuth approval.
2. **Live Google OAuth Authorization**: Connecting real Gmail accounts requires user-provided client secrets and completing the one-time browser OAuth consent flow.
3. **Live Spotify Connect Execution**: Automated tests verify device failure gating and playback state transitions with mocked devices. Controlling real music playback requires an active Spotify Connect desktop or speaker device authenticated with a Spotify Premium account.
4. **WhatsApp Desktop**: Operates safely via Windows toast observation (`OBSERVE`), message drafting (`DRAFT`), and deep-link generation (`ACT`), preventing WhatsApp account bans associated with unofficial reverse-engineered protocols.
5. **Windows Notification Listener**: Live capture of background notifications requires appropriate Windows notification access permissions enabled in system settings.
6. **Media Context & Multi-Day Recall**: Deep natural language recall across multi-day listening habits ("Play what I listened to yesterday") remains a foundational capability converging with episodic memory in Phase 9/10.
