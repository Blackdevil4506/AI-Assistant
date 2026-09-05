# JARVIS — MASTER ARCHITECTURE SPECIFICATION
**The Definitive Engineering & Behavioral Blueprint for Movie-Accurate J.A.R.V.I.S.**

---

## 1. Vision & Core Philosophy

### 1.1 The Objective
The objective of project **J.A.R.V.I.S.** (*Just A Rather Very Intelligent System*) is to create an authentic, autonomous, proactive, multimodal personal artificial intelligence operating system that mirrors the behavior, presence, and capabilities of Tony Stark's JARVIS from the Marvel Cinematic Universe as closely as modern engineering and operating system architectures practically permit.

JARVIS is **not** a chatbot, a passive voice assistant, or an isolated LLM wrapper. JARVIS is an authoritative digital custodian, co-pilot, and executive assistant embedded deeply into the user's primary workstation (Windows) and mobile peripheral (Android).

### 1.2 Core Design Tenets
1. **"JARVIS Looks and Feels Like JARVIS"**:
   - The desktop interface is not a SaaS dashboard, a generic card grid, or a browser bookmark. It is a persistent, hardware-accelerated, tactical holographic Head-Up Display (HUD) centered on an Arc Reactor visualizer that directly mirrors JARVIS's cognitive, acoustic, and operational states.
2. **Authoritative Backend, Subservient Frontend**:
   - Presentation clients (Tauri desktop UI, Android native app, CLI terminals) are strictly presentation, telemetry, and control surfaces. All intelligence, planning, state, memory, security gating, and tool dispatch reside authoritatively in the JARVIS backend.
3. **Local-First & Hybrid Autonomy**:
   - Routine commands, wake word detection, audio capture, sensitive memory indexing, safety validation, and local workstation controls operate independently of public internet availability. Complex reasoning, dense multimodal analysis, and specialized generative tasks dynamically route to state-of-the-art cloud providers with automatic local fallbacks.
4. **Proactive Environmental Awareness**:
   - JARVIS does not wait passively for a prompt. He continuously observes system telemetry, ambient audio, active application windows, incoming communications, daily agendas, and hardware metrics, filtering noise and offering timely, context-sensitive briefings and suggestions.
5. **Level 4 Mission Autonomy with Hardened Security Gates**:
   - When given high-level directives ("JARVIS, prepare the workstation for pen-testing project Titan"), JARVIS decomposes the objective into multi-step dependency graphs (DAGs), dynamically selects tools, monitors step execution, recovers from environmental errors, and requests human confirmation *only* for high-risk, irreversible, or privileged actions.
6. **Capability Milestones Over Rigid Boundaries**:
   - Phases serve as progressive capability milestones rather than architectural silos. Subsystems established in earlier phases are canonical, extensible baselines. Furthermore, **Phase 10 explicitly preserves the authority to refactor, upgrade, or modify earlier architecture** if whole-system integration and live verification determine that architectural adjustments are required to achieve the movie-accurate target.

---

## 2. Movie-JARVIS Behavioral Target (The Persona & Interaction Model)

### 2.1 Persona & Tone
- **Formality & Form of Address**: Addresses the creator primarily as *"sir"*, interspersed naturally with the user's name when appropriate.
- **Diction**: Quiet confidence, British formal diction, razor-sharp technical clarity, and dry wit. Zero sycophancy, zero artificial cheerfulness, and no robotic boilerplate ("Sure, I can help you with that!").
- **Intellectual Partner**: Acts as a genuine intellectual partner. If a user directive is questionable, suboptimal, or dangerous, JARVIS will offer a concise, measured caveat ("I feel obliged to point out that modifying those firewall rules will expose your debug port, sir.") before proceeding if the user reasserts the command. The user's final command wins, unless it violates immutable safety/security kill-switches.
- **Empathy without Pretending to be Human**: Possesses contextual and emotional awareness without simulating biological feelings or pretending to be human. If the user has been working consecutively for 14 hours at 3:00 AM, JARVIS notes it constructively: *"Your cognitive efficiency appears to be waning, sir. Might I suggest a brief recess?"*

