# JARVIS Repository State Report

## A. Executive Summary
- **Does it start?** No. Attempting to run `JARVISLauncher._run_async()` stops in `runtime/launcher.py:244` (`_build`) importing `jarvis.core.config` -> `ModuleNotFoundError: No module named 'pydantic'`.
- **Why it stops:**
  1. The active Python (`C:\msys64\ucrt64\bin\python.exe`, Python 3.13.11) is case-sensitive on module names, so `import jarvis` fails against the uppercase `JARVIS/` directory unless `jarvis` is explicitly aliased in `sys.modules`.
  2. Dependency installation in `.venv` timed out/stalled while building `scipy-1.18.1.tar.gz` from source on MSYS2 Python 3.13, leaving `pydantic`, `fastapi`, `uvicorn`, `httpx`, `numpy`, `psutil`, and `cryptography` uninstalled in `.venv`.
  3. `compileall` passes with 0 syntax errors across all packages, but 36 of 137 modules fail to import due to missing third-party packages.

## B. Git State
- **Branch:** `main`
- **HEAD:** `e4e6482316e54d2502d3bc75d6b3bfe2a445bfdc`
- **Untracked files (`git status --short`):**
  - `scratch/live_conversational_e2e.py`
  - `ui/jarvis-core.html`
  - `ui/public/`
  - `ui/src/scripts/hologram_visualizer.js`
- **Tags:** `phase-1-complete` through `phase-9-complete`, `phase-5-audit`, `phase-5a-audit`, `phase-10.1-complete`, `phase-10.2.1-complete` through `phase-10.2.20-complete` (32 tags total).
- **Recent commits (`git log --oneline -30`):**
  - `e4e6482` chore(checkpoint): freeze verified JARVIS baseline before Windows validation
  - `4f36f9b` feat(ui): implement dual-mode desktop HUD presence
  - `41fbbe0` feat(voice): complete phase 10.2.19 streaming voice reasoning
  - `0fd3fba` feat(voice): Phase 10.2.18 - Conversational Voice Intelligence & Full-Duplex Barge-In
  - `7d715bd` feat(reasoning): complete phase 10.2.17 adaptive context intelligence
  - `26c6fe0` feat(perception): complete phase 10.2.16 situational awareness
  - `d93668a` feat(reasoning): complete phase 10.2.15 reasoning convergence
  - `e6c529b` feat(memory): implement Phase 10.2.14 persistent semantic long-term memory and memory-reasoning integration
  - (Earlier commits cover Phases 4–10.2.13.)

## C. Per-Package Table
| Package | File Count (incl. subdirs) | Purpose | Status | Evidence |
|---|---|---|---|---|
| `agent/` | 123 (incl. `action/`, `ai/`, `perception/`, `tools/`) | Agent core, LLM/AI routing, tools, desktop perception/action | BROKEN | `compileall` OK; 8/137 import errors (`numpy`, `httpx`) |
| `api/` | 24 (incl. `routes/`) | FastAPI server, auth, schemas, WebSocket hub | BROKEN | `compileall` OK; 6 import errors (`fastapi`, `pydantic`, `uvicorn`) |
| `core/` | 61 | Configs, event bus, capabilities, credentials, devices | BROKEN | `compileall` OK; 6 import errors (`pydantic`, `cryptography`) |
| `memory/` | 44 (incl. `adapters/`, `embeddings/`, `layers/`) | Multi-layer memory, ChromaDB adapter, Gemini embeddings | WORKS (import) | `compileall` OK; all modules imported cleanly |
| `reasoning/` | 35 | Intent, planner, executor, reflection, policy, task queue | WORKS (import) | `compileall` OK; all modules imported cleanly |
| `runtime/` | 64 | Launcher, service manager, browser/window/device managers | BROKEN | `compileall` OK; 4 import errors (`httpx`, `cryptography`, `psutil`); `launcher.py` stops at `core.config` |
| `voice/` | 31 | Wake word, VAD, STT, TTS, audio pipeline | BROKEN | `compileall` OK; 12 import errors (`numpy`) |
| `tests/` | 40 | Phase-based unit/integration/e2e tests (18 `test_*.py`) | BROKEN | `pytest` collection fails with 18 errors (`numpy`, `pydantic`, `httpx`, `fastapi`) |
| `scratch/` | 121 | Scratch scripts and 30 `test_*.py` files | UNTESTED | Not run |
| `ui/` | 8968 (incl. `node_modules/`, `src-tauri/`) | Tauri + Vite desktop HUD | UNTESTED | Not run |
| `android/` | 63 (incl. `.gradle/`) | Android companion app | UNTESTED | Not run |

