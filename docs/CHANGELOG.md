# Changelog

All notable changes and architectural phase completions for the JARVIS project are documented in this file.

---

## [Phase 5A] - Pre-Implementation Dependency Audit
### Completed
- Audited all call sites of `AIMessage`, `AIRequest`, and raw image byte buffers.
- Audited all callers of `AgentCore.handle()`, identifying `VoicePipeline` strict positional signature requirements.
- Audited callers of `ReasoningEngine.process()` and verified `AgentCore` as the sole production consumer.
- Audited `ToolResult` usage across `ToolDispatcher`, `PlanExecutor`, and all 13 tools.
- Formulated backward-compatible function signatures using optional keyword parameters.
- Designed `VisionPreprocessor` contract and `AIImage` abstraction.
- Established the implementation dependency graph and file manifest.

---

## [Phase 5] - Vision / Multimodal Architecture Audit
### Completed
- Conducted full-workspace audit of existing vision and multimodal capabilities.
- Verified that `ProviderCapability.VISION` and `AIRouter` routing foundation are structurally sound.
- Identified primary blockers: `AgentCore.handle()` and `ReasoningEngine.process()` are strictly text-bound.
- Discovered hardcoded `"image/jpeg"` MIME type in `GeminiProvider`.
- Identified missing visual payload return in `take_screenshot` tool.
- Formulated P0-P3 action plan and architectural failure matrix.

---

## [Phase 4] - Tool Ecosystem & Security Hardening
### Added
- Standardized `ToolStatus` enum and `ToolResult` dataclass in `agent/tools/registry.py`.
- Normalized execution wrapping in `ToolDispatcher` ensuring every tool invocation returns a machine-readable `ToolResult`.
- Added sensitive credential file blocking (`.env`, `.ssh`, `id_rsa`, `id_ed25519`, `.pem`, `.key`) in `agent/tools/files.py`.
- Added conditional user confirmation to `write_file` when the target file already exists on disk.
- Added user confirmation gating to `launch_app` and `kill_process`.
- Implemented foundational SSRF mitigations in `fetch_page` by validating resolved host IP addresses against loopback and RFC 1918 private ranges.
- Updated `PlanExecutor._exec_tool` to inspect `result.success` instead of raw function completion.

---

## [Phase 3] - Reasoning Engine Finalization
### Added
- Integrated `ReasoningEngine` as the primary execution path in `AgentCore._run_via_reasoning()`.
- Implemented dynamic capability propagation: updated `LLMCallable` to accept optional `ProviderCapability` sets and forward them to `AgentCore.llm_call()` and `AIRouter`.
- Multi-step DAG planning with dependency resolution, timeouts, and cancellation in `PlanExecutor`.
- Post-execution heuristic confidence scoring and failure classification in `ReflectionEngine`.
- Background priority task processing via `TaskQueue`.
- Verified `suggest_policy_adjustment` hook as a documented no-op for future offline learning.

---

## [Phase 2] - Memory Persistence
### Added
- `EmbeddingProvider` base class and `GeminiEmbeddingProvider` using Google `text-embedding-004`.
- Production `ChromaLongTermAdapter` backed by a local persistent ChromaDB store at `.jarvis/chroma_db`.
- Dedicated `remember_fact` agent tool for deliberate long-term memory recording.
- Converted `MemoryItem.id` across all memory types from integer to string UUIDs.
- Wired a single shared `MemoryManager` instance across `AgentCore`, `ReasoningEngine`, and `MemoryLayerService` in `runtime/launcher.py`.

---

## [Phase 1] - AI Provider Infrastructure & Routing
### Added
- Unified, provider-agnostic `AIProvider` base class and standardized request/response models (`AIRequest`, `AIResponse`, `AIMessage`).
- Granular `ProviderCapability` model and `CapabilityMatcher`.
- Dynamic, thread-safe `ProviderRegistry`.
- Multi-strategy `AIRouter` supporting `BEST_AVAILABLE`, `PREFERRED_PROVIDER`, `ROUND_ROBIN`, `FAILOVER`, and data governance routing.
- Active circuit-breaker `HealthMonitor` with background probing.
- Sliding-window `QuotaManager` and rolling latency/error `MetricsCollector`.
- Concrete `GeminiProvider` adapter supporting function calling and inline vision bytes.
- Integrated `AIRouter` into `AgentCore.llm_call()` and `_agentic_loop_ai()`.
