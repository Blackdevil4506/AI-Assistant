# JARVIS — Phase 5: Vision / Multimodal Architecture Audit

## Status
AUDIT COMPLETE — NEEDS FIXES

## Phase Objective
Perform an exhaustive architectural and dependency audit across the entire JARVIS workspace to evaluate existing multimodal readiness, trace end-to-end execution paths from user input down to provider SDK calls, identify exact architectural bottlenecks blocking vision perception, and formulate a targeted, non-destructive implementation plan.

## Scope
- Comprehensive audit of `agent/ai/provider.py`, `agent/ai/capability.py`, `agent/ai/router.py`, `agent/ai/providers/gemini.py`.
- Audit of entry-point boundaries: `AgentCore.handle()` and `ReasoningEngine.process()`.
- Evaluation of current image representations in `AIMessage` and `AIRequest`.
- Audit of screen capture tool (`take_screenshot`) and camera event stubs.
- Privacy, memory persistence, and token-consumption security analysis for visual data.
- Construction of a multimodal failure matrix, maturity scorecard, and P0-P3 prioritized task backlog.

## Out of Scope
- Implementing multimodal code changes or modifying source files during the audit.
- Redesigning `AIRouter`, `ProviderRegistry`, `ToolDispatcher`, or `MemoryManager`.
- Real-time video frame processing or WebRTC camera streaming architecture.

## Architecture Before the Audit (Current State)
The lower AI provider infrastructure structurally accommodates vision: `ProviderCapability.VISION` exists, `AIRouter` routes requests requiring vision to vision-capable providers, and `GeminiProvider` implements inline image serialization. However, the upper layers are completely text-bound:

```
User Turn
   │
   ▼
AgentCore.handle(text: str)  ◄─── [BLOCKED: Only accepts string]
   │
   ▼
ReasoningEngine.process(text: str, context) ◄─── [BLOCKED: Only accepts string]
   │
   ▼
AIRouter.route() ◄─── [READY: Capability matching and routing work]
   │
   ▼
GeminiProvider ◄─── [PARTIAL: Hardcodes "image/jpeg", no dimension/size checks]
```

Furthermore, while `take_screenshot` captures the screen via Pillow, it merely writes a file to disk and returns a path string to `ToolDispatcher`; visual data is never provided to the LLM.

## Major Audit Findings

### 1. Provider & Routing Foundation is Solid
- `ProviderCapability.VISION` is defined in `agent/ai/provider.py` and mapped to `Capability.VISION` in `agent/ai/capability.py`.
- `AIRouter` automatically infers `ProviderCapability.VISION` when an `AIRequest` contains messages with images:
  ```python
  if any(m.images for m in self.messages):
      required.add(ProviderCapability.VISION)
  ```
- If a caller targets a provider lacking vision, `AIRouter` correctly filters it out and triggers failover to a vision-capable candidate (`GeminiProvider`).

### 2. Upper Input Boundaries are Strictly Text-Bound (P0 Blocker)
- `AgentCore.handle(self, text: str) -> str` in `agent/core.py:184` accepts only text.
- `ReasoningEngine.process(self, text: str, context: MemoryContext) -> ReasoningResult` in `reasoning/__init__.py:177` accepts only text.
- User-provided images cannot enter the system via voice, API, or CLI without raising type errors.

### 3. Image Representation is Primitive (P1 Architecture Flaw)
- `AIMessage.images` is typed as `Optional[List[bytes]] = None`.
- Raw byte buffers carry no format, MIME type, or dimension metadata.
- In `agent/ai/providers/gemini.py:416`, the MIME type is hardcoded:
  ```python
  "inline_data": {
      "mime_type": "image/jpeg",
      "data": base64.b64encode(img_bytes).decode(),
  }
  ```
  Sending PNG, WebP, or GIF image bytes produces invalid Gemini SDK payloads.

### 4. Zero Image Preprocessing (P1 Risk)
- There is no image preprocessing or validation service.
- Passing raw 4K/8K screenshots (several megabytes of uncompressed bitmap data) directly into cloud APIs will cause massive token consumption, severe latency, and payload size limit errors.

### 5. Blind Tool Execution for Vision (P2 Flaw)
- `take_screenshot` in `agent/tools/system.py:425` saves a PNG to `~/Desktop` and returns `ToolResult(status=SUCCESS, data="Screenshot saved to ...")`.
- The visual data is completely dropped; the reasoning engine and LLM remain blind to what is on the screen.