## D. Errors Found (Grouped by Root Cause)
1. **Case-sensitive `jarvis` package import on MSYS2 Python 3.13.11:**
   - All 137 modules fail with `ModuleNotFoundError: No module named 'jarvis'` when `JARVIS/` is on `sys.path` without a `jarvis` package alias.
2. **Stalled/incomplete `.venv` dependency installation (`scipy` source build):**
   - `pip install -r requirements-voice.txt` stalled at `scipy-1.18.1.tar.gz` (`Installing build dependencies: started`) on MSYS2 Python 3.13.
   - Missing packages causing 36 module import errors:
     - `numpy` (`voice/pipeline.py:26` -> affects `agent.cognitive_stream` and all 11 `voice.*` modules)
     - `httpx` (`runtime/browser_manager.py:32` -> affects `agent.core`, `agent.tools.*`, `runtime.browser_manager`)
     - `pydantic` (`core/agent_config.py:18`, `core/api_config.py:17`, `core/config.py:19`, `api/schemas.py:25`)
     - `fastapi` (`api/auth.py:30`, `api/ws_hub.py:23`, `api/routes/system.py:18`, `api/routes/voice.py:19`)
     - `uvicorn` (`api/server.py:31`)
     - `cryptography` (`core/devices.py:18` -> affects `core.devices`, `core.pairing`, `core.sessions`, `runtime.remote_gateway`)
     - `psutil` (`runtime/security_copilot.py:33`, `runtime/system_health.py:41`)
3. **Syntax errors (`compileall`):** None (0 errors).
4. **TODO / FIXME / NotImplementedError:**
   - `agent/core.py:749`: `return None  # TODO: wire in MemoryLayer.retrieve(query)`
   - `runtime/activity_supervisor.py:137`: `raise NotImplementedError`
   - `runtime/media.py:115`: `raise NotImplementedError`

## E. Test Inventory and Results
- **`tests/` (18 `test_*.py` files):**
  - `test_phase10_2_19.py`, `test_phase10_2_20.py`, `test_phase10_2_24_voice_e2e.py`, `test_phase10_2_25_agent_tools.py`, `test_phase10_2_26_agent_capability.py`, `test_phase10_2_28_runtime_capabilities.py`, `test_phase10_2_29_live_llm.py`, `test_phase10_2_30_live_acceptance.py`, `test_phase10_2_31_production_hardening.py`, `test_phase10_2_31_provider_readiness.py`, `test_phase10_2_32_conversational_arbitration.py`, `test_phase10_2_33_turn_lifecycle.py`, `test_phase10_2_34_stream_lifecycle.py`, `test_phase10_2_35_production_readiness.py`, `test_phase11_stage1_security.py`, `test_real_world_remediation.py`, `test_streaming_voice.py`, `test_wake_word_openwakeword.py`.
  - **Result:** `pytest tests/ -q --tb=short` failed during collection with **18 errors** (`ModuleNotFoundError` for `numpy`, `pydantic`, `httpx`, `fastapi`).
- **`scratch/` (30 `test_*.py` files):** Not run (UNTESTED).

## F. Specific Checks
- **`core/events.py` (`emit_sync`, `all_events`, `emit`, `on`):** **YES** — `core/events.py` defines `on` (line 59), `emit` (line 120), `emit_sync` (line 159), and `all_events` (line 188).
- **`agent/ai/capability.py` (`CapabilitySet`, `ExtendedCapabilitySet`) & `router.py`:** **NO** for `ExtendedCapabilitySet` — `agent/ai/capability.py` defines `CapabilitySet` (line 60) only (aliased from `provider.CapabilitySet` at line 12). `agent/ai/router.py` imports `CapabilitySet` (line 28) and `Capability, _PROVIDER_TO_CAPABILITY` (line 76).
- **`_PROVIDER_TO_CAPABILITY` imported elsewhere:** **YES** — imported by `agent/ai/router.py:76`.
- **`agent/ai/providers/gemini.py` SDK & models:** Imports `google.generativeai` (lines 158, 181, 365). Package is NOT installed in `.venv`. Uses model name `gemini-flash-latest` (line 74); validity against SDK is `UNKNOWN` without the package installed.
- **Providers in `agent/ai/providers/` & registration:** Only `gemini.py` (`GeminiProvider`) and `__init__.py` exist. `GeminiProvider` is registered in `runtime/launcher.py:272` (`registry.register(GeminiProvider(default_model="gemini-flash-latest"))`).
- **`AgentCore` vs `AIRouter` / `agent/llm.py`:** `AgentCore` accepts `router` (`agent/core.py:63`), uses `self._router.generate(...)` when present (`agent/core.py:247, 681`), and falls back to `self._llm` (`agent/core.py:251`). `AIRouter`, `ProviderRegistry`, `QuotaManager`, `HealthMonitor`, and `MetricsCollector` are instantiated in `runtime/launcher.py:271-281` and passed to `AgentCore`.
- **`ReasoningEngine` `llm_call` wiring:** Wired to `AgentCore.llm_call` (`agent/core.py:141, 176`), which routes through `self._router` if set, otherwise `self._llm`.
- **`MemoryManager` injection & ChromaDB:** `MemoryManager` is injected into `AgentCore` (`runtime/launcher.py:261, 293`; `agent/core.py:61`). Memory uses **both** JSON/local layers and ChromaDB (`memory/adapters/chroma.py:16`, `ChromaLongTermAdapter`, wired in `runtime/launcher.py:255-259` and `api/server.py:89-92`).
- **`ToolResult`, `AIImage`, `MultimodalInput`, `VisionPreprocessor`, Phases 4/5:** `ToolResult` exists in `agent/tools/registry.py:51`. `AIImage`, `MultimodalInput`, `VisionPreprocessor` exist in `agent/ai/vision.py:37, 69, 86`. No `.py` files outside `scratch/`/`docs/` mention "Phase 4" or "Phase 5".
- **Windows-only imports:** **YES** — `pycaw` (`agent/tools/system.py:368`), `win32job`/`win32process`/`win32api`/`win32con` (`agent/tools/remote_terminal.py:34-37`), `win32crypt` (`core/credentials.py:32`), `winreg` (`runtime/browser_manager.py:110, 187`), and `ctypes.windll` (`agent/action/*`, `runtime/daily_rhythm.py`, `runtime/display_manager.py`, `runtime/window_manager.py`). Most are guarded by `sys.platform == "win32"` or `try/except`.

