# PHASE 6 — DESKTOP UI ARCHITECTURE & SPECIFICATION

## 1. Executive Summary

Phase 6 implements the complete Desktop User Interface for J.A.R.V.I.S. adhering strictly to the primary design directive: **"JARVIS looks like JARVIS"**.

Rather than introducing an oversized web application or generic SaaS card grid, Phase 6 delivers an authentic **Iron Man / Tactical Holographic HUD** desktop application powered by **Tauri v2** and a lightweight Vanilla JS / Vite frontend with hardware-accelerated HTML5 Canvas visualization. The UI communicates asynchronously with the authoritative JARVIS Python backend over WebSocket (`ws://localhost:8765/ws`) and REST (`http://localhost:8765/api`).

---

## 2. Architectural Boundary & Topology

The desktop UI is strictly a presentation, telemetry, and interactive control surface. It never duplicates backend reasoning, never initiates unmediated tool execution, and never bypasses established security boundaries.

```
┌─────────────────────────────────────────────────────────────┐
│                   TAURI v2 DESKTOP WINDOW                   │
│                                                             │
│   ┌─────────────────────────────────────────────────────┐   │
│   │                 IRON MAN HUD CANVAS                 │   │
│   │    Arc Reactor Visualizer (Idle/Listen/Think/Speak) │   │
│   └─────────────────────────────────────────────────────┘   │
│                                                             │
│   ┌──────────────────────┐       ┌──────────────────────┐   │
│   │  COMM CHAT TERMINAL  │       │    SETTINGS PANEL    │   │
│   │  • User Directives   │       │  • Memory Viewer     │   │
│   │  • Voice Responses   │       │  • Wake Words        │   │
│   │  • Safety Approvals  │       │  • Theme Matrix      │   │
│   └──────────────────────┘       └──────────────────────┘   │
│                                                             │
│   ┌─────────────────────────────────────────────────────┐   │
│   │               TELEMETRY STATUS BAR                  │   │
│   │     Live RAM  │  Live Battery  │  Mode  │ Latency   │   │
│   └─────────────────────────────────────────────────────┘   │
└──────────────────────────────┬──────────────────────────────┘
                               │
           WebSocket (`/ws`)   │   REST (`/api/*`)
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                 JARVIS API SERVER (PORT 8765)               │
│                                                             │
│   • WSHub (Connection Manager, Ping/Pong, Backoff)          │
│   • EventBus Bridge (`bus.on("*")` -> Broadcast)            │
│   • REST Routes:                                            │
│       - `/api/system/metrics` (Live RAM/Battery/Uptime)      │
│       - `/api/memory/summary` (Memory Layer Statistics)     │
│       - `/api/memory/search`  (Semantic Vector Search)      │
│       - `/api/memory/recent`  (Conversation Log)            │
│       - `/api/wake-words`     (Wake Config)                 │
│       - `/api/settings`       (Live Config Patching)        │
└──────────────────────────────┬──────────────────────────────┘
                               │
                     Internal EventBus
                               ▼
┌─────────────────────────────────────────────────────────────┐
│                  CORE JARVIS ARCHITECTURE                   │
│                                                             │
│   • AgentCore          (Turn management, prompt context)    │
│   • ReasoningEngine    (Intent, planning, self-correction)  │
│   • MemoryManager      (Working, Short, Episodic, Chroma)   │
│   • AIRouter           (Provider capability arbitration)    │
│   • ToolDispatcher     (Sandboxed tool dispatch & security) │
│   • VoicePipeline      (Wake word, VAD, STT, TTS playback)  │
└─────────────────────────────────────────────────────────────┘
```

---

## 3. Communication Protocol

### 3.1 WebSocket Endpoint
- **URL**: `ws://localhost:8765/ws`
- **Query Parameters**:
  - `label`: Human-readable client label (e.g. `label=desktop-hud`).
  - `token`: Optional auth token if `API_AUTH_ENABLED=true`.

### 3.2 Canonical Envelope Schema
All WebSocket messages utilize a uniform, validated JSON envelope:
```json
{
  "type": "<event_or_command_name>",
  "data": { ... },
  "ts": 1725555600.123
}
```

### 3.3 Server → Client Events (EventBus Push)
| Event Name | Payload Summary | UI Action |
|---|---|---|
| `welcome` | `client_id`, `state`, `wake_words` | Initial sync; establishes baseline state |
| `system.stats` | `ram` (used, total, %), `battery` (%, charging), `mode` | Updates bottom status bar gauges |
| `pipeline.state` | `state` (`listening`, `thinking`, `speaking`, `idle`) | Shifts visualizer state machine & HUD mode badge |
| `pipeline.transcript` | `text`, `engine` | Displays real-time STT speech recognition text |
| `agent.thinking` | `action` description | Switches visualizer to orbital calculation rings |
| `agent.response` | `text` spoken response | Switches visualizer to radial equalizer; logs to chat |
| `agent.tool_calls` | `tools` list | Logs tool execution event in chat terminal |
| `agent.confirm_required` | `action_id`, `description`, `tool` | Displays sensitive action approval dialog |
| `system.alert` | `level`, `message` | Logs system alerts or enters emergency visualizer state |

### 3.4 Client → Server Commands
| Command Name | Payload Summary | Backend Handler |
|---|---|---|
| `ping` | `{}` | Responds immediately with `pong` for latency tracking |
| `chat` | `{"text": "..."}` | Dispatches text command directly to `AgentCore.handle()` |
| `confirm` | `{"action_id": "...", "confirmed": true/false}` | Resolves `ToolDispatcher` safety confirmation gate |
| `speak` | `{"text": "..."}` | Directly queues audio synthesis in `VoicePipeline` |
| `interrupt` | `{}` | Interrupts ongoing TTS speech playback loop |
| `subscribe` | `{"events": [...]}` | Filters incoming WebSocket broadcasts to specific events |

---

## 4. Frontend & HUD Visualizer Architecture

### 4.1 Technology Choice & Rationale
- **Tauri v2** (`@tauri-apps/cli` 2.11, `tauri` 2.11): Zero Electron bloat, native WebView2 on Windows, minimal binary footprint and low idle memory (~30 MB).
- **Vite 6 + Vanilla JavaScript**: No heavy framework overhead (no virtual DOM diffing, no state management bloat), sub-millisecond interaction responsiveness.
- **HTML5 2D Canvas**: Dedicated rendering loop for the Arc Reactor HUD with dynamic particle computation, radial waveforms, and high-DPI scaling.

### 4.2 State Machine
The visualizer strictly renders authoritative backend events across 5 discrete visual modes:
1. **IDLE**: Concentric breathing reactor rings with gentle sinusoidal luminous energy ribbons. Frame rate and math overhead throttled for minimal idle CPU consumption (<1%).
2. **LISTENING**: Concentric expanding acoustic rings and high-frequency circular waveform responsive to sound input.
3. **THINKING**: Rapid dual counter-rotating segmented dials with orbiting calculation data nodes.
4. **SPEAKING**: 64-segment radial frequency equalizer bars oscillating with synthesized vocal rhythm.
5. **ERROR**: Hexagonal containment reticle with rapid chromatic aberration jitter and crimson alert pulse.

### 4.3 Chat Terminal
- Keyboard accessible via `Ctrl+K` or `~` / `` ` ``.
- Slide-out animation from the right margin; docked without obstructing the central HUD.
- Command history buffer navigating previous commands via `ArrowUp` / `ArrowDown`.
- Built-in Safety Approval dialog when `agent.confirm_required` is received.

### 4.4 Settings & Memory Viewer
- Slide-out panel from the left margin (`⚙ SETTINGS`).
- **Memory Viewer**:
  - Live summary telemetry: Working memory keys, Short-term conversation turns, Episodic log entries, Long-term Chroma engine health.
  - Interactive semantic search input querying `/api/memory/search?query=...` with instant card readouts.
- **Wake Words**:
  - Displays active wake phrases (`jarvis`).
  - Interactive detection sensitivity slider live-patching `/api/settings`.
- **Theme Matrix**:
  - **Stark Cyan** (Mark VII) — Holographic cyan `#00e5ff`.
  - **Arc Amber** (Mark III) — Warm reactor gold `#ffaa00`.
  - **Stealth Crimson** (Mark XLII) — High-contrast alert crimson `#ff3344`.

### 4.5 Fullscreen Overlay
- Triggerable via `F11` or the HUD `⛶ OVERLAY` button.
- Gracefully escapes via `Escape` key.
- Expands padding and scales reticle rings without locking or taking over the Windows operating system.

---

## 5. Security & Threat Model

1. **Localhost Binding**:
   - The WebSocket endpoint and REST server bind strictly to configured host (`127.0.0.1` by default).
   - Remote connections are rejected unless explicitly configured in `api_config.host`.
2. **No Arbitrary Code Execution**:
   - The WebSocket `chat` command only transmits text prompts to `AgentCore`. It has no capability to evaluate arbitrary Python code.
   - All tool calls triggered by user directives pass through `ToolDispatcher`, which enforces whitelist path restrictions (`allowed_dirs`), blocked shell command regex patterns (`blocked_cmd_patterns`), and user confirmation for sensitive actions.
3. **Malformed Message Shield**:
   - The incoming WebSocket frame parser uses structured JSON parsing and Pydantic validation. Malformed or oversized payloads are trapped and rejected with an `error` message without crashing the connection or backend server.
4. **Zero Raw Image Transport over WebSocket**:
   - No uncompressed or raw image byte buffers are passed over WebSocket. Multimodal inputs remain isolated within standard tool and provider pipelines.

---

## 6. Build, Run, and Verification Instructions

### 6.1 Running the Backend Server
```powershell
# From repository root
py -3.14 -m uvicorn jarvis.api.server:app --host 127.0.0.1 --port 8765
```

### 6.2 Building and Running Frontend
```powershell
# In ui/ directory
cd ui
npm.cmd install
npm.cmd run build    # Produces production bundle in ui/dist/
npm.cmd run dev      # Runs local Vite dev server at http://localhost:5173
```

### 6.3 Checking Tauri Application
```powershell
# In ui/src-tauri/ directory
cargo check          # Verifies Rust scaffold and dependencies
```

### 6.4 Running Automated Verification
```powershell
py -3.14 -u scratch/test_phase6_desktop_ui.py
```
