# JARVIS System Architecture

## Overview
JARVIS is a modular, event-driven, local-first personal AI assistant built for desktop systems. The platform integrates hands-free voice interaction (wake-word, VAD, STT, TTS), an agent core, an enterprise-grade AI routing layer, an autonomous reasoning engine, persistent layered memory, and a sandboxed tool ecosystem.

---

## High-Level Architecture Diagram

```
                                  ┌──────────────────────────────────────────────┐
                                  │                USER INTERFACES               │
                                  │   Microphone / Voice  •  WebSocket / API     │
                                  └──────────────────────┬───────────────────────┘
                                                         │
                                                         ▼
                                          ┌──────────────────────────────┐
                                          │      VoicePipeline / API     │
                                          │  (Porcupine, Whisper, Piper) │
                                          └──────────────┬───────────────┘
                                                         │
                                                         ▼ (text / turns)
┌────────────────────────────────────────────────────────────────────────────────────────────────────────┐
│                                               AGENT CORE                                               │
│                                                                                                        │
│   ┌───────────────────────────┐                ┌──────────────────┐                ┌───────────────┐   │
│   │       MemoryManager       │                │  ReasoningEngine │                │  ToolRegistry │   │
│   │  (Working, Short, Episodic│◄───────────────┤ (Intent, Planner,├───────────────►│  & Dispatcher │   │
│   │   & Chroma Vector DB)     │                │  Executor, Reflex│                │  (13 Tools)   │   │
│   └───────────────────────────┘                └─────────┬────────┘                └───────┬───────┘   │
│                                                          │                                 │           │
│                                                          │ (llm_call + capabilities)       │ (exec)    │
│                                                          ▼                                 ▼           │
│                                                ┌──────────────────┐                ┌───────────────┐   │
│                                                │     AIRouter     │                │   OS / Web    │   │
│                                                │ (RoutingRequest) │                │  File Systems │   │
│                                                └─────────┬────────┘                └───────────────┘   │
└──────────────────────────────────────────────────────────┼─────────────────────────────────────────────┘
                                                           │
                                                           ▼
                                         ┌───────────────────────────────────┐
                                         │         AI PROVIDER LAYER         │
                                         │  ┌─────────────────────────────┐  │
                                         │  │ ProviderRegistry            │  │
                                         │  │ QuotaManager (Rate Limits)  │  │
                                         │  │ HealthMonitor (Circuits)    │  │
                                         │  │ MetricsCollector (Latency)  │  │
                                         │  └──────────────┬──────────────┘  │
                                         │                 │                 │
                                         │                 ▼                 │
                                         │        GeminiProvider SDK         │
                                         │     [Future: Local / Cloud]       │
                                         └───────────────────────────────────┘
```

---

## Core Subsystems

### 1. Runtime Lifecycle & Coordination (`runtime/`)
The JARVIS runtime coordinates lifecycle management using a centralized `ServiceManager` and `JARVISLauncher`:
- **`EventBus` (`core/events.py`)**: Asynchronous pub/sub bus facilitating decoupled communication across services (`agent.thinking`, `agent.tool_calls`, `agent.tool_result`, `agent.response`).
- **`ServiceModule` (`runtime/lifecycle.py`)**: Defines standard lifecycle hooks (`start()`, `stop()`, `health()`) and explicit dependency graphs (`depends_on`).
- **`JARVISLauncher` (`runtime/launcher.py`)**: Bootstraps the platform, loads configuration, instantiates shared components (e.g. single `MemoryManager`), registers services in topological order, and handles POSIX/Windows termination signals.

### 2. Voice Pipeline (`voice/`)
Implements an end-to-end local/hybrid audio processing loop:
- **Wake Word (`voice/wake_word.py`)**: Picovoice Porcupine listener (keyword: "JARVIS") operating on 16 kHz audio chunks.
- **VAD (`voice/vad.py`)**: Silero Voice Activity Detection measuring speech probability and enforcing silence timeouts.
- **STT (`voice/stt.py`)**: Speech-to-text supporting Groq Whisper Cloud (fast) or local `faster-whisper` (medium/float16).
- **TTS (`voice/tts.py`)**: Text-to-speech supporting local Piper TTS, Edge TTS, or ElevenLabs.
- **Pipeline Runner (`voice/pipeline.py`)**: Orchestrates the state machine (`IDLE` → `LISTENING` → `THINKING` → `SPEAKING`).