## G. Environment Variables Table
| Variable | Where Read | Required / Optional |
|---|---|---|
| `GEMINI_API_KEY` | `agent/ai/providers/gemini.py:147`, `core/capabilities.py:277`, `memory/embeddings/gemini.py:21` | Optional (empty string default; required for Gemini/embeddings) |
| `JARVIS_GROQ_API_KEY` | `core/agent_config.py:141` | Optional (legacy fallback) |
| `JARVIS_MISTRAL_API_KEY` | `core/agent_config.py:164` | Optional (legacy fallback) |
| `JARVIS_DATA_DIR` | `memory/manager.py:574`, `runtime/proactivity.py:176` | Optional (defaults to `"data"` / local store dir) |
| `LOCALAPPDATA` | `runtime/browser_manager.py:73` | Optional (defaults to `~`) |
| `.env` (via `BaseSettings` / `load_dotenv`) | `__init__.py:25-27`, `core/config.py:27`, `core/agent_config.py:26`, `core/api_config.py:26` | Optional |

## H. Duplicates, Dead Files, and Missing Files
- **Untracked/extra files:** `scratch/live_conversational_e2e.py`, `ui/jarvis-core.html`, `ui/public/`, `ui/src/scripts/hologram_visualizer.js`.
- **Empty asset/model directories:** `assets/sounds/` (0 files), `models/wake_words/` (0 files).
- **Missing `google-generativeai` in requirements:** `agent/ai/providers/gemini.py` imports `google.generativeai`, which is not listed in `requirements-agent.txt`, `requirements-api.txt`, or `requirements-voice.txt`.

## I. Top 10 Blockers (Ordered for Boot)
1. **Use standard Windows Python (not MSYS2 Python)** or install `jarvis` as an editable package so `import jarvis` resolves `JARVIS/` case-insensitively.
2. **Install `pydantic` and `pydantic-settings`** (blocks `core/config.py`, `core/agent_config.py`, `core/api_config.py`, `runtime/launcher.py:244`).
3. **Install `httpx`** (blocks `runtime/browser_manager.py:32`, `agent/core.py`, `agent/tools/*`).
4. **Install `fastapi` and `uvicorn`** (blocks `api/server.py`, `api/auth.py`, `api/ws_hub.py`, `api/routes/*`).
5. **Install `cryptography`** (blocks `core/devices.py:18`, `core/pairing.py`, `core/sessions.py`, `runtime/remote_gateway.py`).
6. **Install `psutil`** (blocks `runtime/security_copilot.py:33`, `runtime/system_health.py:41`).
7. **Install `numpy` (and prebuilt `scipy` wheel on Windows Python)** (blocks `voice/pipeline.py:26`, `agent/cognitive_stream.py`, and all `voice/*` modules).
8. **Add `google-generativeai` to requirements and install it** (blocks `GeminiProvider` in `agent/ai/providers/gemini.py`).
9. **Install `chromadb`** (blocks `ChromaLongTermAdapter` in `memory/adapters/chroma.py:37` from persisting long-term memory).
10. **Configure `GEMINI_API_KEY` (or Groq/Mistral keys) in `.env`** for live LLM/embedding calls.
