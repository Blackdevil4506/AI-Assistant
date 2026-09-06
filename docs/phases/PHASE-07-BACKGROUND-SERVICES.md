# PHASE 7 — BACKGROUND SERVICES, PROACTIVE INTELLIGENCE & PERSONAL ACTIVITY SUPERVISOR

## 1. Executive Summary

Phase 7 establishes JARVIS's continuous ambient awareness, background daemon lifecycle, and proactive agency without compromising safety or regressing earlier capabilities.

In Movie-JARVIS lore, J.A.R.V.I.S. is not a passive request-response bot; he continuously monitors the workshop, suits, system telemetry, and inbound communications, proactively offering advice, warnings, and contextual assistance without requiring explicit prompts. Phase 7 implements the architectural substrate to support this ambient intelligence safely on Windows.

---

## 2. Architectural Topology & Components

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                       JARVIS DAEMON / SERVICE LIFECYCLE                     │
│                    (JARVISDaemon, SingleInstanceLock, PID)                  │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌───────────────────────────┐         ┌─────────────────────────────────┐  │
│  │   SystemHealthSupervisor  │         │   PersonalActivitySupervisor    │  │
│  │  • RAM, CPU, Disk, Battery│         │  • Dynamic ActivityProvider API │  │
│  │  • USB / Drives, Network  │         │  • Capability & Policy Matrix   │  │
│  │  • Windows OS Health      │         │  • Windows Notifications Prov   │  │
│  └─────────────┬─────────────┘         └────────────────┬────────────────┘  │
│                │                                        │                   │
│                │  system.* events                       │  activity.*       │
│                ▼                                        ▼                   │
│  ═════════════════════════════════════════════════════════════════════════  │
│                          CENTRAL ASYNC EVENTBUS                             │
│  ═════════════════════════════════════════════════════════════════════════  │
│                ▲                                        │                   │
│                │ security.finding                       ▼                   │
│  ┌─────────────┴─────────────┐         ┌─────────────────────────────────┐  │
│  │      SecurityCoPilot      │         │        ProactivityEngine        │  │
│  │  • Non-blocking Scans     │         │  • Importance: LOW/NORM/IMP/CRIT│  │
│  │  • Process & Port Monitor │         │  • Context: CODING/GAMING/etc.  │  │
│  │  • Tamper-Evident Audit   │         │  • Interruption Gating          │  │
│  └───────────────────────────┘         └────────┬──────────────┬─────────┘  │
│                                                 │              │            │
│                                                 ▼              ▼            │
│                                            Voice Alert     HUD Canvas       │
│                                            (JARVIS TTS)   (Tauri Broadcast) │
├─────────────────────────────────────────────────────────────────────────────┤
│                         CANONICAL MISSION STORE                             │
│                  (data/missions/{mission_id}.json)                          │
│  • Atomic Checkpointing  • Step Dependencies  • Crash Recovery on Startup   │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Subsystem Specifications

### 3.1 Canonical Mission Store (`jarvis/core/missions.py`)
- **Mission Contract**: Defined by `Mission`, `MissionStep`, and `MissionStatus` (`DRAFT`, `PENDING`, `RUNNING`, `PAUSED`, `BLOCKED`, `COMPLETED`, `FAILED`, `CANCELLED`).
- **Atomic File Persistence**: Checkpoints saved to `data/missions/{mission_id}.json` using temporary file writes followed by `os.replace` for corruption resistance.
- **Dependency Graph**: Steps validate prerequisites before transitioning to execution.
- **Reboot Recovery**: `store.recover_on_startup()` inspects interrupted active missions upon JARVIS initialization, logging interruptions and recording recovery timestamps (`resumed_at`).

### 3.2 System Health Supervisor (`jarvis/runtime/system_health.py`)
- **Observation Loop**: Periodic non-blocking telemetry probe (`psutil` / Windows APIs).
- **Normalized Classification**:
  - `system.battery.low`: Emitted when on battery and charge < 20%.
  - `system.ram.high`: Emitted when RAM utilization exceeds 90%.
  - `system.disk.low`: Emitted when free disk space falls below 10%.
  - `system.network.changed`: Emitted when connection status shifts between connected/disconnected.
  - `system.usb.connected`: Emitted when external disks/USB drives are attached.
  - `system.health.status`: Emitted periodically for general telemetry updates.
- **Safety**: Purely observational; does not execute dangerous system changes directly.

