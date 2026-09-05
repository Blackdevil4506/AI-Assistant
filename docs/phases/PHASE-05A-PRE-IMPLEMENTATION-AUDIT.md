# JARVIS — Phase 5A: Pre-Implementation Dependency Audit

## Status
AUDIT COMPLETE — READY

## Phase Objective
Perform an exhaustive code-level dependency and call-site audit across the entire JARVIS workspace prior to making any code modifications for Phase 5. Determine the precise blast radius of introducing `AIImage`, `MultimodalInput`, `VisionPreprocessor`, and multimodal `ToolResult` payloads, identify every caller of key interfaces, and formulate backward-compatible signatures that guarantee zero regressions across voice, API, tools, and reasoning.

## Scope
- Call-site audit of `AIMessage`, `AIRequest`, `images`, and `List[bytes]`.
- Call-site audit of `AgentCore.handle()` across runtime, voice pipeline, API, WebSocket, and tests.
- Call-site audit of `ReasoningEngine.process()` and its collaborators.
- Call-site audit of `ToolResult` in `ToolDispatcher`, `PlanExecutor`, `ReflectionEngine`, and all tools.
- Detailed trace of the `take_screenshot` tool pipeline to determine where visual bytes must be injected.
- Architectural definition of the `VisionPreprocessor` boundary (file location, classes, validation rules).
- Design of an isolated proof test to verify vision capability routing in `AIRouter`.
- Backward compatibility verification for text-only operations.
- Implementation dependency graph, file change manifest, and implementation order.

## Out of Scope
- Code implementation, refactoring, or bug fixing (this document represents a pre-implementation checkpoint).
- Modifying `AIRouter`, `ProviderRegistry`, `ToolDispatcher`, or `MemoryManager`.

## Architecture Before Implementation
Currently, `AgentCore` and `ReasoningEngine` expose single-argument text APIs:
- `AgentCore.handle(text: str)`
- `ReasoningEngine.process(text: str, context: MemoryContext)`

In `agent/tools/registry.py`, `ToolResult` contains only string data:
- `ToolResult(status, data: str, error, tool_name, metadata)`

In `agent/ai/provider.py`, `AIMessage` accepts raw bytes:
- `AIMessage.images: Optional[List[bytes]] = None`

## Call-Site Audit Findings

### 1. `AIMessage` & `AIImage`
- **Call-Sites**:
  - `agent/ai/provider.py:106`: `images: Optional[List[bytes]] = None`.
  - `agent/ai/provider.py:137`: `if any(m.images for m in self.messages): required.add(ProviderCapability.VISION)`.
  - `agent/ai/providers/gemini.py:411-420`: Iterates `msg.images` and base64 encodes data into `inline_data` parts with hardcoded `"image/jpeg"`.
  - `agent/core.py:140, 381-385`: Instantiates `AIMessage` during `llm_call` and `_agentic_loop_ai._to_ai_messages`.
  - `agent/ai/context_strategy.py:222-245`: Token truncation and summarization inspect `m.content`.
- **Blast Radius & Compatibility**:
  - Modifying `AIMessage.images` from `List[bytes]` to `List[AIImage]` without backward compatibility will break any consumer expecting raw bytes.
  - **Resolution**: Define `AIImage(data: bytes, mime_type: str = "image/png", width: int = None, height: int = None)`. Update `AIMessage.images` to accept `Optional[List[Union[AIImage, bytes]]]`. In `__post_init__` or properties, normalize raw `bytes` to `AIImage(data=b, mime_type="image/jpeg")`.

### 2. `AgentCore.handle()`
- **Call-Sites**:
  - `voice/pipeline.py:103, 143, 456`: `VoicePipeline.set_response_handler(agent.handle)` invokes `response = await self._response_handler(transcript)`.
  - `runtime/launcher.py:309`: Connects voice pipeline to `self._agent.handle`.
  - Direct unit tests and scripts: `await agent.handle("hello")`.