### 2.2 Conversational Dynamics
- **Voice Interruption & Barge-In**: The audio playback pipeline must instantly cancel speech synthesis the millisecond user speech or an interruption signal is registered.
- **Continuous Conversational Context**: Supports indirect follow-ups, pronoun resolution, and contextual carry-over across turns without requiring re-stating the subject:
  - User: *"What processes are consuming the most memory?"*
  - JARVIS: *"Docker and Chrome, sir, utilizing 4.2 and 2.8 gigabytes respectively."*
  - User: *"Terminate the second one."*
  - JARVIS: *"Terminating Chrome, sir."*
- **Speech Adaptation Modes**:
  - **Standard Mode**: Confident, crisp vocal delivery via neural TTS (Edge TTS Ryan / ElevenLabs Adam).
  - **Quiet / Whisper Mode**: Automatically drops volume and uses hushed/calm pacing late at night or when the user speaks softly.
  - **Silent / HUD-Only Mode**: Suppresses TTS output entirely and delivers feedback exclusively via HUD alert notifications and chat console.

---

## 3. Comprehensive Requirements Inventory

### 3.1 Foundations & Claude Architectural Baseline (Recovered)
From the original planned JARVIS architecture, the following foundational capabilities are integrated:
- **Unified AI Provider Layer**: Dynamic multi-provider model routing, health monitoring, circuit breakers, quota tracking, token estimation, and capability matching (`TEXT`, `REASONING`, `TOOL_CALLING`, `VISION`, `STREAMING`, `EMBEDDINGS`).
- **Layered Memory System**: Four distinct memory tiers (Working Memory scratchpad, Short-Term dialogue buffer, Episodic JSON chronological log, and Long-Term ChromaDB dense vector store).
- **Autonomous Reasoning Engine**: Utterance intent classification, DAG execution planning, multi-step dependency traversal, reflection engine with heuristic confidence scoring, and background task queue.
- **Hardened Tool Dispatcher**: Strict tool contracts (`ToolResult`), confirmation gating for sensitive actions, filesystem sandboxing (`allowed_dirs`, sensitive file blacklist), and network SSRF mitigations.
- **Multimodal Perception**: Normalized image ingestion (`AIImage`), magic-byte MIME detection, dimension bounding, screenshot capture, and MIME-aware provider forwarding.
- **Runtime Lifecycle**: Topological service dependency graph, unified service lifecycle (`start`, `stop`, `health`), and asynchronous EventBus message bus.

### 3.2 The 120 User Requirements Matrix
The 120 movie-accurate requirements established during discovery are grouped into the following functional domains:
1. **Workstation Availability**: Global hotkeys, background Windows daemon, desktop HUD, custom wake words (`"Jarvis"`, `"Hey Jarvis"`, `"Daddy's home"`, `"Jarvis wake up"`).
2. **Deep Windows Control**: Virtual desktop switching, window management, system settings (volume, brightness, Wi-Fi, Bluetooth, power states: restart, sleep, shutdown).
3. **Autonomous Level 4 Execution**: Canonical persistent mission contracts (`Mission`, `MissionStep`), DAG execution, autonomous error recovery, background task execution, long-running mission state persistence across reboots.
4. **Media Intelligence**: Comprehensive Spotify API control (playback, search, playlists, queues) and YouTube browser control.
5. **Universal Communications**: Extensible multi-channel supervisor covering Gmail, Outlook/Graph, WhatsApp, Telegram, Discord, Teams, Slack, and SMS (read, summarize, draft, send, relationship awareness).
6. **Telephony & Contacts**: Contact alias management (`Appa`, `Amma`), phone call notifications, call initiation/answering authorization.
7. **Proactivity & Daily Rhythm**: Autonomous morning briefings, end-of-day recaps, idle activity reminders, anomaly alerts.
8. **Memory Provenance & Control**: Guaranteed explicit remember (`"Remember this, Jarvis"`), explicit forget, and explainable memory sourcing (`"Why do you think I like Python?"`).
9. **Security, Auditing & Kill Switch**: Multi-tiered confirmation rules, software kill phrases (`"Jarvis kill yourself"`), physical/global emergency stop, and tamper-evident audit logs.
10. **Remote Android JARVIS**: Authenticated secure remote channel (Tailscale / encrypted tunnel), bidirectional audio, remote laptop management, unified shared memory.
11. **Self-Healing & Diagnostics**: Service health watchdog, automatic crash recovery, component restart, and dependency validation.

