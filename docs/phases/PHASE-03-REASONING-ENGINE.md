# JARVIS — Phase 3: Reasoning Engine Finalization

## Status
COMPLETE

## Phase Objective
Finalize the existing Reasoning Engine architecture (`reasoning/`) without rebuilding it. Enable dynamic capability propagation from reasoning steps down to `AIRouter`, connect `MemoryManager` context, ensure robust execution planning, step retries, replanning, heuristic/LLM-assisted reflection, confirmation gating, and backward-compatible callable signatures.

## Scope
- Intent classification with confidence scoring and clarification triggers (`reasoning/intent.py`).
- Deterministic and dynamic multi-step execution planning (`reasoning/planner.py`).
- Directed acyclic graph (DAG) step execution with dependency resolution, timeouts, and cancellations (`reasoning/executor.py`).
- Priority-queued background task processing (`reasoning/task_queue.py`).
- Post-execution confidence scoring, failure classification, and self-reflection (`reasoning/reflection.py`).
- Domain-specific reasoning policies and safety thresholds (`reasoning/policy.py`).
- Capability propagation from `ReasoningEngine` and `LLMCallable` to `AgentCore.llm_call` and `AIRouter`.
- Runtime integration via `ReasoningEngineService` in `runtime/launcher.py`.

## Out of Scope
- Dynamic automated runtime policy learning/tuning (`suggest_policy_adjustment` remains a documented hook/no-op).
- Direct ingestion of multimodal image payloads into `ReasoningEngine.process()` (deferred to Phase 5).
- Replacement or redesign of `ToolDispatcher` (all tool execution remains strictly routed through dispatcher).

## Architecture Before the Phase
Before Phase 3, the reasoning engine prototype was largely isolated from the Phase 1 `AIRouter`. Crucially, `LLMCallable` accepted only a raw string prompt:
```
ReasoningEngine ──► LLMCallable(prompt: str) ──► AgentCore.llm_call(prompt) ──► AIRouter
```
Because capability requirements could not be passed through this boundary, `AIRouter` defaulted to basic text-generation capability assumptions, losing the ability for specialized reasoning steps (coding, structured json, vision) to request required model capabilities.

## Architecture After the Phase
Phase 3 updated the callable contracts and execution pipeline to propagate required capabilities directly to `AIRouter`:

```
User Turn
   │
   ▼
AgentCore._run_via_reasoning()
   │
   ▼
ReasoningEngine.process(text, context)
   │
   ├── IntentClassifier.classify(text, context)
   │         │
   │         ▼
   ├── ExecutionPlanner.plan(intent, context)
   │         │
   │         ▼
   ├── PlanExecutor._run_loop()
   │         ├── _exec_tool() ────► AgentCore.execute_tool() ──► ToolDispatcher
   │         └── _exec_llm()  ────► AgentCore.llm_call(prompt, capabilities)
   │                                           │
   │                                           ▼
   │                                     AIRouter.generate(RoutingRequest)
   │                                           │ (Matches required capabilities)
   │                                           ▼
   │                                     ProviderRegistry ──► Model Provider
   ▼
ReflectionEngine.evaluate(plan, result, context)
   │
   ├── If failed & retriable ──► Retry step
   ├── If failed & replan    ──► Replan & re-execute
   └── Returns ReasoningResult to AgentCore
```

## Major Components

### 1. Intent Classifier (`reasoning/intent.py`)
Classifies user utterances into categories (`SYSTEM_CONTROL`, `FILE_OPERATION`, `WEB_SEARCH`, `CONVERSATION`, `COMPLEX_TASK`, etc.) with confidence scores. Triggers clarification if confidence is below threshold or if entities are ambiguous.

### 2. Execution Planner (`reasoning/planner.py`)
Translates classified intents into `ExecutionPlan` objects using deterministic rules or LLM chain-of-thought planning. Assigns `PlanStrategy`: `DIRECT_ANSWER`, `DIRECT_TOOL`, `TOOL_CHAIN`, `PARALLEL_TOOLS`, or `DELEGATE`.

### 3. Plan Executor (`reasoning/executor.py`)
Executes plans step-by-step or in parallel according to dependency graphs (`depends_on`). Supports per-step timeouts, pause/resume, and user cancellation.

