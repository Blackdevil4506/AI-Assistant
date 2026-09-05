"""
jarvis/reasoning/executor.py
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, TYPE_CHECKING

from jarvis.reasoning.planner import (
    ExecutionPlan,
    FailurePolicy,
    PlanStep,
    StepType,
)

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager

logger = logging.getLogger(__name__)

_MAX_BACKOFF_S        = 30.0
_CONFIRM_TIMEOUT_S    = 30.0


# ── Enums ─────────────────────────────────────────────────────────────────────

class ExecutionStatus(str, Enum):
    IN_PROGRESS            = "IN_PROGRESS"
    COMPLETED               = "COMPLETED"
    FAILED                  = "FAILED"
    CANCELLED               = "CANCELLED"
    AWAITING_CONFIRMATION   = "AWAITING_CONFIRMATION"
    AWAITING_DEPENDENCY     = "AWAITING_DEPENDENCY"
    NEEDS_REPLAN            = "NEEDS_REPLAN"
    PAUSED                  = "PAUSED"


# ── Result ────────────────────────────────────────────────────────────────────

@dataclass
class ExecutionResult:
    plan_id:           str
    status:            ExecutionStatus
    steps_completed:   int                 = 0
    steps_total:       int                 = 0
    response:          str                 = ""
    step_outputs:      Dict[str, Any]      = field(default_factory=dict)
    tool_calls_made:   List[str]           = field(default_factory=list)
    llm_calls_made:    int                 = 0
    total_duration_s:  float               = 0.0
    error:             Optional[str]       = None
    attempts:          int                 = 0
    failed_step_id:    Optional[str]       = None


# ── Internal run state ────────────────────────────────────────────────────────

@dataclass
class _RunState:
    plan:           ExecutionPlan
    completed:      set                = field(default_factory=set)
    skipped:        set                = field(default_factory=set)
    failed:         set                = field(default_factory=set)
    step_context:   Dict[str, Any]     = field(default_factory=dict)
    tool_calls:     List[str]          = field(default_factory=list)
    llm_calls:      int                = 0
    status:         ExecutionStatus    = ExecutionStatus.IN_PROGRESS
    error:          Optional[str]      = None
    failed_step_id: Optional[str]      = None
    cancel_event:   asyncio.Event      = field(default_factory=asyncio.Event)
    pause_event:    asyncio.Event      = field(default_factory=asyncio.Event)
    started_at:     float              = field(default_factory=time.monotonic)


# ── Type aliases for injected callables ──────────────────────────────────────

LLMCallFn      = Callable[[str, Dict[str, Any]], Awaitable[str]]
ToolCallFn     = Callable[[str, Dict[str, Any]], Awaitable[str]]
ConfirmFn      = Callable[[str, str], Awaitable[bool]]


# ── PlanExecutor ──────────────────────────────────────────────────────────────

class PlanExecutor:
    """
    Executes an ExecutionPlan step by step, resolving the DAG of
    dependencies, running independent steps concurrently, and
    threading outputs between chained steps via a shared step-context.

    Injected callables decouple this module from concrete LLM Router
    and ToolDispatcher implementations:

        llm_call(prompt: str, context: dict)   -> str
        tool_call(tool_name: str, args: dict)  -> str
        confirm(message: str, action_id: str)  -> bool
    """

    def __init__(
        self,
        memory:    "Optional[MemoryManager]" = None,
        llm_call:  Optional[LLMCallFn]       = None,
        tool_call: Optional[ToolCallFn]      = None,
        confirm:   Optional[ConfirmFn]       = None,
        bus:       Any                       = None,
    ) -> None:
        self._memory    = memory
        self._llm_call  = llm_call
        self._tool_call = tool_call
        self._confirm   = confirm
        self._bus       = bus
        self._runs:     Dict[str, _RunState] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    async def execute(self, plan: ExecutionPlan) -> ExecutionResult:
        """
        Run the plan to completion (or failure/cancellation).

        Algorithm:
          1. ready = steps with no unmet dependencies
          2. while ready and not cancelled:
               await pause gate
               run ready steps concurrently
               apply failure policy per failed step
               recompute ready from newly completed steps
          3. build ExecutionResult from final step-context
        """
        state = _RunState(plan=plan)
        if getattr(plan, "intent", None) and getattr(plan.intent, "images", None):
            state.step_context["images"] = plan.intent.images
        state.pause_event.set()   # not paused by default
        self._runs[plan.plan_id] = state


        await self._emit("reasoning.task_started", plan_id=plan.plan_id)

        try:
            await self._run_loop(state)
        except asyncio.CancelledError:
            state.status = ExecutionStatus.CANCELLED
        except Exception as exc:
            logger.error(f"[executor] plan {plan.plan_id} crashed: {exc}", exc_info=True)
            state.status = ExecutionStatus.FAILED
            state.error  = str(exc)

        result = self._build_result(state)

        await self._emit(
            "reasoning.execution_complete",
            plan_id  = plan.plan_id,
            status   = result.status.value,
            duration_s = result.total_duration_s,
        )

        self._runs.pop(plan.plan_id, None)
        return result

    async def cancel(self, plan_id: str) -> bool:
        state = self._runs.get(plan_id)
        if state is None:
            return False
        state.cancel_event.set()
        state.pause_event.set()   # release any pause wait so cancel takes effect
        await self._emit("reasoning.task_cancelled", plan_id=plan_id, reason="user_requested")
        return True

    async def pause(self, plan_id: str) -> bool:
        state = self._runs.get(plan_id)
        if state is None:
            return False
        state.pause_event.clear()
        state.status = ExecutionStatus.PAUSED
        return True

    async def resume(self, plan_id: str) -> bool:
        state = self._runs.get(plan_id)
        if state is None:
            return False
        state.pause_event.set()
        state.status = ExecutionStatus.IN_PROGRESS
        return True

    async def get_status(self, plan_id: str) -> ExecutionStatus:
        state = self._runs.get(plan_id)
        return state.status if state else ExecutionStatus.COMPLETED

    # ── Main loop ─────────────────────────────────────────────────────────────

    async def _run_loop(self, state: _RunState) -> None:
        plan = state.plan

        while True:
            if state.cancel_event.is_set():
                state.status = ExecutionStatus.CANCELLED
                return

            await state.pause_event.wait()   # blocks while paused

            done_ids = state.completed | state.skipped
            ready    = plan.ready_steps(done_ids)

            if not ready:
                if done_ids >= plan.all_step_ids():
                    state.status = ExecutionStatus.COMPLETED
                    return
                if state.failed_step_id:
                    # Steps blocked behind a failed dependency
                    state.status = ExecutionStatus.FAILED
                    return
                state.status = ExecutionStatus.AWAITING_DEPENDENCY
                return

            results = await asyncio.gather(
                *(self._run_step(step, state) for step in ready),
                return_exceptions=True,
            )

            for step, outcome in zip(ready, results):
                if isinstance(outcome, Exception):
                    await self._handle_step_failure(step, state, str(outcome))
                    continue

                success, output = outcome
                if success:
                    state.completed.add(step.step_id)
                    if step.output_key:
                        state.step_context[step.output_key] = output
                    await self._emit(
                        "reasoning.step_complete",
                        plan_id=plan.plan_id, step_id=step.step_id, success=True,
                    )
                else:
                    await self._handle_step_failure(step, state, str(output))

            if state.status in (
                ExecutionStatus.FAILED,
                ExecutionStatus.CANCELLED,
                ExecutionStatus.NEEDS_REPLAN,
                ExecutionStatus.AWAITING_CONFIRMATION,
            ):
                return

    # ── Step execution ────────────────────────────────────────────────────────

    async def _run_step(
        self,
        step:  PlanStep,
        state: _RunState,
    ) -> tuple[bool, Any]:
        await self._emit(
            "reasoning.step_start",
            plan_id=state.plan.plan_id, step_id=step.step_id, step_type=step.step_type.value,
        )

        try:
            async with asyncio.timeout(step.timeout_s):
                if step.step_type == StepType.LLM_CALL:
                    return await self._exec_llm(step, state)
                if step.step_type == StepType.TOOL_CALL:
                    return await self._exec_tool(step, state)
                if step.step_type == StepType.CONFIRMATION:
                    return await self._exec_confirmation(step, state)
                if step.step_type == StepType.MEMORY_READ:
                    return await self._exec_memory_read(step, state)
                if step.step_type == StepType.MEMORY_WRITE:
                    return await self._exec_memory_write(step, state)
                if step.step_type == StepType.BRANCH:
                    return await self._exec_branch(step, state)
                return False, f"Unknown step type: {step.step_type}"

        except asyncio.TimeoutError:
            return False, f"Step {step.step_id} timed out after {step.timeout_s}s"
        except Exception as exc:
            return False, str(exc)

    async def _exec_llm(self, step: PlanStep, state: _RunState) -> tuple[bool, Any]:
        if self._llm_call is None:
            return False, "No LLM call handler configured"

        input_ctx = (
            state.step_context.get(step.input_from, {})
            if step.input_from else {}
        )
        prompt = step.prompt_hint or ""

        response = await self._llm_call(prompt, {**state.step_context, "input": input_ctx})
        state.llm_calls += 1
        return True, response

    async def _exec_tool(self, step: PlanStep, state: _RunState) -> tuple[bool, Any]:
        if self._tool_call is None:
            return False, "No tool call handler configured"

        tool_name = step.tool_name or ""
        args      = dict(step.tool_args)

        if step.input_from and step.input_from in state.step_context:
            upstream = state.step_context[step.input_from]
            args = self._merge_chain_args(tool_name, args, upstream)

        if tool_name == "__chain__":
            return await self._exec_tool_chain(args, state)

        result = await self._tool_call(tool_name, args)
        state.tool_calls.append(tool_name)
        if hasattr(result, "success"):
            if getattr(result, "images", None):
                state.step_context["images"] = result.images
                if step.output_key:
                    state.step_context[f"{step.output_key}_images"] = result.images
            return result.success, result.data
        return True, result


    async def _exec_tool_chain(
        self,
        args:  Dict[str, Any],
        state: _RunState,
    ) -> tuple[bool, Any]:
        """
        Expand a dynamically-planned tool chain (TOOL_CHAIN strategy).
        Upstream LLM_CALL output is expected to be a JSON list of
        {tool_name, tool_args} objects, already parsed into args["chain"]
        by _merge_chain_args, or as raw text under args["raw"].
        """
        import json

        chain = args.get("chain")
        if chain is None:
            raw = args.get("raw", "")
            try:
                cleaned = raw.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
                chain = json.loads(cleaned)
            except Exception:
                return False, f"Could not parse tool chain: {raw[:100]}"

        last_result = ""
        for entry in chain:
            name      = entry.get("tool_name", "")
            tool_args = entry.get("tool_args", {})
            if not name or self._tool_call is None:
                continue
            last_result = await self._tool_call(name, tool_args)
            state.tool_calls.append(name)
            if hasattr(last_result, "success") and not last_result.success:
                return False, last_result.data

        if hasattr(last_result, "success"):
            return True, last_result.data
        return True, last_result

    async def _exec_confirmation(
        self,
        step:  PlanStep,
        state: _RunState,
    ) -> tuple[bool, Any]:
        if self._confirm is None:
            return False, "No confirmation handler configured — auto-denied"

        action_id = step.step_id
        message   = step.prompt_hint or "Shall I proceed?"

        await self._emit(
            "agent.confirm_required",
            action_id=action_id, message=message, plan_id=state.plan.plan_id,
        )

        approved = await self._confirm(message, action_id)
        if not approved:
            state.status = ExecutionStatus.CANCELLED
            return False, "User denied confirmation"

        return True, True

    async def _exec_memory_read(
        self,
        step:  PlanStep,
        state: _RunState,
    ) -> tuple[bool, Any]:
        if self._memory is None:
            return True, {}
        query = step.tool_args.get("query", "")
        ctx   = await self._memory.get_context(query)
        return True, ctx

    async def _exec_memory_write(
        self,
        step:  PlanStep,
        state: _RunState,
    ) -> tuple[bool, Any]:
        if self._memory is None:
            return True, None
        content = step.tool_args.get("content", "")
        tags    = step.tool_args.get("tags", [])
        memory_id = await self._memory.remember(content, tags)
        return True, memory_id

    async def _exec_branch(
        self,
        step:  PlanStep,
        state: _RunState,
    ) -> tuple[bool, Any]:
        condition_key = step.tool_args.get("condition_key", "")
        expected      = step.tool_args.get("expected")
        actual        = state.step_context.get(condition_key)
        return True, (actual == expected)

    # ── Failure handling ──────────────────────────────────────────────────────

    async def _handle_step_failure(
        self,
        step:    PlanStep,
        state:   _RunState,
        message: str,
    ) -> None:
        await self._emit(
            "reasoning.step_failed",
            plan_id=state.plan.plan_id, step_id=step.step_id, error=message,
        )

        if step.step_type == StepType.CONFIRMATION:
            state.status         = ExecutionStatus.CANCELLED
            state.error          = message
            state.failed_step_id = step.step_id
            return

        policy = step.on_failure

        if policy == FailurePolicy.RETRY and step.can_retry():
            backoff = min(2 ** step.retry_count, _MAX_BACKOFF_S)
            logger.warning(
                f"[executor] retrying step {step.step_id} "
                f"(attempt {step.retry_count + 1}) after {backoff:.0f}s — {message}"
            )
            await asyncio.sleep(backoff)

            new_step = step.next_attempt()
            self._replace_step(state.plan, step.step_id, new_step)
            return   # not added to completed/skipped/failed — will be retried next loop pass

        if policy == FailurePolicy.SKIP:
            state.skipped.add(step.step_id)
            logger.warning(f"[executor] skipping failed step {step.step_id}: {message}")
            return

        if policy == FailurePolicy.REPLAN:
            state.status         = ExecutionStatus.NEEDS_REPLAN
            state.error          = message
            state.failed_step_id = step.step_id
            return

        # ABORT or RETRY exhausted
        state.failed.add(step.step_id)
        state.status         = ExecutionStatus.FAILED
        state.error          = message
        state.failed_step_id = step.step_id

    @staticmethod
    def _replace_step(plan: ExecutionPlan, step_id: str, new_step: PlanStep) -> None:
        for i, s in enumerate(plan.steps):
            if s.step_id == step_id:
                plan.steps[i] = new_step
                return

    # ── Chain argument merging ────────────────────────────────────────────────

    @staticmethod
    def _merge_chain_args(
        tool_name: str,
        args:      Dict[str, Any],
        upstream:  Any,
    ) -> Dict[str, Any]:
        merged = dict(args)
        if tool_name == "__chain__":
            if isinstance(upstream, str):
                merged["raw"] = upstream
            elif isinstance(upstream, list):
                merged["chain"] = upstream
        elif isinstance(upstream, dict):
            merged.update({k: v for k, v in upstream.items() if k not in merged})
        elif isinstance(upstream, str) and "input" not in merged:
            merged["input"] = upstream
        return merged

    # ── Result building ───────────────────────────────────────────────────────

    def _build_result(self, state: _RunState) -> ExecutionResult:
        plan     = state.plan
        duration = time.monotonic() - state.started_at

        response = ""
        for key in ("response", "tool_result"):
            if key in state.step_context:
                response = str(state.step_context[key])
                break

        if state.status == ExecutionStatus.COMPLETED and not response and state.step_context:
            response = str(next(reversed(state.step_context.values())))

        return ExecutionResult(
            plan_id          = plan.plan_id,
            status           = state.status,
            steps_completed  = len(state.completed),
            steps_total      = len(plan.steps),
            response         = response,
            step_outputs     = dict(state.step_context),
            tool_calls_made  = list(state.tool_calls),
            llm_calls_made   = state.llm_calls,
            total_duration_s = round(duration, 3),
            error            = state.error,
            attempts         = max((s.retry_count for s in plan.steps), default=0),
            failed_step_id   = state.failed_step_id,
        )

    # ── EventBus helper ───────────────────────────────────────────────────────

    async def _emit(self, event: str, **data: Any) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(event, **data)
        except Exception as exc:
            logger.debug(f"[executor] bus emit failed for '{event}': {exc}")