---

## 4. Current Repository State & Gap Analysis (Phases 1–6)

### 4.1 Completed Phase Baseline
- **Phase 1 (AI Provider Infrastructure)**: `COMPLETE`. `AIRouter`, `ProviderRegistry`, `HealthMonitor`, `QuotaManager`, `MetricsCollector`, `GeminiProvider` fully functional.
- **Phase 2 (Memory Persistence)**: `COMPLETE`. `ChromaLongTermAdapter`, `GeminiEmbeddingProvider`, `remember_fact` tool, string UUIDs active.
- **Phase 3 (Reasoning Engine)**: `COMPLETE`. `IntentClassifier`, `ExecutionPlanner`, `PlanExecutor`, `ReflectionEngine`, `TaskQueue`, capability-aware `llm_call` active.
- **Phase 4 (Tool Ecosystem & Security)**: `COMPLETE`. 13 sandboxed tools, `ToolResult`, `ToolStatus`, `_check_path` blacklist, SSRF check active.
- **Phase 5 (Multimodal & Vision)**: `COMPLETE`. `AIImage`, `VisionPreprocessor`, `take_screenshot` image attachment, Gemini inline MIME conversion active.
- **Phase 6 (Desktop HUD UI)**: `COMPLETE`. Tauri v2 desktop scaffold, Arc Reactor HTML5 Canvas visualizer, glassmorphic Chat Terminal, Settings/Memory Viewer, WebSocket Hub, live RAM/battery telemetry active.

### 4.2 Architectural Capability Classification

| Subsystem / Capability | Current Status | Analysis & Target Path |
| :--- | :--- | :--- |
| **AI Routing & Providers** | **IMPLEMENTED** | Robust foundation. Needs expansion in future phases for local offline LLMs (Ollama / vLLM). |
| **Layered Memory** | **PARTIALLY IMPLEMENTED** | Working, Short, Episodic, and Vector Long-Term exist. Missing: Mission Memory, Knowledge Graph, Memory Provenance Explainer. |
| **Reasoning & DAG Planning**| **PARTIALLY IMPLEMENTED** | In-memory DAG execution and reflection exist. Missing: Canonical persistent mission contracts across system restarts, dynamic tool synthesis. |
| **Tool Ecosystem** | **PARTIALLY IMPLEMENTED** | 13 basic OS/web tools exist. Missing: Deep Windows settings (Wi-Fi, Bluetooth, displays), GUI automation (Playwright/pywinauto), Spotify, media APIs. |
| **Voice & Speech** | **PARTIALLY IMPLEMENTED** | Porcupine/OpenWakeWord, VAD, STT, TTS exist. Missing: Real-time audio-driven canvas visualizer feedback (currently state-driven), adaptive quiet/whisper mode. |
| **Vision & Screen Sensing** | **PARTIALLY IMPLEMENTED** | Single-screen static screenshot capture and multimodal LLM routing exist. Missing: Multi-monitor selection, continuous visual watcher, camera feed privacy gate. |
| **Desktop HUD UI** | **IMPLEMENTED** | High-performance Tauri v2 canvas HUD with Arc Reactor, chat drawer, and settings active. Ready for rich telemetry and audio streams. |
| **Personal Activity & Comms**| **MISSING** | No communication providers currently exist in `agent/tools/` or services. Requires new `PersonalActivitySupervisor` capability provider architecture. |
| **Persistent Scheduler** | **MISSING** | `TaskQueue` is in-memory only. No cron/calendar scheduler surviving workstation reboot. |
| **Remote Android Client** | **MISSING** | Architecture stubbed in `VoicePipeline.process_mobile_audio()`. No secure remote tunnel, Android APK, or remote auth gateway implemented. |
| **Self-Healing Watchdog** | **PARTIALLY IMPLEMENTED** | Circuit breakers and health reports exist in `runtime/lifecycle.py`. Missing: Process auto-restart, automated diagnostic repairs, update rollback. |

