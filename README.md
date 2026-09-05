# JARVIS — Personal Voice & Multimodal AI Assistant

JARVIS is an autonomous, event-driven personal AI assistant engineered for desktop environments. It features continuous hands-free voice interaction, dynamic AI model routing, an autonomous reasoning and DAG planning engine, persistent layered memory backed by vector embeddings, and a secure tool ecosystem.

---

## Engineering Documentation & Phase History

Comprehensive architectural documentation and engineering history for every development phase are available in the [`docs/`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/) directory:

- [System Architecture](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/ARCHITECTURE.md): Comprehensive system overview, component relationships, and data flow.
- [Engineering Roadmap](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/ROADMAP.md): Detailed phase breakdown, current project status, and forward backlog.
- [Changelog](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/CHANGELOG.md): Chronological technical log of major architectural changes and additions.

### Phase Reports
- [Phase 1: AI Provider Infrastructure & Routing](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/phases/PHASE-01-AI-PROVIDER-INFRASTRUCTURE.md)
- [Phase 2: Memory Persistence](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/phases/PHASE-02-MEMORY-PERSISTENCE.md)
- [Phase 3: Reasoning Engine Finalization](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/phases/PHASE-03-REASONING-ENGINE.md)
- [Phase 4: Tool Ecosystem & Security Hardening](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/phases/PHASE-04-TOOL-ECOSYSTEM-SECURITY.md)
- [Phase 5: Vision / Multimodal Architecture Audit](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/phases/PHASE-05-VISION-MULTIMODAL-AUDIT.md)
- [Phase 5A: Multimodal Pre-Implementation Dependency Audit](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/docs/phases/PHASE-05A-PRE-IMPLEMENTATION-AUDIT.md)

---

## Core System Architecture

```
User Voice / API
       │
       ▼
VoicePipeline / FastAPI
       │
       ▼
   AgentCore
       ├── MemoryManager (Working, Short-term, Episodic, Persistent ChromaDB)
       ├── ReasoningEngine (Intent, ExecutionPlanner, PlanExecutor, Reflection)
       ├── ToolDispatcher (13 sandboxed tools, confirmation gates, SSRF blocks)
       └── AIRouter (ProviderRegistry, QuotaManager, HealthMonitor, Metrics)
                 │
                 ▼
          GeminiProvider (gemini-2.5-flash)
```

---

## Quick Start

### 1. Prerequisites
- Python 3.10+ (tested on Python 3.13 / Windows)
- Audio hardware (microphone and speakers)
- (Optional) Google Gemini API Key, Groq API Key, Picovoice Porcupine Key

### 2. Environment Configuration
Copy `.env.example` to `.env` and populate your credentials:
```bash
cp .env.example .env
```

### 3. Dependencies
Install the required packages in order:
```bash
pip install -r requirements-voice.txt
pip install -r requirements-api.txt
pip install -r requirements-agent.txt
```

### 4. Running JARVIS
Launch the unified runtime:
```bash
python -m jarvis.runtime.launcher
```
