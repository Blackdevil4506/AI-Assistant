"""
jarvis/reasoning/planner.py
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.memory.types import MemoryContext
    from jarvis.reasoning.intent import IntentResult
    from jarvis.reasoning.policy import ReasoningPolicy

logger = logging.getLogger(__name__)


# ── Enums ─────────────────────────────────────────────────────────────────────

class PlanStrategy(str, Enum):
    DIRECT_TOOL  = "DIRECT_TOOL"
    LLM_GUIDED   = "LLM_GUIDED"
    TOOL_CHAIN   = "TOOL_CHAIN"
    MIXED        = "MIXED"
    CONVERSATION = "CONVERSATION"


class StepType(str, Enum):
    LLM_CALL     = "LLM_CALL"
    TOOL_CALL    = "TOOL_CALL"
    CONFIRMATION = "CONFIRMATION"
    MEMORY_READ  = "MEMORY_READ"
    MEMORY_WRITE = "MEMORY_WRITE"
    BRANCH       = "BRANCH"


class FailurePolicy(str, Enum):
    RETRY   = "RETRY"
    SKIP    = "SKIP"
    ABORT   = "ABORT"
    REPLAN  = "REPLAN"


class TaskPriority(int, Enum):
    CRITICAL   = 1
    HIGH       = 2
    NORMAL     = 3
    LOW        = 4
    BACKGROUND = 5


# ── PlanStep ──────────────────────────────────────────────────────────────────

@dataclass
class PlanStep:
    """
    Single unit of work within an ExecutionPlan.

    depends_on / output_key / input_from together form a DAG
    that the Executor traverses. Steps with empty depends_on
    are eligible to run immediately (possibly concurrently).
    """

    step_id:     str
    step_type:   StepType
    tool_name:   Optional[str]       = None    # TOOL_CALL steps
    tool_args:   Dict[str, Any]      = field(default_factory=dict)
    prompt_hint: Optional[str]       = None    # LLM_CALL steps — injected into prompt
    depends_on:  List[str]           = field(default_factory=list)  # step_ids
    retry_count: int                 = 0
    max_retries: int                 = 2
    timeout_s:   float               = 20.0
    on_failure:  FailurePolicy       = FailurePolicy.RETRY
    output_key:     Optional[str]       = None    # key stored in shared step-context
    input_from:     Optional[str]       = None    # step_id whose output feeds this step
    condition_key:  Optional[str]       = None    # for conditional execution
    expected_value: Optional[Any]       = None    # expected value for condition_key
    user_facing_summary: Optional[str]  = None    # Safe narration text for milestones (no CoT)

    def is_ready(self, completed: set[str]) -> bool:
        """True when all dependency steps have completed."""
        return all(dep in completed for dep in self.depends_on)

    def can_retry(self) -> bool:
        return self.retry_count < self.max_retries

    def next_attempt(self) -> "PlanStep":
        """Return a copy of this step with retry_count incremented."""
        import copy
        s = copy.replace(self, retry_count=self.retry_count + 1)
        return s

    def to_mission_step(self) -> Any:
        """Convert this PlanStep into a canonical core.missions.MissionStep."""
        from jarvis.core.missions import MissionStep, MissionStatus, StepFailurePolicy
        ms = MissionStep(
            step_id             = self.step_id,
            title               = self.tool_name or self.prompt_hint or self.step_id,
            step_type           = self.step_type,
            tool_name           = self.tool_name,
            tool_args           = dict(self.tool_args),
            prompt_hint         = self.prompt_hint,
            depends_on          = list(self.depends_on),
            status              = MissionStatus.PENDING,
            retry_count         = self.retry_count,
            max_retries         = self.max_retries,
            timeout_s           = self.timeout_s,
            on_failure          = StepFailurePolicy(self.on_failure.value),
            output_key          = self.output_key,
            input_from          = self.input_from,
            condition_key       = self.condition_key,
            expected_value      = self.expected_value,
            idempotency_key     = getattr(self, "idempotency_key", None),
            is_consequential    = getattr(self, "is_consequential", False),
            user_facing_summary = getattr(self, "user_facing_summary", None),
        )
        ms.execution_class = ms.classify_execution()
        return ms

    @classmethod
    def from_mission_step(cls, ms: Any) -> "PlanStep":
        """Convert a canonical core.missions.MissionStep into a PlanStep."""
        from jarvis.core.missions import MissionStep
        failure_pol = FailurePolicy.RETRY
        if hasattr(ms, "on_failure") and ms.on_failure:
            try:
                failure_pol = FailurePolicy(ms.on_failure.value if hasattr(ms.on_failure, "value") else str(ms.on_failure))
            except Exception:
                failure_pol = FailurePolicy.RETRY

        step = cls(
            step_id             = ms.step_id,
            step_type           = ms.step_type,
            tool_name           = ms.tool_name,
            tool_args           = dict(ms.tool_args or {}),
            prompt_hint         = getattr(ms, "prompt_hint", None),
            depends_on          = list(ms.depends_on or []),
            retry_count         = ms.retry_count,
            max_retries         = ms.max_retries,
            timeout_s           = getattr(ms, "timeout_s", 20.0),
            on_failure          = failure_pol,
            output_key          = ms.output_key,
            input_from          = getattr(ms, "input_from", None),
            condition_key       = getattr(ms, "condition_key", None),
            expected_value      = getattr(ms, "expected_value", None),
            user_facing_summary = getattr(ms, "user_facing_summary", None),
        )
        step.is_consequential = getattr(ms, "is_consequential", False)
        step.idempotency_key = getattr(ms, "idempotency_key", None)
        return step


# ── ExecutionPlan ─────────────────────────────────────────────────────────────

@dataclass
class ExecutionPlan:
    """
    Ordered, dependency-resolved set of PlanSteps produced by TaskPlanner.

    Steps form a DAG:
        - Steps with empty depends_on start immediately.
        - Steps with depends_on wait until all listed step_ids complete.
        - output_key / input_from thread values between steps.
    """

    plan_id:               str
    steps:                 List[PlanStep]
    intent:                Optional[Any]       = None
    strategy:              PlanStrategy        = PlanStrategy.DIRECT_TOOL
    objective:             Optional[str]       = None
    priority:              TaskPriority        = TaskPriority.NORMAL
    timeout_s:             float               = 60.0
    cancellable:           bool                = True
    interruptible:         bool                = True
    requires_confirmation: bool                = False
    confirmation_message:  Optional[str]       = None
    scheduled_at:          Optional[datetime]  = None   # scheduling hook
    parent_plan_id:        Optional[str]       = None   # sub-plan linkage
    created_at:            datetime            = field(default_factory=datetime.utcnow)
    max_replans:           int                 = 2
    mission_id:            Optional[str]       = None   # linkage to canonical Mission

    # ── Helpers ───────────────────────────────────────────────────────────────

    def step_by_id(self, step_id: str) -> Optional[PlanStep]:
        return next((s for s in self.steps if s.step_id == step_id), None)

    def ready_steps(self, completed: set[str]) -> List[PlanStep]:
        """Return all steps whose dependencies are satisfied and not yet completed."""
        return [
            s for s in self.steps
            if s.step_id not in completed and s.is_ready(completed)
        ]

    def all_step_ids(self) -> set[str]:
        return {s.step_id for s in self.steps}

    def to_mission(self) -> Any:
        """
        Compile this ExecutionPlan directly into a canonical core.missions.Mission.
        Authoritative representation for disk persistence, recovery, and mobile sync.
        """
        from jarvis.core.missions import Mission, MissionStatus
        from jarvis.reasoning.intent import IntentCategory
        mid = self.mission_id or (f"msn_{self.plan_id}" if not self.plan_id.startswith("msn_") else self.plan_id)
        mission_steps = [s.to_mission_step() for s in self.steps]

        obj = self.objective or (self.intent.raw_text if hasattr(self.intent, "raw_text") else "Autonomous Mission")
        cat = getattr(self.intent, "intent", IntentCategory.AUTOMATION) if self.intent else IntentCategory.AUTOMATION

        return Mission(
            mission_id      = mid,
            objective       = obj,
            intent_category = cat,
            priority        = self.priority,
            status          = MissionStatus.PENDING,
            steps           = mission_steps,
            context         = {
                "plan_id":               self.plan_id,
                "strategy":              self.strategy.value if hasattr(self.strategy, "value") else str(self.strategy),
                "timeout_s":             self.timeout_s,
                "cancellable":           self.cancellable,
                "interruptible":         self.interruptible,
                "requires_confirmation": self.requires_confirmation,
                "confirmation_message":  self.confirmation_message,
                "parent_plan_id":        self.parent_plan_id,
            },
            created_at      = self.created_at.timestamp() if hasattr(self.created_at, "timestamp") else time.time(),
            updated_at      = time.time(),
            metadata        = {
                "max_replans": self.max_replans,
            },
        )

    @classmethod
    def from_mission(cls, mission: Any, intent: Optional["IntentResult"] = None) -> "ExecutionPlan":
        """
        Translate a canonical core.missions.Mission into an ExecutionPlan facade.
        """
        from jarvis.reasoning.intent import IntentCategory, IntentResult
        from jarvis.core.missions import Mission
        ctx = mission.context or {}
        strat_str = ctx.get("strategy", PlanStrategy.DIRECT_TOOL.value)
        try:
            strategy = PlanStrategy(strat_str)
        except Exception:
            strategy = PlanStrategy.DIRECT_TOOL

        if intent is None:
            cat = mission.intent_category if hasattr(mission, "intent_category") else IntentCategory.AUTOMATION
            intent = IntentResult(intent=cat, raw_text=mission.objective, confidence=1.0)

        steps = [PlanStep.from_mission_step(s) for s in mission.steps]
        plan_id = ctx.get("plan_id", mission.mission_id)

        return cls(
            plan_id               = plan_id,
            intent                = intent,
            strategy              = strategy,
            steps                 = steps,
            priority              = mission.priority if hasattr(mission, "priority") else TaskPriority.NORMAL,
            timeout_s             = float(ctx.get("timeout_s", 60.0)),
            cancellable           = bool(ctx.get("cancellable", True)),
            interruptible         = bool(ctx.get("interruptible", True)),
            requires_confirmation = bool(ctx.get("requires_confirmation", False)),
            confirmation_message  = ctx.get("confirmation_message"),
            parent_plan_id        = ctx.get("parent_plan_id"),
            max_replans           = int(mission.metadata.get("max_replans", 2)),
            mission_id            = mission.mission_id,
        )


# ── TaskPlanner ───────────────────────────────────────────────────────────────

class TaskPlanner:
    """
    Converts an IntentResult into a concrete ExecutionPlan.

    Consults ReasoningPolicy for:
        - strategy selection
        - retry limits per intent
        - timeout per intent
        - confirmation requirements
        - default task priority

    MemoryContext is used to pre-fill tool arguments from known facts
    and user profile (e.g. known app paths, preferences).
    """

    def __init__(
        self,
        memory: Optional[Any] = None,       # MemoryManager — avoids circular import
        policy: Optional[Any] = None,       # ReasoningPolicy
        bus:    Any = None,
    ) -> None:
        if policy is None:
            from jarvis.reasoning.policy import ReasoningPolicy
            policy = ReasoningPolicy()
        self._memory = memory
        self._policy = policy
        self._bus    = bus

    # ── Public API ────────────────────────────────────────────────────────────

    async def plan(
        self,
        intent:  "IntentResult",
        context: "MemoryContext",
    ) -> ExecutionPlan:
        """
        Build an ExecutionPlan for the given intent and memory context.

        Flow:
          1. Ask policy for strategy, priority, timeout, retries.
          2. Select a builder for the strategy.
          3. Inject confirmation step if policy requires it.
          4. Return the completed plan.
        """
        from jarvis.reasoning.intent import IntentCategory

        strategy  = self._policy.select_strategy(intent)
        priority  = self._policy.default_priority(intent)
        timeout   = self._policy.timeout_s(intent)
        retries   = self._policy.max_retries(intent)

        plan_id   = str(uuid.uuid4())
        steps: List[PlanStep] = []

        # ── Phase 10.2.9: Subordinate Compound Desktop Planner ──
        from jarvis.reasoning.compound_planner import CompoundDesktopPlanner
        compound_helper = CompoundDesktopPlanner()

        # ── Phase 10.2.10: Subordinate Browser Planner ──
        from jarvis.reasoning.browser_planner import BrowserPlanner
        browser_helper = BrowserPlanner()

        # ── Phase 10.2.11: Subordinate Communication Planner ──
        from jarvis.reasoning.communication_planner import CommunicationPlanner
        comm_helper = CommunicationPlanner()

        if compound_helper.is_compound_desktop_intent(intent):
            steps = compound_helper.synthesize_compound_mission(intent, context)
            strategy = PlanStrategy.TOOL_CHAIN
        elif browser_helper.is_browser_intent(intent):
            steps = browser_helper.synthesize_browser_mission(intent, context)
            strategy = PlanStrategy.TOOL_CHAIN
        elif comm_helper.is_communication_intent(intent):
            steps = comm_helper.synthesize_communication_mission(intent, context)
            strategy = PlanStrategy.TOOL_CHAIN
        elif strategy == PlanStrategy.CONVERSATION:
            steps = self._build_conversation(intent, retries)

        elif strategy == PlanStrategy.DIRECT_TOOL:
            steps = self._build_direct_tool(intent, context, retries)

        elif strategy == PlanStrategy.LLM_GUIDED:
            steps = self._build_llm_guided(intent, context, retries)

        elif strategy == PlanStrategy.TOOL_CHAIN:
            steps = self._build_tool_chain(intent, context, retries)

        elif strategy == PlanStrategy.MIXED:
            steps = self._build_mixed(intent, context, retries)

        else:
            steps = self._build_conversation(intent, retries)

        # Scheduling hook — set for SCHEDULING intents
        scheduled_at: Optional[datetime] = None
        if intent.intent == IntentCategory.SCHEDULING:
            scheduled_at = _parse_scheduled_at(intent.entities)

        plan = ExecutionPlan(
            plan_id      = plan_id,
            intent       = intent,
            strategy     = strategy,
            steps        = steps,
            priority     = priority,
            timeout_s    = timeout,
            cancellable  = True,
            interruptible= priority not in (TaskPriority.CRITICAL,),
            scheduled_at = scheduled_at,
        )

        # Insert CONFIRMATION step if required
        if self._policy.requires_confirmation(intent, plan):
            plan = self._inject_confirmation(plan, intent)

        if self._bus:
            await self._bus.emit(
                "reasoning.plan_created",
                plan_id  = plan_id,
                strategy = strategy.value,
                steps    = len(steps),
                intent   = intent.intent.value,
            )

        logger.info(
            f"[planner] plan_id={plan_id} strategy={strategy.value} "
            f"steps={len(plan.steps)} priority={priority.name}"
        )
        return plan

    async def replan(
        self,
        plan:    ExecutionPlan,
        failure: "_FailureRecord",
    ) -> ExecutionPlan:
        """
        Called by ReflectionEngine when replan_recommended=True.
        Generates a revised plan informed by the failure record.
        """
        if plan.max_replans <= 0:
            logger.warning(f"[planner] replan refused — max_replans exhausted for {plan.plan_id}")
            return plan

        # Rebuild with same intent but reduced max_replans and a hint injected
        intent = plan.intent
        intent_with_hint = _inject_failure_hint(intent, failure)

        new_plan = await self.plan(intent_with_hint, _empty_context())
        new_plan = ExecutionPlan(
            **{
                **new_plan.__dict__,
                "parent_plan_id": plan.plan_id,
                "max_replans":    plan.max_replans - 1,
            }
        )

        logger.info(
            f"[planner] replan plan_id={new_plan.plan_id} "
            f"parent={plan.plan_id} replans_left={new_plan.max_replans}"
        )
        return new_plan

    async def revise_plan(
        self,
        mission: Any,
        failed_or_stale_step_id: str,
        recovery_observations: Dict[str, Any],
    ) -> Any:
        """
        Phase 10.2.13 Recovery Plan Revision Contract.
        
        Rules:
        - original objective is immutable.
        - priority is immutable unless explicit user action changes it.
        - completed + VERIFIED_SUCCESS steps are frozen (never re-executed).
        - only unresolved execution (failed, stale, or downstream blocked) may be adapted.
        - environmental prerequisites may be restored (e.g. re-navigating browser, re-focusing window).
        - revised steps must pass normal execution classification (classify_execution()).
        - revised steps must pass SecurityGate.
        - previous confirmations do not automatically transfer to new steps.
        - increment plan_version / revision_count.
        - persist revision audit trail in mission context/journal.
        """
        from jarvis.core.missions import MissionStatus, StepVerificationState, StepExecutionClass
        
        orig_obj = mission.objective
        orig_pri = mission.priority
        
        logger.info(
            f"[planner] revise_plan requested for mission {mission.mission_id}, "
            f"step {failed_or_stale_step_id}. Observations: {list(recovery_observations.keys())}"
        )
        
        # Identify the stale or failed step
        target_step = mission.step_by_id(failed_or_stale_step_id)
        if not target_step:
            logger.warning(f"[planner] target step {failed_or_stale_step_id} not found in mission {mission.mission_id}")
            return mission

        # Frozen step invariant: if already completed and verified success, cannot be revised/re-executed
        if target_step.status == MissionStatus.COMPLETED and target_step.verification_state == StepVerificationState.VERIFIED_SUCCESS:
            logger.warning(f"[planner] step {failed_or_stale_step_id} is already completed & verified; refusing revision")
            return mission

        # Adapt step arguments or environment restoration based on observations
        if "re_perceived_args" in recovery_observations:
            target_step.tool_args.update(recovery_observations["re_perceived_args"])
            logger.info(f"[planner] updated step {failed_or_stale_step_id} args from re-perception observations")

        # Handle UI / Browser environmental drift:
        # e.g., stale window HWND or browser tab crashed/closed
        if recovery_observations.get("browser_restart_needed") or recovery_observations.get("navigation_lost"):
            nav_url = recovery_observations.get("target_url") or target_step.tool_args.get("url")
            if nav_url:
                from jarvis.core.missions import MissionStep, StepType, StepFailurePolicy
                nav_step_id = f"restore_nav_{uuid.uuid4().hex[:6]}"
                nav_step = MissionStep(
                    step_id               = nav_step_id,
                    title                 = f"Restore browser session to {nav_url}",
                    step_type             = StepType.TOOL_CALL,
                    tool_name             = "browser_navigate",
                    tool_args             = {"url": nav_url},
                    depends_on            = list(target_step.depends_on),
                    status                = MissionStatus.PENDING,
                    on_failure            = StepFailurePolicy.ABORT,
                    is_consequential      = False,
                )
                nav_step.execution_class = nav_step.classify_execution()
                
                # Target step now depends on the restored navigation step
                target_step.depends_on = [nav_step_id]
                
                # Insert navigation step before target_step
                idx = mission.steps.index(target_step)
                mission.steps.insert(idx, nav_step)
                logger.info(f"[planner] injected environmental restoration step {nav_step_id} into mission DAG")

        # Classify all steps again to ensure safety invariant
        for s in mission.steps:
            s.execution_class = s.classify_execution()

        # Update revision metadata & plan_version
        curr_ver = mission.context.get("plan_version", 1)
        mission.context["plan_version"] = curr_ver + 1
        
        revisions = mission.metadata.setdefault("revision_history", [])
        revisions.append({
            "revised_at": time.time(),
            "target_step_id": failed_or_stale_step_id,
            "observations": {k: str(v) for k, v in recovery_observations.items()},
            "plan_version": curr_ver + 1,
        })
        
        # Enforce objective and priority immutability
        mission.objective = orig_obj
        mission.priority = orig_pri
        mission.updated_at = time.time()
        
        if self._bus:
            await self._bus.emit(
                "mission.plan_revised",
                mission_id              = mission.mission_id,
                failed_or_stale_step_id = failed_or_stale_step_id,
                plan_version            = curr_ver + 1,
            )
            
        return mission

    def _build_conversation(
        self,
        intent:  "IntentResult",
        retries: int,
    ) -> List[PlanStep]:
        return [
            PlanStep(
                step_id     = _sid(),
                step_type   = StepType.LLM_CALL,
                prompt_hint = intent.raw_text,
                max_retries = retries,
                on_failure  = FailurePolicy.ABORT,
                output_key  = "response",
            )
        ]

    def _build_direct_tool(
        self,
        intent:  "IntentResult",
        context: "MemoryContext",
        retries: int,
    ) -> List[PlanStep]:
        tool_name, tool_args = _resolve_tool(intent, context)

        if tool_name is None:
            return self._build_conversation(intent, retries)

        return [
            PlanStep(
                step_id     = _sid(),
                step_type   = StepType.TOOL_CALL,
                tool_name   = tool_name,
                tool_args   = tool_args,
                max_retries = retries,
                on_failure  = FailurePolicy.RETRY,
                output_key  = "tool_result",
            )
        ]

    def _build_llm_guided(
        self,
        intent:  "IntentResult",
        context: "MemoryContext",
        retries: int,
    ) -> List[PlanStep]:
        """
        LLM decides which tool(s) to call.
        Step 1 — MEMORY_READ to enrich context.
        Step 2 — LLM_CALL to reason and select tool(s).
        Step 3+ — TOOL_CALL steps produced dynamically by Executor from LLM output.
        """
        s_mem = _sid()
        s_llm = _sid()

        return [
            PlanStep(
                step_id    = s_mem,
                step_type  = StepType.MEMORY_READ,
                tool_args  = {"query": intent.raw_text},
                depends_on = [],
                output_key = "memory_context",
                on_failure = FailurePolicy.SKIP,
            ),
            PlanStep(
                step_id     = s_llm,
                step_type   = StepType.LLM_CALL,
                prompt_hint = intent.raw_text,
                depends_on  = [s_mem],
                input_from  = s_mem,
                max_retries = retries,
                on_failure  = FailurePolicy.RETRY,
                output_key  = "response",
            ),
        ]

    def _build_tool_chain(
        self,
        intent:  "IntentResult",
        context: "MemoryContext",
        retries: int,
    ) -> List[PlanStep]:
        """
        Sequential deterministic tool chain.
        Step 1 — MEMORY_READ.
        Step 2 — LLM_CALL to produce ordered tool list.
        Step 3 — TOOL_CALL placeholder; Executor expands it per LLM output.
        """
        s_mem  = _sid()
        s_plan = _sid()
        s_exec = _sid()

        return [
            PlanStep(
                step_id    = s_mem,
                step_type  = StepType.MEMORY_READ,
                tool_args  = {"query": intent.raw_text},
                depends_on = [],
                output_key = "memory_context",
                on_failure = FailurePolicy.SKIP,
            ),
            PlanStep(
                step_id     = s_plan,
                step_type   = StepType.LLM_CALL,
                prompt_hint = (
                    f"Plan a sequential tool chain for: {intent.raw_text}. "
                    f"Return JSON list of {{tool_name, tool_args}} objects only."
                ),
                depends_on  = [s_mem],
                input_from  = s_mem,
                on_failure  = FailurePolicy.ABORT,
                output_key  = "tool_chain",
            ),
            PlanStep(
                step_id    = s_exec,
                step_type  = StepType.TOOL_CALL,
                tool_name  = "__chain__",   # sentinel — Executor expands tool_chain
                depends_on = [s_plan],
                input_from = s_plan,
                max_retries= retries,
                on_failure = FailurePolicy.RETRY,
                output_key = "response",
            ),
        ]

    def _build_mixed(
        self,
        intent:  "IntentResult",
        context: "MemoryContext",
        retries: int,
    ) -> List[PlanStep]:
        """
        LLM_GUIDED with an additional deterministic TOOL_CALL at the end.
        Used for SCHEDULING intents: LLM parses natural-language time,
        then a tool step writes the scheduled task.
        """
        from jarvis.reasoning.intent import IntentCategory

        base   = self._build_llm_guided(intent, context, retries)
        s_tool = _sid()
        last   = base[-1].step_id

        tool_name = "schedule_task"   # resolved by Executor from tool registry
        if intent.intent == IntentCategory.SCHEDULING:
            tool_name = "schedule_task"

        base.append(
            PlanStep(
                step_id    = s_tool,
                step_type  = StepType.TOOL_CALL,
                tool_name  = tool_name,
                tool_args  = intent.entities,
                depends_on = [last],
                input_from = last,
                max_retries= retries,
                on_failure = FailurePolicy.RETRY,
                output_key = "response",
            )
        )
        return base

    # ── Confirmation injection ────────────────────────────────────────────────

    def _inject_confirmation(
        self,
        plan:   ExecutionPlan,
        intent: "IntentResult",
    ) -> ExecutionPlan:
        """
        Insert a CONFIRMATION step before any destructive TOOL_CALL.
        The CONFIRMATION step depends on nothing and all destructive steps
        depend on it, so the user must approve before execution proceeds.
        """
        confirm_id = _sid()
        confirm_step = PlanStep(
            step_id     = confirm_id,
            step_type   = StepType.CONFIRMATION,
            prompt_hint = _build_confirmation_message(intent),
            depends_on  = [],
            on_failure  = FailurePolicy.ABORT,
            output_key  = "confirmed",
        )

        # All destructive tool steps now depend on confirmation
        destructive = {
            "delete_file", "kill_process", "run_command",
            "write_file",  "append_file",
        }
        updated_steps = []
        for step in plan.steps:
            if (
                step.step_type == StepType.TOOL_CALL
                and step.tool_name in destructive
                and confirm_id not in step.depends_on
            ):
                step = PlanStep(
                    **{**step.__dict__, "depends_on": [confirm_id] + step.depends_on}
                )
            updated_steps.append(step)

        return ExecutionPlan(
            **{
                **plan.__dict__,
                "steps":                 [confirm_step] + updated_steps,
                "requires_confirmation": True,
                "confirmation_message":  confirm_step.prompt_hint,
            }
        )


# ── Failure record (used by replan) ──────────────────────────────────────────

@dataclass
class _FailureRecord:
    """
    Minimal failure context passed from ReflectionEngine to TaskPlanner.replan().
    """
    failed_step_id: str
    error_message:  str
    failure_hint:   Optional[str] = None   # e.g. "try a different tool"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sid() -> str:
    """Generate a short unique step ID."""
    return str(uuid.uuid4())[:8]


def _resolve_tool(
    intent:  "IntentResult",
    context: "MemoryContext",
) -> tuple[Optional[str], Dict[str, Any]]:
    """
    Map intent + entities to a concrete tool name and argument dict.
    Falls back to (None, {}) when no direct mapping exists.
    """
    from jarvis.reasoning.intent import IntentCategory

    cat    = intent.intent
    ents   = intent.entities
    raw    = intent.raw_text
    text   = raw.lower()

    mapping: Dict[str, tuple[str, Dict[str, Any]]] = {
        IntentCategory.SYSTEM_CONTROL: _resolve_system(text, ents),
        IntentCategory.FILE_OPERATION: _resolve_file(text, ents),
        IntentCategory.WEB_SEARCH: _resolve_web(text, ents),
        IntentCategory.MEMORY_OPERATION: _resolve_memory(text, raw, ents),
        IntentCategory.VOICE_CONTROL: _resolve_voice(text),
    }

    result = mapping.get(cat)
    if result:
        return result
    return None, {}


def _resolve_system(text: str, ents: Dict) -> tuple[Optional[str], Dict]:
    # Datetime requests
    if any(w in text for w in ("what time", "what's the time", "current time", "what date", "what is today's date", "what's today's date", "tell me the time", "tell me the date")):
        return "get_datetime", {}
    if any(w in text for w in ("cpu usage", "ram usage", "system performance", "system resource", "system info", "resource usage", "memory usage")):
        detail = "cpu" if "cpu" in text else ("ram" if "ram" in text else "overview")
        return "get_system_info", {"detail": detail}
    if any(w in text for w in ("list missions", "active missions", "what missions", "show missions")):
        return "list_active_missions", {}
    if any(w in text for w in ("open", "launch", "start")):
        return "launch_app", {"app_name": ents.get("app_name", "")}
    if any(w in text for w in ("close", "exit", "quit")):
        return "kill_process", {"identifier": ents.get("app_name", "")}
    if "what am i looking at" in text or "what is on my screen" in text:
        return "get_screen_context", {"include_image": False}
    if any(w in text for w in ("focused window", "active window", "current window")):
        return "get_focused_window", {}
    if any(w in text for w in ("list windows", "open windows", "visible windows", "what windows", "what applications are open")):
        return "list_windows", {}
    if any(w in text for w in ("monitors", "displays", "screen resolution")):
        return "get_monitor_info", {}
    if any(w in text for w in ("inspect controls", "visible controls", "inspect window")):
        return "inspect_window_controls", {}
    if any(w in text for w in ("find button", "find control", "find element", "locate button")):
        target = ents.get("target_name") or text.replace("find", "").replace("button", "").strip()
        return "find_ui_target", {"target_name": target}
    if "volume" in text:
        level = _extract_number(text, default=50)
        return "set_volume", {"level": level}
    if "screenshot" in text:
        return "take_screenshot", {}
    if any(w in text for w in ("usb", "peripherals", "connected devices")):
        bus = "USB" if "usb" in text else None
        return "get_connected_devices", {"bus_type": bus}
    if any(w in text for w in ("audio endpoints", "sound devices", "speakers", "microphones")):
        return "inspect_audio_endpoints", {}
    if any(w in text for w in ("battery", "power status", "charging", "ac power")):
        return "get_system_power_status", {}
    if any(w in text for w in ("morning briefing", "daily briefing", "evening summary", "status report", "give me a briefing", "briefing")):
        b_type = "MORNING" if "morning" in text else ("EVENING" if "evening" in text else "QUICK")
        return "get_daily_briefing", {"briefing_type": b_type}
    if any(w in text for w in ("proactivity status", "briefing status")):
        return "get_proactivity_status", {}
    if any(w in text for w in ("presentation mode", "gaming mode", "quiet mode", "set activity context")):
        mode = "PRESENTATION" if "presentation" in text else ("GAMING" if "gaming" in text else "NORMAL")
        quiet = True if "quiet" in text else None
        return "set_activity_context", {"context": mode, "quiet_mode": quiet}
    if any(w in text for w in ("restart", "reboot")):
        return "run_command", {"command": "shutdown /r /t 0"}
    return None, {}


def _resolve_web(text: str, ents: Dict) -> tuple[Optional[str], Dict]:
    query = ents.get("query")
    if not query:
        # Fallback extract query from text
        for prefix in ("search for", "search online for", "search the web for", "search", "look up", "research", "find information about", "find information on"):
            if prefix in text:
                query = text.split(prefix, 1)[1].strip()
                break
    if not query:
        query = text
    return "web_search", {"query": query}


def _resolve_file(text: str, ents: Dict) -> tuple[Optional[str], Dict]:
    path = ents.get("file_path", "")
    if any(w in text for w in ("delete", "remove")):
        return "delete_file", {"path": path}
    if any(w in text for w in ("write", "save", "create")) and any(w in text for w in ("file", "to file")):
        content = ents.get("content", "")
        return "write_file", {"path": path or "output.txt", "content": content}
    if any(w in text for w in ("find", "search for", "look for")):
        return "find_files", {"root": "~/", "pattern": path or "*"}
    if any(w in text for w in ("list", "show")):
        return "list_directory", {"path": path or "~/Desktop"}
    if any(w in text for w in ("read", "open", "show")):
        return "read_file", {"path": path}
    return None, {}


def _resolve_memory(text: str, raw: str, ents: Dict) -> tuple[Optional[str], Dict]:
    if any(w in text for w in ("remember that", "remember this", "note that", "save to memory")):
        content = ""
        for prefix in ("remember that", "remember this", "note that", "save to memory"):
            if prefix in text:
                idx = text.find(prefix) + len(prefix)
                content = raw[idx:].strip(" :,-.")
                break
        return "remember_fact", {"content": content or raw}
    if any(w in text for w in ("search memory", "search memories", "what do you remember about", "recall")):
        query = ""
        for prefix in ("search memory for", "search memories for", "what do you remember about", "recall"):
            if prefix in text:
                idx = text.find(prefix) + len(prefix)
                query = raw[idx:].strip(" :,-.")
                break
        return "search_memories", {"query": query or raw}
    return None, {}


def _resolve_voice(text: str) -> tuple[Optional[str], Dict]:
    # Handled by pipeline, not tool dispatcher
    return None, {}


def _extract_number(text: str, default: int = 50) -> int:
    import re
    m = re.search(r"\b(\d{1,3})\b", text)
    return int(m.group(1)) if m else default


def _parse_scheduled_at(entities: Dict[str, Any]) -> Optional[datetime]:
    """
    Best-effort parse of a scheduled time from intent entities.
    Full implementation deferred to APScheduler integration.
    Returns None when parsing fails — Executor falls back to immediate.
    """
    raw = entities.get("time") or entities.get("datetime") or entities.get("date")
    if not raw:
        return None
    try:
        from dateutil import parser as dparser  # type: ignore
        return dparser.parse(str(raw), fuzzy=True)
    except Exception:
        return None


def _build_confirmation_message(intent: "IntentResult") -> str:
    action_map = {
        "delete_file":  "delete a file",
        "kill_process": "terminate a process",
        "run_command":  "run a shell command",
        "write_file":   "write to a file",
        "append_file":  "modify a file",
    }
    first_destructive = next(
        (action_map[e] for e in action_map if e in intent.raw_text.lower()),
        "perform this action",
    )
    return (
        f"Sir, I am about to {first_destructive}. "
        f"Shall I proceed?"
    )


def _inject_failure_hint(
    intent:  "IntentResult",
    failure: "_FailureRecord",
) -> "IntentResult":
    from dataclasses import replace
    hint = f"[Previous attempt failed: {failure.error_message}. {failure.failure_hint or ''}]"
    return replace(
        intent,
        raw_text = f"{intent.raw_text} {hint}".strip(),
    )


def _empty_context() -> "MemoryContext":
    from jarvis.memory.types import MemoryContext
    return MemoryContext()