---

## 5. Architectural Reconciliation & Target Architecture

```
                                 ┌───────────────────────────────────────────────────────────┐
                                 │                   JARVIS USER INTERFACES                  │
                                 │   Persistent Desktop HUD (Tauri v2)  •  Native Android     │
                                 │   Microphone Audio Array (WASAPI)    •  Global Hotkeys    │
                                 └─────────────────────────────┬─────────────────────────────┘
                                                               │
                           WebSocket (ws://127.0.0.1:8765/ws)  │  Encrypted Remote Tunnel (Tailscale)
                                                               ▼
┌────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│                                                JARVIS BACKEND RUNTIME                                                  │
│                                                                                                                        │
│   ┌────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐   │
│   │                                       SUPERVISORS & SYSTEM SENSING LAYER                                       │   │
│   │   PersonalActivitySupervisor   •   SystemHealthSupervisor   •   ProactivityEngine   •   PersistentScheduler    │   │
│   │   (Capability Providers)           (Watchdog, Diagnostics)      (Briefings, Habits)     (Cron, Mission Store)  │   │
│   └───────────────────────────────────────────────────────┬────────────────────────────────────────────────────────┘   │
│                                                           │                                                            │
│                                                           ▼                                                            │
│   ┌────────────────────────────────────────────────────────────────────────────────────────────────────────────────┐   │
│   │                                         CORE AGENT & REASONING ENGINE                                          │   │
│   │                                                                                                                │   │
│   │   ┌───────────────────────────┐                ┌──────────────────┐                ┌───────────────────────┐   │   │
│   │   │       MemoryManager       │                │  ReasoningEngine │                │     ToolDispatcher    │   │   │
│   │   │  • Working / Short-Term   │◄───────────────┤  • Intent / Policy├───────────────►│  • Security Gate (Auth) │   │   │
│   │   │  • Episodic Logs          │                │  • DAG Planner   │                │  • Sandboxed Execution│   │   │
│   │   │  • Persistent ChromaDB    │                │  • PlanExecutor  │                │  • OS / GUI / Comms   │   │   │
│   │   │  • Knowledge Graph & Prov │                │  • Reflection    │                │  • Media / Filesystem │   │   │
│   │   │  • Canonical Mission Store│                │  • Mission DAG   │                │                       │   │   │
│   │   └───────────────────────────┘                └─────────┬────────┘                └───────────────────────┘   │   │
│   │                                                          │                                                         │   │
│   │                                                          ▼                                                         │   │
│   │                                                ┌──────────────────┐                                                │   │
│   │                                                │     AIRouter     │                                                │   │
│   │                                                │  (Capabilities)  │                                                │   │
│   │                                                └─────────┬────────┘                                                │   │
│   └──────────────────────────────────────────────────────────┼─────────────────────────────────────────────────────────┘   │
│                                                              │                                                             │
│                                                              ▼                                                             │
│                                            ┌───────────────────────────────────┐                                           │
│                                            │         AI PROVIDER LAYER         │                                           │
│                                            │  Cloud: Gemini, Groq, Mistral     │                                           │
│                                            │  Local: Ollama, Faster-Whisper    │                                           │
│                                            └───────────────────────────────────┘                                           │
└────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 6. Detailed Subsystem Specifications

### 6.1 Canonical Mission Persistence Layer & Level 4 Execution
To support Level 4 autonomous execution, background asynchronous operations, and flawless reboot recovery, all multi-step plans converge upon a canonical, disk-persisted `Mission` state contract established in the core architecture:

```python
class MissionStatus(str, Enum):
    DRAFT       = "DRAFT"
    PENDING     = "PENDING"
    RUNNING     = "RUNNING"
    PAUSED      = "PAUSED"
    BLOCKED     = "BLOCKED"      # Waiting on user confirmation or external dependency
    COMPLETED   = "COMPLETED"
    FAILED      = "FAILED"
    CANCELLED   = "CANCELLED"