- **Blast Radius & Compatibility**:
  - Changing `handle(text: str)` to require a `UserTurn` or `MultimodalInput` object as the first parameter **immediately breaks `VoicePipeline` at runtime** (`TypeError: missing required positional argument`).
  - **Safest Signature**:
    ```python
    async def handle(
        self,
        text: Optional[str] = None,
        *,
        images: Optional[List[Union[AIImage, bytes]]] = None,
        turn: Optional[MultimodalInput] = None,
    ) -> str:
    ```
    If `turn` is provided, `text` and `images` are unpacked. If `text` is passed positionally, `handle("Hello")` continues working unchanged.

### 3. `ReasoningEngine.process()`
- **Call-Sites**:
  - `agent/core.py:268`: `result = await self._reasoning.process(user_text, context)`.
  - Note: `AgentCore` is the **only production runtime caller** of `ReasoningEngine.process()`.
- **Safest Signature**:
  ```python
  async def process(
      self,
      text: str,
      context: "MemoryContext",
      *,
      images: Optional[List[Union[AIImage, bytes]]] = None,
  ) -> ReasoningResult:
  ```
  Calling `process(text, context)` with two arguments remains 100% valid.

### 4. `ToolResult` & Multimodal Returns
- **Call-Sites**:
  - `agent/tools/registry.py:48`: Definition.
  - `agent/dispatcher.py:98-103`: Logs `result.data[:120]`, emits preview `result.data[:200]`, checks `result.success`.
  - `reasoning/executor.py:308-310`: `PlanExecutor` extracts `result.data` into `state.step_context`.
  - `reasoning/reflection.py`: Heuristics check error substrings in `result.data`.
  - 13 tool implementations across `agent/tools/*.py`.
- **Safest Extension**:
  Add an optional `images` field to `ToolResult`:
  ```python
  @dataclass
  class ToolResult:
      status: ToolStatus
      data: str
      error: Optional[str] = None
      tool_name: Optional[str] = None
      metadata: Optional[Dict[str, Any]] = None
      images: Optional[List[AIImage]] = None   # <--- Multimodal payload
  ```
  - Default is `None`; existing tools require zero modifications.
  - `data: str` retains human-readable text (e.g. `"Screenshot captured and saved to ~/Desktop/screenshot.png"`).
  - Event bus emission of `result.data[:200]` remains unaffected and does not attempt to serialize binary image data.

### 5. Screen Capture Flow
- **Current Flow**:
  1. `reasoning/planner.py:543`: Planner identifies screenshot intent, generates step `("take_screenshot", {})`.
  2. `agent/tools/system.py:425`: `take_screenshot()` captures screen via `PIL.ImageGrab.grab().save(path)`.
  3. `take_screenshot()` returns `ToolResult(status=SUCCESS, data=f"Screenshot saved to {path}.")`.
  4. Visual data is lost; only path string survives into `PlanExecutor` step context.
- **Target Flow**:
  1. `take_screenshot()` captures PIL Image and saves file to desktop.
  2. In-memory PIL Image is converted to an `AIImage` (via `VisionPreprocessor`).
  3. `take_screenshot()` returns `ToolResult(status=SUCCESS, data=..., images=[ai_image])`.
  4. `PlanExecutor` / `AgentCore` injects `ai_image` into subsequent `AIRequest` messages.

### 6. Vision Preprocessing Boundary
- **Recommended Location**: `agent/ai/vision.py`
- **Class**: `VisionPreprocessor`
- **Core Responsibilities**:
  - Ingests `bytes`, `Path`, `str`, or `PIL.Image.Image`.
  - Sniffs MIME type via magic bytes (`\x89PNG`, `\xff\xd8\xff`, `RIFF...WEBP`).
  - Enforces size limit (e.g. 10 MB).
  - Downsamples images exceeding max dimension (2048px) preserving aspect ratio.
  - Normalizes color channels (RGBA/CMYK -> RGB if JPEG).
  - Returns standardized, immutable `AIImage`.

### 7. Routing Proof Test Design
To prove that an `AIRequest` containing an image triggers `ProviderCapability.VISION` and selects a vision-capable provider:
- Build `scratch/verify_vision_routing.py` using `MockAIRouter` and mock providers.
- Register `MockVisionProvider` (with `VISION`) and `MockTextProvider` (without `VISION`).
- Send request with `AIMessage(images=[AIImage(...)])`.
- Assert `AIRouter` excludes `MockTextProvider` with `"missing capabilities: ['VISION']"`.
- Assert `selected_provider == "mock_vision"`.

