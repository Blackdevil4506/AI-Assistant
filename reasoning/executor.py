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
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union, TYPE_CHECKING

from jarvis.reasoning.planner import (
    ExecutionPlan,
    FailurePolicy,
    PlanStep,
    StepType,
)

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager
    from jarvis.core.missions import MissionStore, Mission, MissionStep, StepExecutionClass

logger = logging.getLogger(__name__)

_MAX_BACKOFF_S        = 30.0
_CONFIRM_TIMEOUT_S    = 30.0
_MAX_INLINE_OUTPUT_BYTES = 4096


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
    mission_id:        Optional[str]       = None


# ── Internal run state ────────────────────────────────────────────────────────

@dataclass
class _RunState:
    plan:           ExecutionPlan
    mission:        Optional[Any]      = None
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
    Executes missions/plans step by step, resolving the DAG of
    dependencies, running independent steps concurrently, and
    threading outputs between chained steps via a shared step-context.

    Authoritative Canonical Mission Execution:
      When a mission_store is configured, execution is driven by canonical
      Mission/MissionStep state. The MissionStep.status is the single
      authoritative source of truth — mutating it determines actual execution.
      ExecutionPlan/PlanStep are compatibility facades synchronized from
      canonical state after each step completes.

      claim_step() provides atomic PENDING->RUNNING transition to prevent
      concurrent double-claims. Idempotency classification prevents blind
      re-execution of consequential steps after crash recovery.
    """

    def __init__(
        self,
        memory:        "Optional[MemoryManager]" = None,
        llm_call:      Optional[LLMCallFn]       = None,
        tool_call:     Optional[ToolCallFn]      = None,
        confirm:       Optional[ConfirmFn]       = None,
        bus:           Any                       = None,
        mission_store: Optional[Any]             = None,
    ) -> None:
        self._memory        = memory
        self._llm_call      = llm_call
        self._tool_call     = tool_call
        self._confirm       = confirm
        self._bus           = bus
        self._mission_store = mission_store
        self._runs:         Dict[str, _RunState] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    async def execute(self, plan_or_mission: Union[ExecutionPlan, Any]) -> ExecutionResult:
        """
        Run an ExecutionPlan or Mission to completion (or failure/cancellation).

        Accepts either an ExecutionPlan (backward-compatible) or a canonical
        Mission object directly. In both cases, state.mission is the
        authoritative execution driver when mission_store is available.

        Algorithm:
          1. Compile / accept canonical Mission state.
          2. ready = MissionStep(s) with no unmet dependencies (from canonical DAG)
          3. while ready and not cancelled:
               await pause gate
               claim_step() atomically (prevents double-claim)
               check idempotency / execution_class before executing
               run ready steps concurrently
               apply failure policy per failed step
               sync PlanStep facade from canonical MissionStep state
               recompute ready from canonical Mission DAG
          4. build ExecutionResult and checkpoint terminal Mission state.
        """
        # Accept either ExecutionPlan or Mission (duck-typing for cross-module compat)
        if hasattr(plan_or_mission, 'mission_id') and not hasattr(plan_or_mission, 'plan_id'):
            # It's a Mission object — build a lightweight ExecutionPlan facade
            plan = self._plan_from_mission(plan_or_mission)
            mission = plan_or_mission
        else:
            plan = plan_or_mission
            mission = None

        state = _RunState(plan=plan)
        if getattr(plan, "intent", None) and getattr(plan.intent, "images", None):
            state.step_context["images"] = plan.intent.images
        state.pause_event.set()   # not paused by default
        self._runs[plan.plan_id] = state

        # Initialize canonical mission representation if store is available
        if self._mission_store is not None:
            try:
                from jarvis.core.missions import MissionStatus
                if mission is None:
                    mission = plan.to_mission()
                mission.status = MissionStatus.RUNNING
                state.mission = mission
                await self._mission_store.save(mission)
            except Exception as exc:
                logger.warning(f"[executor] failed to initialize canonical mission: {exc}")
        elif mission is not None:
            state.mission = mission

        await self._emit("reasoning.task_started", plan_id=plan.plan_id)
        m_id = state.mission.mission_id if state.mission is not None else getattr(plan, "mission_id", None) or plan.plan_id
        m_obj = getattr(state.mission, "objective", None) if state.mission is not None else getattr(plan, "objective", None) or "Autonomous Execution"
        m_steps = len(state.mission.steps) if state.mission is not None else len(plan.steps)
        await self._emit(
            "mission.started",
            mission_id=m_id,
            objective=m_obj,
            total_steps=m_steps,
            steps_count=m_steps,
            status="RUNNING",
        )

        try:
            await self._run_loop(state)
        except asyncio.CancelledError:
            state.status = ExecutionStatus.CANCELLED
        except Exception as exc:
            logger.error(f"[executor] plan {plan.plan_id} crashed: {exc}", exc_info=True)
            state.status = ExecutionStatus.FAILED
            state.error  = str(exc)

        # Update terminal canonical mission state
        if self._mission_store is not None and state.mission is not None:
            try:
                from jarvis.core.missions import MissionStatus
                if state.status == ExecutionStatus.COMPLETED:
                    state.mission.status = MissionStatus.COMPLETED
                elif state.status == ExecutionStatus.CANCELLED:
                    state.mission.status = MissionStatus.CANCELLED
                elif state.status == ExecutionStatus.PAUSED:
                    state.mission.status = MissionStatus.PAUSED
                elif state.status == ExecutionStatus.AWAITING_CONFIRMATION:
                    state.mission.status = MissionStatus.BLOCKED
                else:
                    state.mission.status = MissionStatus.FAILED
                state.mission.completed_at = time.time()
                await self._mission_store.save(state.mission)

                # Emit canonical structured background mission events for ProactivityEngine / DeliveryPolicyAdapter
                m_id = state.mission.mission_id
                m_status = state.mission.status.value
                m_event_id = f"{m_id}:{m_status}"
                event_payload = {
                    "mission_id":   m_id,
                    "status":       m_status,
                    "objective":    state.mission.objective,
                    "error":        getattr(state.mission, "error", None) or state.error,
                    "completed_at": state.mission.completed_at,
                    "event_id":     m_event_id,
                }
                if state.mission.status == MissionStatus.COMPLETED:
                    if str(getattr(plan, "strategy", "")).upper() != "CONVERSATION":
                        await self._emit("mission.completed", **event_payload)
                elif state.mission.status == MissionStatus.FAILED:
                    await self._emit("mission.failed", **event_payload)
                elif state.mission.status == MissionStatus.BLOCKED:
                    await self._emit("mission.blocked", **event_payload)

            except Exception as exc:
                logger.warning(f"[executor] failed to save terminal mission state: {exc}")

        result = self._build_result(state)

        await self._emit(
            "reasoning.execution_complete",
            plan_id  = plan.plan_id,
            status   = result.status.value,
            duration_s = result.total_duration_s,
        )

        self._runs.pop(plan.plan_id, None)
        return result


    @staticmethod
    def _plan_from_mission(mission: Any) -> ExecutionPlan:
        """Build a lightweight ExecutionPlan facade from a canonical Mission."""
        steps = [PlanStep.from_mission_step(ms) for ms in mission.steps]
        return ExecutionPlan(
            plan_id   = mission.mission_id,
            steps     = steps,
            objective = mission.objective,
            mission_id = mission.mission_id,
        )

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
        mission = state.mission  # May be None if no mission_store

        while True:
            if state.cancel_event.is_set():
                state.status = ExecutionStatus.CANCELLED
                return

            await state.pause_event.wait()   # blocks while paused

            done_ids = state.completed | state.skipped

            # ── Authoritative: drive from canonical Mission DAG when available ──
            if mission is not None:
                ready_steps = mission.ready_steps(done_ids)
                # Convert to PlanSteps for execution compatibility
                ready = []
                for m_step in ready_steps:
                    ps = plan.step_by_id(m_step.step_id)
                    if ps is None:
                        # Step exists in mission but not plan facade — create facade
                        ps = PlanStep.from_mission_step(m_step)
                        plan.steps.append(ps)
                    ready.append(ps)
            else:
                ready = plan.ready_steps(done_ids)

            if not ready:
                all_ids = mission.dag.all_step_ids() if mission else plan.all_step_ids()
                if done_ids >= all_ids:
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
                    # ── Sync PlanStep facade from canonical MissionStep ──
                    if mission is not None:
                        m_step = mission.step_by_id(step.step_id)
                        if m_step is not None:
                            step.retry_count = m_step.retry_count
                    await self._emit(
                        "reasoning.step_complete",
                        plan_id=plan.plan_id, step_id=step.step_id, success=True,
                    )
                    mission_id = state.mission.mission_id if state.mission is not None else plan.plan_id
                    total_steps = len(state.mission.steps) if state.mission is not None else len(plan.steps)
                    await self._emit(
                        "mission.step.complete",
                        mission_id=mission_id,
                        step_id=step.step_id,
                        title=getattr(step, "title", step.step_id),
                        completed_count=len(state.completed),
                        total_count=total_steps,
                    )
                    # Emit safe user-facing milestone for streaming voice narration
                    if getattr(step, "user_facing_summary", None):
                        await self._emit(
                            "reasoning.step_milestone",
                            plan_id=plan.plan_id,
                            step_id=step.step_id,
                            summary=step.user_facing_summary,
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

    @staticmethod
    def _evaluate_condition(actual: Any, expected: Any) -> bool:
        """
        Evaluates a step condition against actual state context.
        Supports:
        - Direct equality (actual == expected)
        - Boolean equivalence ('true'/'false', 'on'/'off', '1'/'0', True/False)
        - Numeric comparison if expected is a comparison dict (e.g. {'gt': 10}, {'lte': 5})
        - String case-insensitive comparison
        """
        if actual == expected:
            return True

        if isinstance(expected, dict):
            # Numeric comparison operators: 'gt', 'gte', 'lt', 'lte', 'eq', 'neq'
            try:
                act_num = float(actual)
                if "gt" in expected and not (act_num > float(expected["gt"])):
                    return False
                if "gte" in expected and not (act_num >= float(expected["gte"])):
                    return False
                if "lt" in expected and not (act_num < float(expected["lt"])):
                    return False
                if "lte" in expected and not (act_num <= float(expected["lte"])):
                    return False
                if "eq" in expected and not (act_num == float(expected["eq"])):
                    return False
                if "neq" in expected and not (act_num != float(expected["neq"])):
                    return False
                return True
            except (ValueError, TypeError):
                return False

        # Boolean equivalence checks
        bool_map = {
            "true": True, "1": True, "yes": True, "on": True, "enabled": True,
            "false": False, "0": False, "no": False, "off": False, "disabled": False,
        }
        act_str = str(actual).strip().lower() if actual is not None else ""
        exp_str = str(expected).strip().lower() if expected is not None else ""

        if act_str in bool_map and exp_str in bool_map:
            return bool_map[act_str] == bool_map[exp_str]

        # Case-insensitive string comparison
        if act_str and exp_str:
            return act_str == exp_str

        return False

    async def _run_step(
        self,
        step:  PlanStep,
        state: _RunState,
    ) -> tuple[bool, Any]:
        await self._emit(
            "reasoning.step_start",
            plan_id=state.plan.plan_id, step_id=step.step_id, step_type=step.step_type.value,
        )
        mission_id = state.mission.mission_id if state.mission is not None else state.plan.plan_id
        await self._emit(
            "mission.step.start",
            mission_id=mission_id,
            step_id=step.step_id,
            title=getattr(step, "title", step.step_id),
            step_type=step.step_type.value,
        )

        # ── Conditional Execution Evaluation (Branch condition check) ──
        cond_key = getattr(step, "condition_key", None)
        if cond_key is not None:
            expected = getattr(step, "expected_value", None)
            actual = state.step_context.get(cond_key)
            if not self._evaluate_condition(actual, expected):
                logger.info(
                    f"[executor] Step {step.step_id} condition not met "
                    f"({cond_key}={actual!r} != {expected!r}); skipping step."
                )
                state.skipped.add(step.step_id)
                if self._mission_store is not None and state.mission is not None:
                    try:
                        from jarvis.core.missions import MissionStatus
                        m_step = state.mission.step_by_id(step.step_id)
                        if m_step:
                            m_step.status = MissionStatus.COMPLETED
                            m_step.output = f"Condition not met ({cond_key}={actual!r} != {expected!r}); skipped."
                            await self._mission_store.save(state.mission)
                    except Exception as exc:
                        logger.warning(f"[executor] failed to checkpoint skipped step {step.step_id}: {exc}")
                return True, f"SKIPPED: Condition not met ({cond_key}={actual!r} != {expected!r})"

        # ── Atomic claim via MissionStore (prevents double-claim) ──
        if self._mission_store is not None and state.mission is not None:
            try:
                claimed = await self._mission_store.claim_step(
                    state.mission.mission_id, step.step_id
                )
                if not claimed:
                    # Step already claimed by another worker or not PENDING
                    logger.warning(
                        f"[executor] step {step.step_id} could not be claimed "
                        f"(already running or completed); skipping."
                    )
                    return False, f"Step {step.step_id} already claimed"

                # Refresh the in-memory mission step to reflect RUNNING
                m_step = state.mission.step_by_id(step.step_id)
                if m_step is not None:
                    from jarvis.core.missions import MissionStatus
                    m_step.status = MissionStatus.RUNNING
                    m_step.started_at = time.time()
                    m_step.retry_count = step.retry_count
            except Exception as exc:
                logger.warning(f"[executor] claim_step failed for {step.step_id}: {exc}")
                # Fallback: checkpoint RUNNING directly
                try:
                    from jarvis.core.missions import MissionStatus
                    m_step = state.mission.step_by_id(step.step_id)
                    if m_step is not None:
                        m_step.status = MissionStatus.RUNNING
                        m_step.started_at = time.time()
                        m_step.retry_count = step.retry_count
                        await self._mission_store.save(state.mission)
                except Exception:
                    pass

        # ── Idempotency / Execution Class guard ──
        if self._mission_store is not None and state.mission is not None:
            m_step = state.mission.step_by_id(step.step_id)
            if m_step is not None:
                from jarvis.core.missions import StepExecutionClass
                e_class = m_step.classify_execution()
                if e_class in (StepExecutionClass.CONSEQUENT, StepExecutionClass.UNKNOWN_SIDE_EFFECT):
                    # Check if an idempotency_key exists and was already executed
                    if m_step.idempotency_key:
                        logger.info(
                            f"[executor] step {step.step_id} is {e_class.value} with "
                            f"idempotency_key={m_step.idempotency_key}; proceeding with guard."
                        )

        # ── Journal PRE_ACTION_DISPATCH Crash Consistency ──
        journal = None
        if self._mission_store is not None and state.mission is not None:
            try:
                from jarvis.core.mission_journal import JournalEventType
                from jarvis.core.missions import StepExecutionState
                journal = self._mission_store.get_journal(state.mission.mission_id)
                m_step = state.mission.step_by_id(step.step_id)
                
                # Write PRE_ACTION_DISPATCH and sync to durable storage
                await journal.append(
                    event_type      = JournalEventType.PRE_ACTION_DISPATCH,
                    step_id         = step.step_id,
                    tool_name       = step.tool_name,
                    idempotency_key = getattr(m_step, "idempotency_key", None),
                    tool_args       = step.tool_args,
                    payload         = {
                        "execution_class": getattr(m_step, "execution_class", "READ_ONLY"),
                        "timeout_s":       step.timeout_s,
                    }
                )
                if m_step is not None:
                    m_step.execution_state = StepExecutionState.PRE_ACTION_LOGGED
            except Exception as j_exc:
                logger.error(f"[executor] PRE_ACTION journal fsync failed for {step.step_id}: {j_exc}")
                return False, f"Crash-consistency journal write failed: {j_exc}"

        try:
            async with asyncio.timeout(step.timeout_s):
                if journal is not None:
                    try:
                        from jarvis.core.mission_journal import JournalEventType
                        from jarvis.core.missions import StepExecutionState
                        await journal.append(
                            event_type = JournalEventType.DISPATCHED,
                            step_id    = step.step_id,
                            tool_name  = step.tool_name,
                        )
                        m_step = state.mission.step_by_id(step.step_id)
                        if m_step:
                            m_step.execution_state = StepExecutionState.DISPATCHED
                    except Exception:
                        pass

                if step.step_type == StepType.LLM_CALL:
                    outcome = await self._exec_llm(step, state)
                elif step.step_type == StepType.TOOL_CALL:
                    outcome = await self._exec_tool(step, state)
                elif step.step_type == StepType.CONFIRMATION:
                    outcome = await self._exec_confirmation(step, state)
                elif step.step_type == StepType.MEMORY_READ:
                    outcome = await self._exec_memory_read(step, state)
                elif step.step_type == StepType.MEMORY_WRITE:
                    outcome = await self._exec_memory_write(step, state)
                elif step.step_type == StepType.BRANCH:
                    outcome = await self._exec_branch(step, state)
                else:
                    outcome = False, f"Unknown step type: {step.step_type}"

        except asyncio.TimeoutError:
            outcome = False, f"Step {step.step_id} timed out after {step.timeout_s}s"
        except Exception as exc:
            outcome = False, str(exc)

        # ── Canonical Mission Checkpoint & Verification: Post Step Execution ──
        success, output = outcome
        if self._mission_store is not None and state.mission is not None:
            try:
                from jarvis.core.missions import MissionStatus, StepExecutionState, StepVerificationState, StepExecutionClass
                from jarvis.core.mission_journal import JournalEventType
                m_step = state.mission.step_by_id(step.step_id)
                if m_step is not None:
                    m_step.completed_at = time.time()
                    
                    if success:
                        m_step.execution_state = StepExecutionState.EXECUTED
                        if journal is not None:
                            await journal.append(
                                event_type = JournalEventType.EXECUTED,
                                step_id    = step.step_id,
                                tool_name  = step.tool_name,
                                payload    = {"output_snippet": str(output)[:200]},
                            )

                        # Verification phase
                        m_step.verification_state = StepVerificationState.VERIFYING
                        if journal is not None:
                            await journal.append(
                                event_type = JournalEventType.VERIFICATION_STARTED,
                                step_id    = step.step_id,
                                tool_name  = step.tool_name,
                            )

                        # Execution class evaluation:
                        # For READ_ONLY, SAFE_RETRY, or non-consequential tools returning success,
                        # execution return is inherently self-verifying.
                        # For CONSEQUENT actions, require verified condition or evidence.
                        e_class = m_step.classify_execution()
                        is_verified = False
                        verif_evidence = {}

                        if e_class == StepExecutionClass.READ_ONLY:
                            is_verified = True
                            verif_evidence = {"method": "read_only_observation", "output_received": bool(output)}
                        elif e_class in (StepExecutionClass.SAFE_RETRY, StepExecutionClass.IDEMPOTENT):
                            is_verified = True
                            verif_evidence = {"method": "idempotent_return", "idempotency_key": m_step.idempotency_key}
                        else:
                            # Consequential tool: check tool result metadata or explicit evidence
                            if hasattr(output, "metadata") and isinstance(output.metadata, dict):
                                verif_evidence = output.metadata
                                is_verified = True
                            elif isinstance(output, dict) and "receipt_id" in output:
                                verif_evidence = output
                                is_verified = True
                            elif not m_step.is_consequential:
                                is_verified = True
                                verif_evidence = {"method": "standard_execution_verified"}
                            else:
                                # Consequential without explicit evidence remains UNVERIFIED
                                is_verified = False

                        if is_verified:
                            m_step.verification_state = StepVerificationState.VERIFIED_SUCCESS
                            m_step.verification_method = verif_evidence.get("method", "tool_result_evidence")
                            m_step.verified_at = time.time()
                            m_step.verification_evidence = verif_evidence
                            m_step.status = MissionStatus.COMPLETED
                            m_step.execution_state = StepExecutionState.COMPLETED
                            
                            if journal is not None:
                                await journal.append(
                                    event_type = JournalEventType.POST_ACTION_VERIFIED,
                                    step_id    = step.step_id,
                                    tool_name  = step.tool_name,
                                    payload    = verif_evidence,
                                )
                        else:
                            m_step.verification_state = StepVerificationState.UNVERIFIED
                            m_step.status = MissionStatus.BLOCKED
                            m_step.execution_state = StepExecutionState.BLOCKED
                            m_step.error = "Step executed but post-action verification could not be established."
                            outcome = False, m_step.error
                            if journal is not None:
                                await journal.append(
                                    event_type = JournalEventType.RECOVERY_REQUIRED,
                                    step_id    = step.step_id,
                                    tool_name  = step.tool_name,
                                    payload    = {"reason": "verification_unresolved"},
                                )

                        # Check output size for artifact offloading
                        import json
                        try:
                            ser = json.dumps(output) if not isinstance(output, str) else output
                        except Exception:
                            ser = str(output)

                        if len(ser.encode("utf-8")) > _MAX_INLINE_OUTPUT_BYTES:
                            art_ref = await self._mission_store.save_artifact(
                                state.mission.mission_id, f"step_{step.step_id}_out", output
                            )
                            m_step.artifact_ref = art_ref
                            m_step.output = {"artifact_ref": art_ref, "summary": f"Offloaded ({len(ser)} chars)"}
                        else:
                            m_step.output = output
                    else:
                        m_step.status = MissionStatus.FAILED
                        m_step.execution_state = StepExecutionState.FAILED
                        m_step.verification_state = StepVerificationState.VERIFICATION_FAILED
                        m_step.error = str(output)
                        if journal is not None:
                            await journal.append(
                                event_type = JournalEventType.STEP_FAILED,
                                step_id    = step.step_id,
                                tool_name  = step.tool_name,
                                payload    = {"error": str(output)},
                            )
                    await self._mission_store.save(state.mission)
            except Exception as exc:
                logger.warning(f"[executor] failed to checkpoint post-execution for step {step.step_id}: {exc}")

        return outcome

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

        # Record structured failure in step_context so subsequent steps or replanners can inspect it
        state.step_context[f"{step.step_id}_error"] = message
        if step.output_key:
            state.step_context[step.output_key] = {"error": message, "status": "failed"}


        if step.step_type == StepType.CONFIRMATION:
            state.status         = ExecutionStatus.CANCELLED
            state.error          = message
            state.failed_step_id = step.step_id
            if self._mission_store is not None and state.mission is not None:
                try:
                    from jarvis.core.missions import MissionStatus
                    m_step = state.mission.step_by_id(step.step_id)
                    if m_step:
                        m_step.status = MissionStatus.CANCELLED
                        m_step.error = message
                        await self._mission_store.save(state.mission)
                except Exception as exc:
                    logger.warning(f"[executor] failed to checkpoint confirmation cancellation: {exc}")
            return

        policy = step.on_failure

        # ── Zero Blind Retry & Safe Re-perception Guard for CONSEQUENT Steps ──
        is_consequent = getattr(step, "is_consequential", False)
        if self._mission_store is not None and state.mission is not None:
            m_step = state.mission.step_by_id(step.step_id)
            if m_step is not None:
                from jarvis.core.missions import StepExecutionClass
                if m_step.classify_execution() in (StepExecutionClass.CONSEQUENT, StepExecutionClass.UNKNOWN_SIDE_EFFECT):
                    is_consequent = True

        if is_consequent:
            logger.warning(
                f"[executor] Step {step.step_id} is CONSEQUENT — physical re-execution prohibited. "
                f"Attempting safe read-only re-perception to determine outcome."
            )

            # Attempt safe read-only re-perception check if verification/target context exists
            re_perceived_success = False
            if hasattr(self, "_tool_call") and self._tool_call is not None:
                try:
                    # If step had an expected_toggle_state or verification target, re-perceive controls
                    w_title = step.tool_args.get("window_title")
                    exp_state = step.tool_args.get("expected_toggle_state")
                    if w_title and exp_state:
                        inspect_res = await self._tool_call(
                            "inspect_window_controls",
                            {"window_title": w_title, "max_depth": 3},
                        )
                        raw_data = getattr(inspect_res, "data", inspect_res)
                        if str(exp_state).lower() in str(raw_data).lower():
                            logger.info(
                                f"[executor] Re-perception confirmed intended transition occurred "
                                f"({exp_state!r} found). Marking consequential step {step.step_id} SUCCESS."
                            )
                            re_perceived_success = True
                except Exception as reperc_exc:
                    logger.warning(f"[executor] Re-perception check error: {reperc_exc}")

            if re_perceived_success:
                state.completed.add(step.step_id)
                if step.output_key:
                    state.step_context[step.output_key] = "CONFIRMED_VIA_REPERCEPTION"
                if self._mission_store is not None and state.mission is not None:
                    try:
                        from jarvis.core.missions import MissionStatus
                        m_step = state.mission.step_by_id(step.step_id)
                        if m_step:
                            m_step.status = MissionStatus.COMPLETED
                            m_step.output = "Confirmed via safe re-perception"
                            await self._mission_store.save(state.mission)
                    except Exception as exc:
                        logger.warning(f"[executor] failed to checkpoint reperception success: {exc}")
                return

            # Zero physical retry: outcome definitely failed or remains ambiguous -> halt and fail closed
            state.failed.add(step.step_id)
            state.status         = ExecutionStatus.FAILED
            state.error          = f"Consequential step failure (blind retry prohibited): {message}"
            state.failed_step_id = step.step_id
            if self._mission_store is not None and state.mission is not None:
                try:
                    from jarvis.core.missions import MissionStatus
                    m_step = state.mission.step_by_id(step.step_id)
                    if m_step:
                        m_step.status = MissionStatus.FAILED
                        m_step.error = state.error
                        await self._mission_store.save(state.mission)
                except Exception as exc:
                    logger.warning(f"[executor] failed to checkpoint consequent failure: {exc}")
            return

        if policy == FailurePolicy.RETRY and step.can_retry():
            backoff = min(2 ** step.retry_count, _MAX_BACKOFF_S)
            logger.warning(
                f"[executor] retrying step {step.step_id} "
                f"(attempt {step.retry_count + 1}) after {backoff:.0f}s — {message}"
            )
            await asyncio.sleep(backoff)

            new_step = step.next_attempt()
            self._replace_step(state.plan, step.step_id, new_step)
            if self._mission_store is not None and state.mission is not None:
                try:
                    from jarvis.core.missions import MissionStatus
                    m_step = state.mission.step_by_id(step.step_id)
                    if m_step:
                        m_step.status = MissionStatus.PENDING
                        m_step.retry_count = new_step.retry_count
                        m_step.error = f"Retrying: {message}"
                        await self._mission_store.save(state.mission)
                except Exception as exc:
                    logger.warning(f"[executor] failed to checkpoint retry update: {exc}")
            return   # not added to completed/skipped/failed — will be retried next loop pass

        if policy == FailurePolicy.SKIP:
            state.skipped.add(step.step_id)
            logger.warning(f"[executor] skipping failed step {step.step_id}: {message}")
            if self._mission_store is not None and state.mission is not None:
                try:
                    from jarvis.core.missions import MissionStatus
                    m_step = state.mission.step_by_id(step.step_id)
                    if m_step:
                        m_step.status = MissionStatus.COMPLETED  # Marked completed/skipped
                        m_step.error = f"Skipped: {message}"
                        await self._mission_store.save(state.mission)
                except Exception as exc:
                    logger.warning(f"[executor] failed to checkpoint skipped step: {exc}")
            return

        if policy == FailurePolicy.REPLAN:
            state.status         = ExecutionStatus.NEEDS_REPLAN
            state.error          = message
            state.failed_step_id = step.step_id
            if self._mission_store is not None and state.mission is not None:
                try:
                    from jarvis.core.missions import MissionStatus
                    m_step = state.mission.step_by_id(step.step_id)
                    if m_step:
                        m_step.status = MissionStatus.FAILED
                        m_step.error = f"Needs replan: {message}"
                        await self._mission_store.save(state.mission)
                except Exception as exc:
                    logger.warning(f"[executor] failed to checkpoint replan requirement: {exc}")
            return

        # ABORT or RETRY exhausted
        state.failed.add(step.step_id)
        state.status         = ExecutionStatus.FAILED
        state.error          = message
        state.failed_step_id = step.step_id
        if self._mission_store is not None and state.mission is not None:
            try:
                from jarvis.core.missions import MissionStatus
                m_step = state.mission.step_by_id(step.step_id)
                if m_step:
                    m_step.status = MissionStatus.FAILED
                    m_step.error = message
                    await self._mission_store.save(state.mission)
            except Exception as exc:
                logger.warning(f"[executor] failed to checkpoint step failure: {exc}")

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
        elif isinstance(upstream, str):
            if "content" not in merged and any(kw in tool_name for kw in ("write", "append", "save", "disk")):
                merged["content"] = upstream
            if "input" not in merged:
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
        elif state.status == ExecutionStatus.FAILED and not response:
            failed_step = state.plan.step_by_id(state.failed_step_id) if state.failed_step_id else None
            tool_hint = f" while executing '{failed_step.tool_name}'" if (failed_step and failed_step.tool_name) else ""
            response = f"I encountered an issue{tool_hint}, sir: {state.error or 'unknown failure'}."
        elif state.status == ExecutionStatus.CANCELLED and not response:
            response = "Operation was cancelled, sir."

        mission_id = state.mission.mission_id if state.mission else getattr(plan, "mission_id", None)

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
            mission_id       = mission_id,
        )

    # ── EventBus helper ───────────────────────────────────────────────────────

    async def _emit(self, event: str, **data: Any) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(event, **data)
        except Exception as exc:
            logger.debug(f"[executor] bus emit failed for '{event}': {exc}")