### 3. Agent Core (`agent/core.py`)
Serves as the primary operational coordinator:
- Coordinates turns received from voice or external API interfaces.
- Integrates `MemoryManager` by calling `on_turn_start()` and `on_turn_end()`.
- Routes turns through `ReasoningEngine` (primary) or legacy agentic loops (fallback).
- Exposes callable bridges (`execute_tool`, `llm_call`, `confirm`) to reasoning components.

### 4. AI Provider Infrastructure & AIRouter (`agent/ai/`)
Decouples JARVIS from concrete model APIs:
- **`AIProvider`**: Standard protocol implemented by model adapters (`agent/ai/providers/gemini.py`).
- **`ProviderRegistry`**: Dynamic, thread-safe provider catalog.
- **`CapabilityMatcher`**: Validates whether candidate providers support required capabilities (`TOOL_CALLING`, `JSON_MODE`, `STREAMING`, `VISION`, etc.).
- **`QuotaManager` & `HealthMonitor`**: Enforces token/minute sliding windows and circuit breakers.
- **`AIRouter`**: Dynamically evaluates candidates using strategies like `BEST_AVAILABLE`, `ROUND_ROBIN`, or `FAILOVER`.

### 5. Reasoning Engine (`reasoning/`)
An autonomous cognitive loop operating on user utterances:
- **`IntentClassifier`**: Maps utterances to intent categories with confidence scores.
- **`ExecutionPlanner`**: Generates multi-step DAG plans with direct tools, tool chains, or parallel steps.
- **`PlanExecutor`**: Executes steps respecting dependencies, timeouts, and cancellations.
- **`ReflectionEngine`**: Evaluates execution quality, classifies failure modes, and governs step retries or replanning.
- **`TaskQueue`**: Processes long-running or background tasks asynchronously.

### 6. Layered Memory Architecture (`memory/`)
Maintains unified context across four tiers:
- **Working Memory**: Fast in-memory volatile scratchpad for intermediate plan variables.
- **Short-Term Memory**: Rolling window of recent dialogue turns.
- **Episodic Memory**: Persistent chronological JSON log of notable interactions (`episodes.json`).
- **Long-Term Memory**: Persistent vector storage backed by `ChromaLongTermAdapter` and `GeminiEmbeddingProvider` (`text-embedding-004`). Intentional writes occur via the `remember_fact` tool.

### 7. Tool Ecosystem & Dispatcher (`agent/tools/`)
Provides sandboxed system interactions:
- **`ToolResult` & `ToolStatus`**: Typed machine-readable output contract returning status, string preview data, error text, and metadata.
- **`ToolDispatcher`**: Central enforcement boundary managing confirmation gates, logging, metrics, and error normalization.
- **Security Sandboxing**:
  - Filesystem: Allowed directory whitelist (`_allowed_dirs`) and sensitive file blacklist (`.env`, `.ssh`, `.pem`).
  - Overwrite Protection: Conditional confirmation if target file exists.
  - Web & SSRF: Loopback (`127.0.0.1`) and RFC 1918 private IP blocks during URL fetching.

### 8. API & Networking (`api/`)
Exposes REST and WebSocket endpoints via FastAPI and Uvicorn:
- **REST Endpoints**: System health, configuration, and voice session management.
- **WebSocket Hub (`api/ws_hub.py`)**: Real-time event streaming for UI clients (Tauri/Android) including `agent.confirm_required` and `agent.confirm_resolve`.

### 9. Vision & Multimodal Status
- **Current State**: Structural provider foundation complete; input boundaries (`AgentCore`, `ReasoningEngine`) currently text-bound (Phase 5 audit complete; Phase 5A pre-implementation audit complete).
- **Target State**: Non-destructive integration of `AIImage`, `VisionPreprocessor`, multimodal user turns, and multimodal tool returns (`take_screenshot`).