### 3.3 Personal Activity Supervisor (`jarvis/runtime/activity_supervisor.py`)
- **Generic Provider Framework**: Abstraction `ActivityProvider` decoupled from any specific proprietary app.
- **Explicit Capabilities**:
  - `OBSERVE`: Passive telemetry or notification listening.
  - `READ`: Querying past message or activity history.
  - `SEARCH`: Querying activity index.
  - `SUMMARIZE`: Condensing communications.
  - `DRAFT`: Preparing responses or actions without sending.
  - `ACT`: Active sending or executing operations.
  - `NOTIFY`: Dispatching outward alerts.
- **Granular Policy Matrix**:
  - `ALLOW`: Permitted automatically.
  - `CONFIRM_REQUIRED`: Blocked until explicit confirmation callback approves (default for `ACT`).
  - `DENY`: Hard rejection.
- **Windows Notifications**: `WindowsNotificationProvider` captures OS toasts and routes through the policy matrix before EventBus emission.

### 3.4 Proactivity Engine (`jarvis/runtime/proactivity.py`)
- **Importance Hierarchy**: `LOW`, `NORMAL`, `IMPORTANT`, `CRITICAL`.
- **User Activity Context**: `NORMAL`, `CODING`, `GAMING`, `STUDYING`, `PRESENTATION`, `IDLE`.
- **Interruption Policy**:
  - `PRESENTATION`: Silent. Only critical system stability failures may surface.
  - `GAMING` / `STUDYING`: Low and normal alerts suppressed. Important alerts sent to HUD silently. Critical alerts spoken.
  - `CODING`: Low alerts suppressed. Spoken interruption reserved for critical alerts.
  - `IDLE` / `NORMAL`: Important and critical alerts spoken.
- **Audible Output**: All spoken interruptions route strictly through `VoicePipeline.speak()`, respecting quiet mode and whisper settings.

### 3.5 Security Co-Pilot Foundation (`jarvis/runtime/security_copilot.py`)
- **Non-blocking Analysis**: Checks running processes and open listening ports against suspicious footprints.
- **Tamper-Evident Audit Logging**: Appends security detections and findings to `data/security_audit.log` with SHA-256 hash chaining.
- **Safety Gate Integration**: Observes and reports anomalies (`security.finding`); consequential actions require security policy verification.

### 3.6 Windows Background Service / Daemon (`jarvis/runtime/daemon.py`)
- **Single Instance Lock**: Enforced via PID file lock (`data/jarvis_daemon.pid`) to prevent duplicate processes.
- **Graceful Lifecycle**: Handles `SIGINT` / `SIGTERM` signals, gracefully unregistering and stopping services in order.
- **Service Installation Helper**: `create_windows_service_script()` generates a script for running JARVIS via Windows Task Scheduler or NSSM without silent unprompted elevation.

---

## 4. EventBus Schema Reference

| Event Name | Key Payload Fields | Description |
|:---|:---|:---|
| `system.battery.low` | `percent`, `power_plugged` | Emitted when battery charge drops below safety threshold |
| `system.ram.high` | `percent`, `used_gb`, `total_gb` | Emitted when RAM usage exceeds threshold |
| `system.disk.low` | `free_gb`, `percent` | Emitted when system drive space is depleted |
| `system.usb.connected` | `mountpoint`, `fstype` | Emitted when a new USB or external volume is mounted |
| `system.network.changed` | `connected` | Emitted when host network connectivity state changes |
| `activity.event` | `provider`, `title`, `content` | Emitted when an activity provider captures permitted input |
| `proactivity.alert` | `title`, `message`, `importance`, `spoken` | Emitted when ProactivityEngine triggers an intervention |
| `security.finding` | `type`, `description`, `level` | Emitted when SecurityCoPilot discovers a suspicious condition |

---

## 5. Phase 6 HUD Integration

The Tauri frontend (`ui/src/scripts/app.js`) listens for:
- `proactivity.alert`: Renders tactical notification banners with severity styling (Cyan for Normal, Gold for Important, Red for Critical).
- `security.finding`: Logs security alerts to the tactical comms console.
- `activity.event`: Summarizes inbound ambient notifications.

---

## 6. Privacy & Security Model

1. **Explicit Boundaries**: Passive observation (`OBSERVE`) does not imply permission to store or announce.
2. **Zero Involuntary Exfiltration**: No communications or activity data are sent to external analytics or third-party servers.
3. **Local Audit Trail**: Security events are recorded in append-only local logs.
4. **Elevation Safety**: Windows service scripts require explicit manual execution by the user; JARVIS never attempts silent UAC elevation.