### 4. Capability-Aware LLM Interface
Updated `LLMCallable` protocol across `reasoning/` and `AgentCore`:
```python
LLMCallable = Callable[[str, Optional[Set[ProviderCapability]]], Awaitable[str]]
```
Allows reasoning steps to demand specific capabilities (e.g. `ProviderCapability.REASONING`, `ProviderCapability.JSON_MODE`, `ProviderCapability.VISION`).

### 5. Reflection Engine (`reasoning/reflection.py`)
Scores post-execution confidence (0.0 to 1.0) and inspects output for hallucination or uncertainty markers. Classifies failures into `TOOL_ERROR`, `TIMEOUT`, `MISSING_CONTEXT`, `WRONG_INTENT`, or `USER_CANCELLED`. Employs heuristic classification by default, with optional `llm_analyze` verification.

### 6. Policy & Self-Improvement Hook (`reasoning/policy.py`, `reflection.py`)
Houses timeout limits, retry limits, and confirmation rules per intent. 
*Note on `suggest_policy_adjustment`*: As verified in `reasoning/reflection.py:419-429`, this method is a reserved hook for future offline policy learning and returns `{}` (NO-OP). It is NOT an active dynamic policy updater.

## Files Created / Dedicated to Reasoning

| File | Purpose | Verification |
| :--- | :--- | :--- |
| [`reasoning/__init__.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/__init__.py) | `ReasoningEngine` facade and `ReasoningEngineService` runtime wrapper | STRUCTURALLY VERIFIED |
| [`reasoning/intent.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/intent.py) | Intent classification models and heuristics | STRUCTURALLY VERIFIED |
| [`reasoning/planner.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/planner.py) | ExecutionPlan generator, strategy selection, step builder | STRUCTURALLY VERIFIED |
| [`reasoning/executor.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/executor.py) | DAG plan execution, timeout control, tool execution loop | STRUCTURALLY VERIFIED |
| [`reasoning/task_queue.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/task_queue.py) | Background task queue with priority management | STRUCTURALLY VERIFIED |
| [`reasoning/reflection.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/reflection.py) | Post-execution evaluation, scoring, failure categorization | STRUCTURALLY VERIFIED |
| [`reasoning/policy.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/policy.py) | Domain policies, execution timeouts, safety boundaries | STRUCTURALLY VERIFIED |

## Files Modified

| File | What Changed | Why |
| :--- | :--- | :--- |
| [`agent/core.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/agent/core.py) | Updated `llm_call(prompt, capabilities=None)` signature and constructed `RoutingRequest(..., required_capabilities=capabilities)`. | Propagates capability requirements from reasoning steps directly to `AIRouter`. |
| [`reasoning/executor.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/reasoning/executor.py) | Updated `_exec_llm` to pass step required capabilities to `self._llm_call`. | Ensures LLM calls during plan execution enforce model capabilities. |
| [`runtime/launcher.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/runtime/launcher.py) | Instantiated `ReasoningEngine` with agent delegates (`agent.llm_call`, `agent.execute_tool`, `agent.confirm`) and attached to `AgentCore`. | Completes runtime dependency wiring. |

## Key Interfaces

### `ReasoningEngine.process`
```python
async def process(
    self,
    text:    str,
    context: "MemoryContext",
) -> ReasoningResult: ...
```

### `AgentCore.llm_call` with Capability Propagation
```python
async def llm_call(
    self, 
    prompt: str, 
    capabilities: Optional[Set["ProviderCapability"]] = None
) -> str:
    if self._router:
        req = AIRequest(messages=[AIMessage(role="user", content=prompt)])
        routing_req = RoutingRequest(
            ai_request=req,
            strategy=RoutingStrategy.BEST_AVAILABLE,
            required_capabilities=capabilities or set()
        )
        response = await self._router.generate(routing_req)
        return response.text or ""
```