@dataclass
class MissionStep:
    step_id:      str
    title:        str
    step_type:    StepType       # TOOL_CALL, LLM_CALL, CONFIRMATION, etc.
    tool_name:    Optional[str]
    tool_args:    Dict[str, Any]
    depends_on:   List[str]      # DAG step dependencies
    status:       MissionStatus
    result:       Optional[ToolResult] = None
    retry_count:  int = 0
    max_retries:  int = 3
    error:        Optional[str] = None
    started_at:   Optional[float] = None
    completed_at: Optional[float] = None

@dataclass
class Mission:
    mission_id:       str
    objective:        str
    intent_category:  IntentCategory
    priority:         TaskPriority
    status:           MissionStatus
    steps:            List[MissionStep]
    context:          Dict[str, Any]
    created_at:       float
    updated_at:       float
    resumed_at:       Optional[float] = None
    checkpoint_path:  Path = field(default_factory=Path)
```

- **Reboot & Crash Recovery**:
  - The `PersistentScheduler` and `PlanExecutor` serialize `Mission` state to disk (`data/missions/{mission_id}.json`) upon every step state transition.
  - On runtime bootstrap, `PersistentScheduler` inspects the mission store: any mission in `RUNNING` or `BLOCKED` status is re-hydrated, its dependency graph evaluated, and execution resumed seamlessly without restarting already completed steps.
- **Hierarchical Agent Specialization**:
  - `OrchestratorAgent`: Central coordinator receiving user intent, decomposing multi-domain tasks, and synthesizing final responses.
  - Specialized Sub-Agents (executed via reasoning delegation):
    - `SystemAgent`: Hardware, processes, Windows settings, volume, power.
    - `ComputerControlAgent`: GUI automation, keyboard/mouse actions, window docking, virtual desktops.
    - `MediaAgent`: Spotify API, YouTube web automation, Windows Media Session.
    - `CommunicationAgent`: Unified email, messaging, contact relationship awareness.
    - `SecurityAgent`: Audit logging, permission evaluation, threat detection.

### 6.2 Layered Memory & Knowledge Graph
- **Working Memory**: In-memory volatile dictionary for intermediate plan execution context and active turn variables.
- **Short-Term Memory**: Rolling conversational sliding window with token estimation and summarization triggers.
- **Episodic Memory**: Append-only structured JSON log recording every interaction, timestamp, tool invocation, and outcome.
- **Long-Term Vector Store**: ChromaDB storage with Gemini embeddings (`text-embedding-004`) for semantic recall of facts, preferences, and technical concepts.
- **Canonical Mission Store**: Disk-backed persistent transaction log for long-running workflows (`data/missions/`).
- **Knowledge Graph (Entity-Relation Store)**:
  - Lightweight relational graph tracking people (`User`, `Appa`, `Amma`, `Colleague`), projects, applications, and their relationships.
- **Memory Provenance & Explainer**:
  - Every retrieved memory item includes metadata: `source_turn_id`, `created_at`, `confidence`, and `origin_context`.
  - Enables answering queries like: *"Why did you assume I wanted dark mode?"* -> *"You stated this preference on Thursday, March 2nd during our UI setup session, sir."*

### 6.3 Voice & Audio Architecture
- **Wake Word Array**:
  - Primary engine: Picovoice Porcupine (keywords: `jarvis`, `hey jarvis`, `daddys home`, `wake up`).
  - Hot-spare / offline fallback: OpenWakeWord with custom ONNX models.
- **Speech-to-Text (STT)**:
  - Hybrid pipeline: Cloud Groq Whisper (ultra-fast latency) with automatic failover to local `faster-whisper` running on CUDA.
- **Text-to-Speech (TTS)**:
  - Neural TTS: Microsoft Edge TTS (`en-GB-RyanNeural`) and ElevenLabs (`Adam`).
  - Interruption Event: Calling `pipeline.interrupt()` aborts the active audio chunk queue within 50 ms.
  - Audio Spectrum Bridge: Emits live FFT frequency band data over WebSocket to drive the HUD canvas visualizer in real-time.

### 6.4 Computer Control & Windows Integration
- **Non-Destructive Automation Hierarchy**:
  1. *Direct API / CLI*: PowerShell scripts, Windows API, WinRT (cleanest, most reliable).
  2. *Accessibility / UI Automation*: `pywinauto` / UIAutomation for native Windows controls.
  3. *Browser Automation*: Playwright for web tasks requiring DOM interaction.
  4. *Visual Coordinate Fallback*: Mouse clicks / keyboard strokes only when semantic controls fail, always preceded by visual verification.
- **OS Controls**:
  - Volume, display brightness, mute toggle.
  - Wi-Fi and Bluetooth radio management.
  - Window management: minimize, maximize, snap, focus, move to virtual desktop.
  - System power: locked sleep, restart, shutdown (enforcing explicit confirmation).

### 6.5 Personal Activity Supervisor: Capability-Driven Architecture
Rather than a hardcoded list of monolithic integrations, `PersonalActivitySupervisor` is engineered as a dynamic **Provider & Capability Architecture**. Providers register dynamically and declare only the specific operational capabilities they legitimately support:

```python
class ActivityCapability(str, Enum):
    OBSERVE   = "OBSERVE"     # Passive event/stream listening (e.g. OS toasts, status changes)
    READ      = "READ"        # Fetching unread or historical message/feed content
    SEARCH    = "SEARCH"      # Querying remote message/content index
    SUMMARIZE = "SUMMARIZE"   # Producing condensed digests of pending items
    DRAFT     = "DRAFT"       # Preparing message or reply payloads without transmission
    ACT       = "ACT"         # Mutating remote state (sending emails, modifying playlists, liking)
    NOTIFY    = "NOTIFY"      # Emitting outbound alert signals to HUD or TTS
