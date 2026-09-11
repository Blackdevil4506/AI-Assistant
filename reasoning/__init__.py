"""
jarvis/reasoning/__init__.py
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, TYPE_CHECKING, Set, Protocol

from jarvis.reasoning.intent import IntentCategory, IntentClassifier, IntentResult
from jarvis.reasoning.planner import (
    ExecutionPlan,
    FailurePolicy,
    PlanStep,
    PlanStrategy,
    StepType,
    TaskPlanner,
    TaskPriority,
)
from jarvis.reasoning.executor import ExecutionResult, ExecutionStatus, PlanExecutor
from jarvis.reasoning.reflection import (
    FailureCategory,
    ReflectionEngine,
    ReflectionReport,
    RetryDecision,
)
from jarvis.reasoning.task_queue import TaskQueue, TaskStatus, TaskSummary
from jarvis.reasoning.policy import PolicyConfig, ReasoningPolicy
from jarvis.reasoning.context_synthesizer import (
    AdaptiveContextSynthesizer,
    BehavioralModeEvaluator,
    FusedContext,
    ReferenceResolver,
    ResolvedEntity,
)

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager
    from jarvis.memory.types import MemoryContext
    from jarvis.agent.ai.provider import ProviderCapability

logger = logging.getLogger(__name__)

__all__ = [
    "IntentCategory", "IntentResult", "IntentClassifier",
    "PlanStep", "ExecutionPlan", "PlanStrategy", "StepType",
    "FailurePolicy", "TaskPriority", "TaskPlanner",
    "ExecutionResult", "ExecutionStatus", "PlanExecutor",
    "FailureCategory", "ReflectionReport", "RetryDecision", "ReflectionEngine",
    "TaskStatus", "TaskSummary", "TaskQueue",
    "PolicyConfig", "ReasoningPolicy",
    "ReasoningResult", "ReasoningEngine", "ReasoningEngineService",
    "AdaptiveContextSynthesizer", "FusedContext", "ResolvedEntity",
    "BehavioralModeEvaluator", "ReferenceResolver",
]

_WORKER_IDLE_SLEEP_S = 0.05


# ── Generic injected LLM callable ─────────────────────────────────────────────
# Decoupled from any concrete LLM Router — accepts a single prompt string,
# returns the model's text response. Each sub-component receives a thin
# adapter matching its own expected signature.

class LLMCallable(Protocol):
    def __call__(
        self,
        prompt: str,
        capabilities: Optional[Set["ProviderCapability"]] = None,
        images: Optional[List[Any]] = None,
    ) -> Awaitable[str]:
        ...


ToolCallable = Callable[[str, Dict[str, Any]], Awaitable[str]]
ConfirmCallable = Callable[[str, str], Awaitable[bool]]


# ── Result ────────────────────────────────────────────────────────────────────

@dataclass
class ReasoningResult:
    intent:                 IntentResult
    plan:                   Optional[ExecutionPlan]      = None
    execution:               Optional[ExecutionResult]    = None
    reflection:              Optional[ReflectionReport]   = None
    confidence:              float                        = 0.0
    total_duration_s:        float                        = 0.0
    retried:                 bool                         = False
    replanned:                bool                        = False
    response:                 str                          = ""
    requires_clarification:   bool                         = False
    clarification_prompt:     Optional[str]                = None
    fused_context:            Optional[FusedContext]       = None


# ── ReasoningEngine ───────────────────────────────────────────────────────────

class ReasoningEngine:
    """
    Top-level reasoning orchestrator. The only interface AgentCore needs
    to integrate with this subsystem (integration deferred — not wired
    into AgentCore in this step).

    Pipeline:
        process(text, context)
            → IntentClassifier.classify()
            → TaskPlanner.plan()
            → TaskQueue.enqueue()           (worker loop dequeues + executes)
            → PlanExecutor.execute()
            → ReflectionEngine.evaluate()
            → ReasoningResult

    All sub-components are owned and constructed here. A single generic
    LLMCallable is injected and adapted internally to each sub-component's
    expected signature — ReasoningEngine never assumes a concrete LLM
    Router implementation.
    """

    _MAX_REPLAN_ATTEMPTS = 2

    def __init__(
        self,
        memory:               "Optional[MemoryManager]" = None,
        bus:                  Any                        = None,
        policy:               Optional[ReasoningPolicy]  = None,
        llm_call:             Optional[LLMCallable]      = None,
        tool_call:            Optional[ToolCallable]     = None,
        confirm:              Optional[ConfirmCallable]  = None,
        max_background_tasks: int                        = 2,
        mission_store:        Optional[Any]              = None,
        situational_coordinator: Optional[Any]           = None,
        context_synthesizer:  Optional[Any]              = None,
    ) -> None:
        self._memory   = memory
        self._bus      = bus
        self._policy   = policy or ReasoningPolicy()
        self._llm_call = llm_call
        self._situational_coordinator = situational_coordinator

        if mission_store is None:
            try:
                from jarvis.core.missions import mission_store as default_store
                mission_store = default_store
            except Exception:
                mission_store = None
        self._mission_store = mission_store

        if context_synthesizer is None:
            self._synthesizer = AdaptiveContextSynthesizer(
                situational_coordinator = situational_coordinator,
                mission_store           = mission_store,
            )
        else:
            self._synthesizer = context_synthesizer

        self._intent_classifier = IntentClassifier(
            bus=bus, llm_call=self._adapt_intent_llm(llm_call),
            situational_coordinator=situational_coordinator,
        )
        self._planner = TaskPlanner(memory=memory, policy=self._policy, bus=bus)
        self._executor = PlanExecutor(
            memory        = memory,
            llm_call      = self._adapt_executor_llm(llm_call),
            tool_call     = tool_call,
            confirm       = confirm,
            bus           = bus,
            mission_store = mission_store,
        )
        self._reflection = ReflectionEngine(
            memory      = memory,
            bus         = bus,
            llm_analyze = self._adapt_reflection_llm(llm_call),
        )
        self._task_queue = TaskQueue(bus=bus, max_background=max_background_tasks)

        self._task_id_by_plan: Dict[str, str] = {}
        self._futures:          Dict[str, "asyncio.Future[ExecutionResult]"] = {}
        self._worker_task:      Optional[asyncio.Task] = None
        self._running:           bool = False

        self._confidence_log: List[float] = []

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self._task_queue.start()
        self._worker_task = asyncio.create_task(
            self._worker_loop(), name="reasoning_worker"
        )
        logger.info("ReasoningEngine started.")

    async def stop(self) -> None:
        self._running = False
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        await self._task_queue.stop()
        for fut in self._futures.values():
            if not fut.done():
                fut.cancel()
        logger.info("ReasoningEngine stopped.")

    # ── Public API ────────────────────────────────────────────────────────────

    async def process(
        self,
        text:    str,
        context: "MemoryContext",
        *,
        images:  Optional[List[Any]] = None,
    ) -> ReasoningResult:
        """
        Run the full reasoning pipeline for one user utterance.

        Returns immediately with an acknowledgement-style ReasoningResult
        for BACKGROUND-priority plans; otherwise blocks until execution
        and reflection complete (replanning once if recommended).
        """
        t0 = time.monotonic()
        if not self._running:
            await self.start()

        # Phase 10.2.17: Adaptive Context Synthesis (deterministic context fusion)
        fused_ctx = None
        if self._synthesizer:
            try:
                fused_ctx = await self._synthesizer.synthesize(text, memory_context=context)
                if fused_ctx and fused_ctx.requires_clarification:
                    return ReasoningResult(
                        intent                 = IntentResult(intent=IntentCategory.CONVERSATION, raw_text=text, confidence=0.3),
                        requires_clarification = True,
                        clarification_prompt   = fused_ctx.clarification_prompt,
                        response               = fused_ctx.clarification_prompt or "Could you clarify that, sir?",
                        total_duration_s       = time.monotonic() - t0,
                        fused_context          = fused_ctx,
                    )
            except Exception as s_exc:
                logger.warning(f"[reasoning] Context synthesis degraded: {s_exc}")
                fused_ctx = None

        intent = await self._intent_classifier.classify(text, context)
        if images:
            intent.images = images

        if intent.requires_clarification:
            return ReasoningResult(
                intent                 = intent,
                requires_clarification = True,
                clarification_prompt   = intent.clarification_prompt,
                response               = intent.clarification_prompt or "Could you clarify that, sir?",
                total_duration_s       = time.monotonic() - t0,
                fused_context          = fused_ctx,
            )

        plan = await self._planner.plan(intent, context)

        if plan.priority == TaskPriority.BACKGROUND:
            task_id = await self._enqueue(plan)
            return ReasoningResult(
                intent           = intent,
                plan             = plan,
                response         = "Understood, sir. I'll handle that in the background.",
                total_duration_s = time.monotonic() - t0,
                fused_context    = fused_ctx,
            )

        result, reflection, retried, replanned = await self._run_with_replan(plan, context)

        self._confidence_log.append(reflection.confidence if reflection else 0.0)
        if len(self._confidence_log) > 200:
            self._confidence_log = self._confidence_log[-200:]

        return ReasoningResult(
            intent            = intent,
            plan              = plan,
            execution         = result,
            reflection        = reflection,
            confidence        = reflection.confidence if reflection else 0.0,
            total_duration_s  = time.monotonic() - t0,
            retried           = retried,
            replanned         = replanned,
            response          = result.response if result else "",
            fused_context     = fused_ctx,
        )


    async def cancel(self, plan_id: str) -> bool:
        await self._executor.cancel(plan_id)
        task_id = self._task_id_by_plan.get(plan_id)
        if task_id:
            await self._task_queue.cancel(task_id)
        fut = self._futures.get(plan_id)
        if fut and not fut.done():
            fut.cancel()
        return True

    async def pause(self, plan_id: str) -> bool:
        paused_exec = await self._executor.pause(plan_id)
        task_id = self._task_id_by_plan.get(plan_id)
        paused_queue = await self._task_queue.pause(task_id) if task_id else False
        return paused_exec or paused_queue

    async def resume(self, plan_id: str) -> bool:
        resumed_exec = await self._executor.resume(plan_id)
        task_id = self._task_id_by_plan.get(plan_id)
        resumed_queue = await self._task_queue.resume(task_id) if task_id else False
        return resumed_exec or resumed_queue

    async def get_status(self, plan_id: str) -> Dict[str, Any]:
        exec_status = await self._executor.get_status(plan_id)
        task_id     = self._task_id_by_plan.get(plan_id)
        task_status = await self._task_queue.get_status(task_id) if task_id else None
        return {
            "plan_id":      plan_id,
            "exec_status":  exec_status.value,
            "task_status":  task_status.value if task_status else None,
        }

    # ── Replan loop ───────────────────────────────────────────────────────────

    async def _run_with_replan(
        self,
        plan:    ExecutionPlan,
        context: "MemoryContext",
        attempt: int = 0,
    ) -> tuple[ExecutionResult, ReflectionReport, bool, bool]:
        task_id = await self._enqueue(plan)
        result  = await self._await_result(plan.plan_id, task_id)

        reflection = await self._reflection.evaluate(plan, result, context)

        if (
            reflection.replan_recommended
            and attempt < self._MAX_REPLAN_ATTEMPTS
            and plan.max_replans > 0
        ):
            from jarvis.reasoning.planner import _FailureRecord
            failure = _FailureRecord(
                failed_step_id = result.failed_step_id or "",
                error_message  = result.error or "unknown error",
                failure_hint   = reflection.retry_with_hint,
            )
            new_plan = await self._planner.replan(plan, failure)
            sub_result, sub_reflection, _, _ = await self._run_with_replan(
                new_plan, context, attempt=attempt + 1
            )
            return sub_result, sub_reflection, True, True

        if (
            reflection.retry_recommended
            and not reflection.replan_recommended
            and attempt < self._MAX_REPLAN_ATTEMPTS
        ):
            retry_decision = await self._reflection.should_retry(plan, result, attempt)
            if retry_decision.should_retry:
                retry_task_id = await self._enqueue(plan)
                retry_result  = await self._await_result(plan.plan_id, retry_task_id)
                retry_reflection = await self._reflection.evaluate(plan, retry_result, context)
                return retry_result, retry_reflection, True, False

        return result, reflection, False, False

    # ── Queue / worker plumbing ────────────────────────────────────────────────

    async def _enqueue(self, plan: ExecutionPlan) -> str:
        task_id = await self._task_queue.enqueue(plan)
        self._task_id_by_plan[plan.plan_id] = task_id
        self._futures[plan.plan_id] = asyncio.get_event_loop().create_future()
        return task_id

    async def _await_result(self, plan_id: str, task_id: str) -> ExecutionResult:
        fut = self._futures[plan_id]
        try:
            return await fut
        except asyncio.CancelledError:
            return ExecutionResult(
                plan_id=plan_id, status=ExecutionStatus.CANCELLED, error="cancelled",
            )
        finally:
            self._futures.pop(plan_id, None)

    async def _worker_loop(self) -> None:
        while self._running:
            plan = await self._task_queue.dequeue()
            if plan is None:
                await asyncio.sleep(_WORKER_IDLE_SLEEP_S)
                continue
            asyncio.create_task(self._execute_and_resolve(plan))

    async def _execute_and_resolve(self, plan: ExecutionPlan) -> None:
        task_id = self._task_id_by_plan.get(plan.plan_id)
        try:
            result = await self._executor.execute(plan)
        except Exception as exc:
            logger.error(f"[reasoning] execution crashed for {plan.plan_id}: {exc}", exc_info=True)
            result = ExecutionResult(plan_id=plan.plan_id, status=ExecutionStatus.FAILED, error=str(exc))

        if task_id:
            await self._task_queue.mark_completed(
                task_id, success=result.status == ExecutionStatus.COMPLETED
            )

        fut = self._futures.get(plan.plan_id)
        if fut and not fut.done():
            fut.set_result(result)

    # ── LLM adapter shims ──────────────────────────────────────────────────────

    @staticmethod
    def _adapt_intent_llm(llm_call: Optional[LLMCallable]):
        if llm_call is None:
            return None

        async def _adapter(messages: List[Dict[str, str]], max_tokens: int) -> str:
            prompt = messages[-1]["content"] if messages else ""
            return await llm_call(prompt)

        return _adapter

    @staticmethod
    def _adapt_executor_llm(llm_call: Optional[LLMCallable]):
        if llm_call is None:
            return None

        async def _adapter(prompt: str, context: Dict[str, Any], capabilities: Optional[Set["ProviderCapability"]] = None) -> str:
            images = context.get("images") if isinstance(context, dict) else None
            return await llm_call(prompt, capabilities=capabilities, images=images)

        return _adapter


    @staticmethod
    def _adapt_reflection_llm(llm_call: Optional[LLMCallable]):
        if llm_call is None:
            return None

        async def _adapter(prompt: str) -> str:
            return await llm_call(prompt)

        return _adapter

    # ── Hooks ─────────────────────────────────────────────────────────────────

    async def suggest_policy_adjustment(self, plan_id: str, suggestion: str) -> None:
        """
        Hook for ReflectionEngine to suggest policy adjustments on catastrophic failure.
        Currently a NO-OP placeholder with logging to satisfy the interface.
        """
        logger.info(f"[reasoning] Policy adjustment suggested for plan {plan_id}: {suggestion}")

    # ── Introspection ──────────────────────────────────────────────────────────

    def status(self) -> Dict[str, Any]:
        avg_confidence = (
            sum(self._confidence_log) / len(self._confidence_log)
            if self._confidence_log else 0.0
        )
        return {
            "running":         self._running,
            "queue":           self._task_queue.stats(),
            "avg_confidence":  round(avg_confidence, 3),
            "active_plans":    len(self._futures),
        }


# ── Runtime service adapter ───────────────────────────────────────────────────
# Mirrors the pattern used in memory/manager.py — imports the real
# ServiceModule when the runtime layer is present, falls back to a
# minimal inline protocol so this package stays importable independently.

try:
    from jarvis.runtime.lifecycle import (
        HealthReport,
        ServiceModule  as _ServiceBase,
        ServicePhase,
    )
    _RUNTIME_AVAILABLE = True
except ImportError:
    from abc import ABC, abstractmethod as _abstractmethod

    class _ServiceBase(ABC):  # type: ignore[no-redef]
        name:       str       = "unnamed"
        depends_on: List[str] = []

        @_abstractmethod
        async def start(self) -> None: ...

        @_abstractmethod
        async def stop(self) -> None: ...

        async def health(self) -> Dict[str, Any]:
            return {"healthy": True}

    HealthReport = dict       # type: ignore[assignment,misc]
    ServicePhase = None       # type: ignore[assignment]
    _RUNTIME_AVAILABLE = False


class ReasoningEngineService(_ServiceBase):
    """
    Runtime lifecycle adapter for ReasoningEngine.
    depends_on = ["event_bus", "memory_layer"] — reasoning must be running
    before AgentCore is constructed with a reference to it.
    """

    name       = "reasoning_engine"
    depends_on = ["event_bus", "memory_layer"]

    def __init__(self, engine: ReasoningEngine) -> None:
        self._engine = engine

    async def start(self) -> None:
        await self._engine.start()

    async def stop(self) -> None:
        await self._engine.stop()

    async def health(self):  # type: ignore[override]
        s   = self._engine.status()
        ok  = True
        msg = (
            f"queue_depth={s['queue']['PENDING']} "
            f"running={s['queue']['RUNNING']} "
            f"avg_confidence={s['avg_confidence']}"
        )
        if _RUNTIME_AVAILABLE:
            return HealthReport(
                name    = self.name,
                phase   = ServicePhase.RUNNING if ok else ServicePhase.ERROR,
                healthy = ok,
                message = msg,
                details = s,
            )
        return {**s, "healthy": ok, "message": msg}