## Execution / Data Flow
1. User input arrives at `AgentCore.handle(text)`.
2. Turn delegates to `AgentCore._run_via_reasoning()`.
3. `MemoryManager.get_context(text)` provides recent history, working memory, and long-term context.
4. `ReasoningEngine.process(text, context)` classifies intent and generates an `ExecutionPlan`.
5. For foreground plans, `PlanExecutor` executes steps:
   - Tool steps call `agent.execute_tool()` → `ToolDispatcher`.
   - LLM steps call `agent.llm_call()` → `AIRouter.generate()`.
6. Upon step completion, `ReflectionEngine.evaluate()` scores execution quality.
7. If steps fail and are retriable according to policy, executor retries with adjusted parameters or triggers replanning.
8. Final answer is formatted into `ReasoningResult.response` and returned to `AgentCore`.

## Security Considerations
- **Human-in-the-Loop Confirmation**: Steps marked `requires_confirmation` route through `agent.confirm(message, action_id)`. The action is suspended until a user confirms via WebSocket event `agent.confirm_resolve`.
- **Execution Sandboxing**: All tool invocations must route through `ToolDispatcher`; `PlanExecutor` has no direct access to OS primitives or tools.
- **Timeout Protection**: Every plan step has a hardcoded or policy-configured `timeout_s` enforced by `asyncio.timeout()`.

## Testing & Validation

### Structural Validation
- `python -m compileall .` completed successfully with 0 errors across `reasoning/`.
- Import dependencies and circular import guards verified.

### Unit / Mock Validation
- Script [`scratch/test_reflection.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/scratch/test_reflection.py) tested and verified:
  - `ReflectionEngine._classify_failure` accurately maps failure text to `MISSING_CONTEXT` and `WRONG_INTENT`.
  - Fallback heuristic handles unrecognized LLM analysis responses.
- Script [`scratch/verify_capabilities.py`](file:///c:/Users/Harsh/Documents/VS%20Code/JARVIS/scratch/verify_capabilities.py) tested and verified:
  - Backward-compatible `llm_call("text")` defaults to empty capability requirements.
  - `llm_call("text", capabilities={ProviderCapability.VISION})` successfully propagates capability requirements to `AIRouter`.

### Integration Validation
- Full wiring verified in `runtime/launcher.py` where `ReasoningEngineService` starts after `event_bus` and `memory_layer`.

### Live Validation
- STRUCTURALLY VERIFIED — LIVE QA PENDING. End-to-end multi-step live model reasoning requires active cloud LLM credentials.

### Blocked Validation
- Real live model execution is blocked in credential-less environments: BLOCKED — ENVIRONMENT LIMITATION.

## Known Limitations
- `ReasoningEngine.process(text: str, ...)` is text-bound; it cannot receive images directly (addressed in Phase 5 audit).
- `suggest_policy_adjustment()` is a non-operative hook returning `{}`.

## Deferred Work
- Multimodal perception inputs for visual reasoning (Phase 5).
- Machine-learning driven policy tuning from historical reflection logs.

## Important Architectural Decisions
- **No Duplicate LLM Client**: `ReasoningEngine` does not instantiate its own LLM adapter. It uses a delegate callable to `AgentCore.llm_call`, ensuring single-point-of-contact for metrics, quota, and router policies.
- **Preservation of ToolDispatcher**: Reasoning plans execute tools exclusively through `ToolDispatcher`, maintaining all security filters, allowed directory checks, and user confirmations.

## Regression Considerations
- Calling `AgentCore.llm_call("prompt")` without `capabilities` parameter remains 100% backward compatible.
- Text-only intents (`CONVERSATION`) bypass complex DAG planning and execute as direct single-turn responses.

## Git Checkpoint
- **Checkpoint Tag**: `phase-3-complete`
- **Parent Checkpoint**: `ef20175b8053c418624fdd1a2df12f7b55a5a76b` (`phase-2-complete`)
- **Baseline Commit**: `837f5090afc1b31e074ca6f24315ed0d79017183`
- **Type**: Historical documentation checkpoint.
- **Notice**: Checkpoint reconstructed from the current verified repository state and available audit/history artifacts; this commit does not claim to reproduce the original implementation commit.

## Final Verdict
COMPLETE
The Reasoning Engine is finalized, capability propagation to `AIRouter` is structurally verified, and execution flows through the central tool and memory architecture.