### 6. Visual Memory Governance
- Raw image bytes must never be persisted to `ChromaLongTermAdapter` or `episodes.json`.
- Visual memory must be purely semantic: an image is processed by a vision model into descriptive text, and only the semantic description is stored in persistent memory.

## Architectural Scorecard

| Area | Score | Status | Notes |
| :--- | :--- | :--- | :--- |
| **Provider Abstraction** | 9/10 | Solid | `AIRequest` / `AIMessage` supports images; lacks MIME metadata. |
| **Vision Capability Model** | 10/10 | Verified | Properly mapped in `capability.py` and `provider.py`. |
| **AIRouter Integration** | 10/10 | Verified | Correctly infers capability from messages; selects vision provider. |
| **Gemini Vision Adapter** | 6/10 | Needs Fixes | Hardcodes `image/jpeg`; lacks validation. |
| **Image Preprocessing** | 0/10 | Missing | No downscaling, compression, or format validation exists. |
| **Screen Capture Tool** | 4/10 | Deficient | Saves to disk; drops visual bytes from LLM. |
| **Camera Abstraction** | 0/10 | Missing | Only stub event names in `api/ws_hub.py`. |
| **AgentCore Integration** | 0/10 | Blocked | Text-only signature blocks multimodal flow. |
| **Reasoning Integration** | 0/10 | Blocked | Text-only signature blocks multimodal flow. |
| **Visual Memory Strategy** | 7/10 | Policy Set | Must remain text-only semantic storage. |

## Failure Matrix

| Failure Mode | Detection Point | Expected Behavior | Recovery / Fallback |
| :--- | :--- | :--- | :--- |
| **Malformed Image Bytes** | Vision Preprocessor | Reject before network call with clear error | `AIProviderError("Invalid image header")` |
| **Oversized Image (>10MB)**| Vision Preprocessor | Downscale & compress to target bounds (2048px) | Automatic downsample |
| **Unsupported Format** | Vision Preprocessor | Transcode to PNG/JPEG | Reject if unreadable |
| **No Vision Provider Up** | `AIRouter.route()` | Return `AIUnavailableError` | Graceful agent response to user |
| **Screenshot Failure** | `take_screenshot` | Return `ToolResult(status=FAILURE)` | Reflection handles retry/replan |
| **User Denies Perms** | `ToolDispatcher` | Return `ToolResult(status=DENIED)` | Execution halts cleanly |

## P0 / P1 / P2 / P3 Action Plan

### P0 — Critical Blockers (Required for Multimodal Flow)
1. **AgentCore & ReasoningEngine Signatures**: Extend `AgentCore.handle()` and `ReasoningEngine.process()` with backward-compatible optional image arguments or a `MultimodalInput` wrapper.

### P1 — Architecture & Stability (Required for Safe Operation)
2. **`AIImage` Abstraction**: Replace raw `bytes` with a structured `AIImage(data: bytes, mime_type: str, width: int, height: int)`.
3. **Gemini Adapter MIME Fix**: Update `GeminiProvider._messages_to_contents()` to inspect `AIImage.mime_type`.
4. **Vision Preprocessor Service**: Implement `VisionPreprocessor` to resize images (max 2048px edge), compress (JPEG/WebP), and validate magic bytes before dispatching to `AIRouter`.

### P2 — Tool Integration
5. **Multimodal ToolResult**: Allow `ToolResult` to carry optional `images: Optional[List[AIImage]]` so `take_screenshot` feeds visual context directly to the reasoning engine.

### P3 — Future Capabilities
6. **Camera Service**: WebSocket snapshot ingestion for live desktop or webcam sessions.

## Testing & Validation State
- Structural Audit: Complete. All call paths traced.
- Provider capabilities verified via existing `scratch/verify_capabilities.py`.
- Status: AUDIT COMPLETE — NEEDS FIXES.

## Git Checkpoint
- **Checkpoint Tag**: `phase-5-audit`
- **Parent Checkpoint**: `72764c5ffaa6e995b8b9632576bc06048efa785f` (`phase-4-complete`)
- **Baseline Commit**: `837f5090afc1b31e074ca6f24315ed0d79017183`
- **Type**: Historical documentation checkpoint (Architecture Audit).
- **Notice**: Checkpoint reconstructed from the current verified repository state and available audit/history artifacts; this commit documents the completed Phase 5 architecture audit and does not claim to represent the Phase 5 multimodal implementation.

## Final Verdict
AUDIT COMPLETE — NEEDS FIXES
The routing and provider foundations are completely sound, but multimodal interaction is blocked at the input boundaries (`AgentCore`, `ReasoningEngine`) and lacks preprocessing safeguards and MIME-type handling.