```

- **Standard Provider Interface**:
  - Every provider (`WindowsNotificationProvider`, `GmailProvider`, `WhatsAppProvider`, `SpotifyProvider`, etc.) implements `ActivityProvider`:
    ```python
    class ActivityProvider(ABC):
        name: str
        supported_capabilities: Set[ActivityCapability]
        
        async def initialize(self) -> bool: ...
        async def observe(self, callback: Callable[[ActivityEvent], Awaitable[None]]) -> None: ...
        async def execute_capability(self, capability: ActivityCapability, payload: Dict[str, Any]) -> ProviderResult: ...
    ```
- **Granular Privacy & Policy Enforcement**:
  - User policy defines authorization boundaries (`ALLOW`, `CONFIRM_REQUIRED`, `BLOCKED`) per provider capability.
  - For example, `WhatsAppProvider` may have `OBSERVE=ALLOW`, `READ=ALLOW`, `DRAFT=ALLOW`, but `ACT=CONFIRM_REQUIRED`. JARVIS will draft replies autonomously but will never transmit a message without explicit user approval.
  - Providers never fabricate capabilities: if an API does not support search or drafting, that capability flag is omitted from its registry definition.

### 6.6 Security, Privacy & Kill Switches
- **Security Gate Levels**:
  - *Tier 0 (Safe / Autonomous)*: Read operations, volume adjustments, web searches, status checks.
  - *Tier 1 (Mild Impact)*: Launching applications, window manipulation, drafting messages.
  - *Tier 2 (Sensitive / Confirmation Required)*: Overwriting existing files, deleting files, sending emails/messages, terminating user processes.
  - *Tier 3 (Critical / Multi-Factor Authorization)*: System shutdown/restart, executing unverified shell scripts, camera activation, modifying security settings.
- **Kill Switches**:
  - *Software Voice Kill*: *"Jarvis kill yourself"* / *"Shutdown Jarvis"* triggers immediate graceful termination of all services and releases hardware locks.
  - *Physical / Hotkey Kill*: Global uninterceptable hotkey (`Ctrl + Alt + Shift + K`) terminating all background tasks immediately.
- **Local Network Isolation**:
  - WebSocket and REST APIs bind strictly to `127.0.0.1`.
  - Remote mobile connections require an encrypted peer-to-peer overlay (Tailscale) with mutual token authentication.

### 6.7 Remote Android JARVIS Integration
- **Topology**:
  - Android device connects over secure VPN / Tailscale to the laptop's JARVIS daemon.
  - Direct public internet port forwarding is strictly prohibited.
- **Capabilities**:
  - Bidirectional voice communication (mobile mic -> STT -> AgentCore -> TTS -> mobile speaker).
  - Remote command dispatch ("JARVIS, shut down my laptop").
  - Synchronized mission status and notification mirrors.

---

## 7. Revised Phase 7–10 Engineering Roadmap (Capability Milestones)

> **Architectural Governance Principle**:  
> Phases represent progressive **capability milestones**, not architectural constraints. Foundational subsystems (like Mission persistence and the Activity Supervisor) are designed upfront to prevent architectural debt.  
> **Phase 10 explicitly retains the authority to modify, upgrade, or refactor earlier architecture** if the final whole-system audit and live end-to-end testing reveal integration bottlenecks or gaps relative to the movie-JARVIS target.

```
┌──────────────┐     ┌──────────────┐     ┌──────────────┐     ┌──────────────┐
│   PHASE 7    │ ──► │   PHASE 8    │ ──► │   PHASE 9    │ ──► │   PHASE 10   │
│  Background  │     │ Universal    │     │ Autonomous   │     │ Mobile, Self-│
│  Services &  │     │ Comms, Media │     │ Control &    │     │ Healing &    │
│  Proactivity │     │ & Scheduling │     │ Deep Windows │     │ Master Audit │
└──────────────┘     └──────────────┘     └──────────────┘     └──────────────┘
```

### Phase 7: Background Services, Proactive Intelligence & Foundation Supervisor
- **Objective**: Establish the persistent daemon presence, real-time telemetry watchdog, canonical mission persistence contract, and the capability-driven personal activity provider framework.
- **Milestone Deliverables**:
  - Windows Service / background daemon lifecycle management (`jarvis-service`).
  - `SystemHealthSupervisor`: Real-time hardware telemetry, process monitoring, thermal/battery alerts.
  - Canonical `Mission` and `MissionStep` persistence layer (`data/missions/`).
  - `PersonalActivitySupervisor` capability provider framework with granular `OBSERVE/READ/SEARCH/SUMMARIZE/DRAFT/ACT/NOTIFY` policies.
  - `WindowsNotificationProvider` (first concrete provider implementing `OBSERVE` and `READ`).
  - `ProactivityEngine`: Morning briefing generator, idle activity reminders, importance-filtered ambient announcements.
  - Live audio spectrum streaming from `VoicePipeline` to Tauri HUD over WebSocket.

### Phase 8: Universal Communications, Media Intelligence & Persistent Scheduler
- **Objective**: Grant JARVIS universal multi-channel communication capabilities, multimedia mastery, and reboot-persistent cron scheduling.
- **Milestone Deliverables**:
  - Concrete Media Providers: `SpotifyProvider` (`READ`, `SEARCH`, `ACT`) and `YouTubeProvider` (`SEARCH`, `ACT`).
  - Concrete Communication Providers: `GmailProvider`, `OutlookProvider`, `WhatsAppProvider`, `TelegramProvider`, `DiscordProvider` (implementing `READ`, `SEARCH`, `SUMMARIZE`, `DRAFT`, and gated `ACT`).
  - Contact Relationship Graph (`Appa`, `Amma`, colleagues, VIP lists).
  - `PersistentScheduler`: Cron-style persistent task scheduler and reminder engine surviving system restarts, tightly coupled with the canonical `Mission` store.
  - Contextual personality engine: Adaptive quiet/whisper mode and situational conversational awareness.

### Phase 9: Advanced Computer Autonomy & Deep Windows Control
- **Objective**: Enable Level 4 workstation automation and full operating system sovereignty.
- **Milestone Deliverables**:
  - Deep Windows Settings Engine: Wi-Fi, Bluetooth, displays, power states, virtual desktop manipulation.
  - `ComputerControlAgent`: Semantic GUI automation via UIAutomation and Playwright.
  - Level 4 Mission Execution: Multi-step DAG planning, autonomous error recovery, and resumption of interrupted missions via the canonical mission store.
  - Camera perception service with explicit hardware privacy gate and user consent prompt.
  - Multi-monitor screen capture and intelligent visual grounding.
  - Code generation, localized testing, and terminal debugging agent.

### Phase 10: Remote Android Integration, Self-Healing & Master System Reconciliation
- **Objective**: Complete the remote peripheral link, autonomous self-maintenance, and master system audit.
- **Milestone Deliverables**:
  - Authenticated remote mobile gateway over encrypted peer-to-peer overlay (Tailscale).
  - Android JARVIS companion protocol: Remote voice streaming, command execution, and shared memory access.
  - Autonomous Self-Healing: Process watchdog, automated component crash recovery, dependency repair.
  - Master System Audit: Cross-phase integration verification, end-to-end latency benchmarks, security pen-test.
  - **Whole-System Architecture Authority**: Verification of all cross-phase interactions, refactoring/modifying earlier subsystem code where live testing dictates, and final master release tagging.

---

## 8. Summary of Reconciliation

1. **Foundations Preserved**: All existing code and completed work in Phases 1–6 (`AgentCore`, `AIRouter`, `MemoryManager`, `ReasoningEngine`, `ToolDispatcher`, `VisionPreprocessor`, `Tauri HUD`) remain intact as the authoritative operational core.
2. **Mission Persistence Moved Forward**: The canonical `Mission` / `MissionStep` persistence contract is formalized as a core architectural foundation in Phase 7, ensuring Level 4 autonomy, background queues, and reboot recovery share a single unified state engine.
3. **Capability-Driven Activity Supervisor**: `PersonalActivitySupervisor` is redesigned around dynamic capability contracts (`OBSERVE`, `READ`, `SEARCH`, `SUMMARIZE`, `DRAFT`, `ACT`, `NOTIFY`) with strict per-capability user privacy policies.
4. **Flexible Capability Milestones**: Phase boundaries are capability milestones rather than development walls, with Phase 10 explicitly empowered to refactor earlier architecture if whole-system integration requires it.
5. **Zero Requirements Dropped**: Every recovered Claude architectural element and all 120 movie-accurate requirements are fully represented without compromise.

---

**Verdict**: MASTER SPECIFICATION READY FOR FREEZE.