## Implementation Dependency Graph

```
[VisionPreprocessor (agent/ai/vision.py)]
              │ (Validates, detects MIME, downsamples)
              ▼
          [AIImage] ──────────────────────────┐
              │                               │
        [MultimodalInput]                     │
              │                               │
[AgentCore.handle(text, images)]              │
              │                               │
[ReasoningEngine.process(text, ctx, images)]  │
              │                               │
[RoutingRequest(req, VISION)]                 │
              │                               │
          [AIRouter] ─────────────────────┐   │
              │                           │   │
  [GeminiProvider / Vision Provider]      │   │
                                          │   │
                                          │   │
  [take_screenshot (system.py)]           │   │
              │                           │   │
  [ToolResult(data, images=[AIImage])]    │   │
              │                           │   │
  [PlanExecutor / AgentCore] ─────────────┘   │
              │                               │
              └───────────────────────────────┘
```

## Manifest of Changes for Implementation

### Files That Will Need Modification
1. [`agent/ai/provider.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/ai/provider.py): Add `AIImage` dataclass, update `AIMessage.images` typing and normalization.
2. [`agent/ai/providers/gemini.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/ai/providers/gemini.py): Update `_messages_to_contents()` to inspect `AIImage.mime_type` instead of hardcoding `"image/jpeg"`.
3. [`agent/tools/registry.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/tools/registry.py): Add `images: Optional[List[AIImage]] = None` to `ToolResult`.
4. [`agent/tools/system.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/tools/system.py): Update `take_screenshot` to populate `ToolResult.images`.
5. [`agent/core.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/core.py): Update `handle()` and `llm_call()` with optional image kwargs.
6. [`reasoning/__init__.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/__init__.py): Update `ReasoningEngine.process()` with optional image kwargs.

### New Files That Will Be Created
1. `agent/ai/vision.py`: Houses `AIImage`, `VisionPreprocessor`, and format validation.
2. `scratch/verify_vision_routing.py`: Standalone proof test validating routing based on `ProviderCapability.VISION`.

### Files That MUST NOT Be Modified
- `agent/ai/router.py`: Routing algorithm, blacklisting, quota management, and capability matching already fully support `ProviderCapability.VISION`.
- `agent/ai/registry.py`: ProviderRegistry catalog is already complete.
- `agent/dispatcher.py`: ToolDispatcher already transparently handles `ToolResult`.
- `memory/*`: Vector database storage must remain strictly text/vector based.

## Implementation Order
1. **Foundation**: Create `agent/ai/vision.py` (`AIImage`, `VisionPreprocessor`).
2. **Types**: Update `AIMessage` in `agent/ai/provider.py` and `ToolResult` in `agent/tools/registry.py`.
3. **Provider**: Update `GeminiProvider._messages_to_contents` to read `AIImage.mime_type`.
4. **Tool**: Update `take_screenshot` to attach `AIImage` to `ToolResult`.
5. **Agent & Reasoning**: Update `AgentCore.handle()` and `ReasoningEngine.process()` optional kwargs.
6. **Verification**: Run `verify_vision_routing.py` and confirm zero regressions across text-only paths.

## Git Checkpoint
- **Checkpoint Tag**: `phase-5a-audit`
- **Parent Checkpoint**: `86cb8b7ca8504b2d7b8d7e8878b9b1777c831acd` (`phase-5-audit`)
- **Baseline Commit**: `837f5090afc1b31e074ca6f24315ed0d79017183`
- **Type**: Historical documentation checkpoint (Pre-Implementation Audit).
- **Notice**: Checkpoint reconstructed from the current verified repository state and available audit/history artifacts; this commit documents the Phase 5A pre-implementation dependency audit and does not claim to reproduce or represent the Phase 5B implementation commit.

## Final Verdict
AUDIT COMPLETE — READY FOR IMPLEMENTATION
The dependency audit is complete. All call sites, signature constraints, and backward-compatibility shims are mapped and ready for implementation.

