# JARVIS Engineering Roadmap

## Overview
This roadmap tracks the development progression of the JARVIS personal assistant. Status classifications reflect actual verified workspace state.

---

## Phase Status Summary

| Phase | Description | Status | Verification Level |
| :--- | :--- | :--- | :--- |
| **Phase 1** | AI Provider Infrastructure & Routing | **COMPLETE** | Structurally Verified; Mock Verified; Live QA Pending |
| **Phase 2** | Layered Memory & ChromaDB Persistence | **COMPLETE** | Structurally Verified; Mock Verified; Live QA Pending |
| **Phase 3** | Reasoning Engine Finalization & Capability Routing | **COMPLETE** | Structurally Verified; Mock Verified; Live QA Pending |
| **Phase 4** | Tool Ecosystem Standardization & Security Gates | **COMPLETE** | Structurally Verified; Unit Tested; Live QA Pending |
| **Phase 5** | Vision & Multimodal Architecture Audit | **AUDIT COMPLETE** | Audit Complete — Needs Fixes |
| **Phase 5A**| Multimodal Pre-Implementation Dependency Audit | **AUDIT COMPLETE** | Audit Complete — Ready for Implementation |
| **Phase 5B**| Multimodal Implementation | **NOT STARTED** | Pending Implementation Plan Execution |
| **Phase 10**| Core Runtime Remediation & Hardening | **COMPLETE** | Production Verified; 246/246 Tests Passed |
| **Phase 11**| Productization: Windows + Android Remote Client | **IN PROGRESS** | Stage 1 Complete (Remote Security & Pairing Hardened) |

---

## Detailed Phase Breakdown

### Phase 1 — AI Provider Infrastructure & Routing
- **Objective**: Decouple agent reasoning from specific model SDKs via dynamic routing, health monitoring, and quota tracking.
- **Key Deliverables**: `AIProvider`, `AIRequest`, `AIMessage`, `AIRouter`, `ProviderRegistry`, `QuotaManager`, `HealthMonitor`, `GeminiProvider`.
- **Status**: COMPLETE. Active in `AgentCore` and `runtime/launcher.py`.

### Phase 2 — Memory Persistence
- **Objective**: Implement long-term vector-backed persistent memory using ChromaDB and Google embeddings without altering memory tiers.
- **Key Deliverables**: `EmbeddingProvider`, `GeminiEmbeddingProvider`, `ChromaLongTermAdapter`, `remember_fact` tool, string UUID migration.
- **Status**: COMPLETE. Active in `runtime/launcher.py` and `MemoryManager`.

### Phase 3 — Reasoning Engine Finalization
- **Objective**: Establish autonomous multi-step DAG planning, execution, reflection, and capability propagation to `AIRouter`.
- **Key Deliverables**: `IntentClassifier`, `ExecutionPlanner`, `PlanExecutor`, `ReflectionEngine`, `TaskQueue`, capability-aware `llm_call`.
- **Status**: COMPLETE. Verified in `scratch/verify_capabilities.py` and `scratch/test_reflection.py`.

### Phase 4 — Tool Ecosystem & Security Hardening
- **Objective**: Standardize machine-readable `ToolResult` outputs across all tools and implement filesystem, process, and SSRF security safeguards.
- **Key Deliverables**: `ToolResult`, `ToolStatus`, `_check_path` credential blocking, conditional file overwrite confirmation, `fetch_page` SSRF IP check.
- **Status**: COMPLETE. All 13 tools refactored and active.

### Phase 5 — Vision / Multimodal Architecture Audit
- **Objective**: Audit existing multimodal paths and identify why visual perception was blocked.
- **Findings**: Input boundaries (`AgentCore`, `ReasoningEngine`) are text-bound; `GeminiProvider` hardcodes JPEG; image preprocessing is absent; `take_screenshot` drops visual bytes.
- **Status**: AUDIT COMPLETE — NEEDS FIXES.

### Phase 5A — Pre-Implementation Dependency Audit
- **Objective**: Map call sites and blast radius for `AIImage`, `AgentCore.handle()`, `ReasoningEngine.process()`, and `ToolResult`.
- **Findings**: Backward-compatible optional keyword arguments protect `VoicePipeline` and text consumers. Manifest and dependency graph constructed.
- **Status**: AUDIT COMPLETE — READY.

---

## Immediate Next Work (Phase 5 Implementation)
1. **Foundation (`agent/ai/vision.py`)**: Implement `AIImage` and `VisionPreprocessor` (format detection, downsampling, size validation).
2. **Types (`agent/ai/provider.py`, `agent/tools/registry.py`)**: Update `AIMessage.images` and add `ToolResult.images`.
3. **Provider (`agent/ai/providers/gemini.py`)**: Support dynamic MIME types from `AIImage`.
4. **Tool (`agent/tools/system.py`)**: Update `take_screenshot` to attach `AIImage` to `ToolResult`.
5. **Agent & Reasoning (`agent/core.py`, `reasoning/__init__.py`)**: Expose backward-compatible multimodal arguments in `handle()` and `process()`.
6. **Proof Testing (`scratch/verify_vision_routing.py`)**: Validate vision routing with zero regressions across text paths.

---

## Deferred & Future Work
- **Phase 6**: Camera Service & Real-Time Desktop Observation (WebSocket frame ingestion).
- **Phase 7**: Transport-Level SSRF Hardening (redirect validation, DNS rebinding mitigations, IPv6 link-local filtering).
- **Phase 8**: Local Open-Source Models (Ollama/vLLM adapters for complete offline operation).
- **Phase 9**: Automated Policy Tuning (activating the `suggest_policy_adjustment` hook in `ReflectionEngine`).
