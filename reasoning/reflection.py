"""
jarvis/reasoning/reflection.py
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, TYPE_CHECKING

from jarvis.reasoning.executor import ExecutionResult, ExecutionStatus
from jarvis.reasoning.planner import ExecutionPlan

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager
    from jarvis.memory.types import MemoryContext

logger = logging.getLogger(__name__)

_RETRY_CONFIDENCE_THRESHOLD  = 0.50
_REPLAN_CONFIDENCE_THRESHOLD = 0.25
_MAX_AUTO_RETRIES            = 2

_UNCERTAINTY_MARKERS = (
    "i'm not sure", "i am not sure", "i don't know", "i do not know",
    "not certain", "might be wrong", "i could be mistaken",
    "i'm uncertain", "unclear", "i think but", "possibly incorrect",
)

_HALLUCINATION_MARKERS = (
    "as an ai language model", "i don't have access to real-time",
    "i cannot browse the internet", "my knowledge cutoff",
    "i made that up", "i fabricated",
)


# ── Enums ─────────────────────────────────────────────────────────────────────

class FailureCategory(str, Enum):
    TOOL_ERROR          = "TOOL_ERROR"
    LLM_HALLUCINATION   = "LLM_HALLUCINATION"
    WRONG_INTENT        = "WRONG_INTENT"
    MISSING_CONTEXT     = "MISSING_CONTEXT"
    USER_CANCELLED      = "USER_CANCELLED"
    TIMEOUT             = "TIMEOUT"
    DEPENDENCY_FAILED   = "DEPENDENCY_FAILED"
    NONE                = "NONE"


# ── Result dataclasses ────────────────────────────────────────────────────────

@dataclass
class ReflectionReport:
    plan_id:            str
    success:            bool
    confidence:         float                     = 0.0
    quality_score:      float                     = 0.0
    failure_analysis:   Optional[str]              = None
    failure_category:   FailureCategory             = FailureCategory.NONE
    retry_recommended:  bool                       = False
    replan_recommended: bool                       = False
    retry_with_hint:    Optional[str]               = None
    learnings:          List[str]                  = field(default_factory=list)
    escalate_to_human:  bool                       = False


@dataclass
class RetryDecision:
    should_retry:  bool
    reason:        str
    modified_plan: Optional[ExecutionPlan] = None


# ── Type aliases for injected callables ──────────────────────────────────────

LLMAnalysisFn = Callable[[str], Awaitable[str]]


# ── ReflectionEngine ──────────────────────────────────────────────────────────

class ReflectionEngine:
    """
    Post-execution evaluator.

    Produces a confidence score for every ExecutionResult, classifies
    failures into actionable categories, decides whether to retry or
    replan, and writes learnings back into MemoryManager so future
    executions benefit from past mistakes.

    An optional llm_analyze callable enables deeper failure analysis
    for ambiguous cases (e.g. distinguishing WRONG_INTENT from
    MISSING_CONTEXT) — falls back to heuristic-only analysis when absent.
    """

    def __init__(
        self,
        memory:       "Optional[MemoryManager]" = None,
        bus:          Any                       = None,
        llm_analyze:  Optional[LLMAnalysisFn]    = None,
    ) -> None:
        self._memory      = memory
        self._bus         = bus
        self._llm_analyze = llm_analyze

    # ── Public API ────────────────────────────────────────────────────────────

    async def evaluate(
        self,
        plan:    ExecutionPlan,
        result:  ExecutionResult,
        context: "MemoryContext",
    ) -> ReflectionReport:
        """
        Score an ExecutionResult and recommend a recovery path.

        Confidence model:
          base 0.90 for fully COMPLETED with no skipped/retried steps
          -0.10 per skipped step
          -0.05 per retry performed
          -0.15 if response text contains uncertainty markers
          -0.30 if response text contains hallucination markers
          floor 0.0, ceiling 0.95
        """
        success = result.status == ExecutionStatus.COMPLETED

        confidence = self._score_confidence(plan, result)
        quality    = self._score_quality(plan, result)

        category = (
            FailureCategory.NONE if success
            else await self._classify_failure(plan, result)
        )

        retry_recommended  = (not success) and confidence < _RETRY_CONFIDENCE_THRESHOLD
        replan_recommended = (not success) and confidence < _REPLAN_CONFIDENCE_THRESHOLD

        # Confirmation cancellations are terminal — never retry/replan
        if category == FailureCategory.USER_CANCELLED:
            retry_recommended  = False
            replan_recommended = False

        failure_analysis = None
        retry_hint        = None
        if not success:
            failure_analysis, retry_hint = self._build_failure_analysis(category, result)

        learnings = await self.extract_learnings(plan, result)
        for content in learnings:
            if self._memory:
                try:
                    from jarvis.memory.types import MemoryProvenance, MemoryPrivacyLevel
                    prov = MemoryProvenance.MODEL_INFERRED
                    priv = MemoryPrivacyLevel.INTERNAL
                except Exception:
                    prov = None
                    priv = None
                kwargs = {
                    "tags": ["reflection", plan.intent.intent.value.lower()],
                    "metadata": {
                        "source_component": "REFLECTION_ENGINE",
                        "plan_id": plan.plan_id,
                        "confidence": report.confidence if 'report' in locals() else confidence,
                    }
                }
                if prov is not None:
                    kwargs["provenance"] = prov
                if priv is not None:
                    kwargs["privacy_level"] = priv
                await self._memory.remember(content, **kwargs)

        escalate = (
            replan_recommended
            and plan.max_replans <= 0
            and category in (FailureCategory.TOOL_ERROR, FailureCategory.DEPENDENCY_FAILED)
        )

        report = ReflectionReport(
            plan_id            = plan.plan_id,
            success            = success,
            confidence         = round(confidence, 3),
            quality_score      = round(quality, 3),
            failure_analysis   = failure_analysis,
            failure_category   = category,
            retry_recommended  = retry_recommended,
            replan_recommended = replan_recommended,
            retry_with_hint    = retry_hint,
            learnings          = learnings,
            escalate_to_human  = escalate,
        )

        await self._emit(
            "reasoning.reflection_complete",
            plan_id    = plan.plan_id,
            confidence = report.confidence,
            retry      = report.retry_recommended,
            replan     = report.replan_recommended,
        )

        return report

    async def should_retry(
        self,
        plan:    ExecutionPlan,
        result:  ExecutionResult,
        attempt: int,
    ) -> RetryDecision:
        """
        Standalone retry gate, usable independently of evaluate().
        Caps automatic retries at _MAX_AUTO_RETRIES regardless of
        confidence to prevent infinite loops.
        """
        if result.status == ExecutionStatus.CANCELLED:
            return RetryDecision(should_retry=False, reason="user cancelled — no retry")

        if attempt >= _MAX_AUTO_RETRIES:
            return RetryDecision(
                should_retry=False,
                reason=f"max auto-retries ({_MAX_AUTO_RETRIES}) reached",
            )

        confidence = self._score_confidence(plan, result)
        if confidence >= _RETRY_CONFIDENCE_THRESHOLD:
            return RetryDecision(
                should_retry=False,
                reason=f"confidence {confidence:.2f} above retry threshold",
            )

        category = await self._classify_failure(plan, result)
        if category in (FailureCategory.USER_CANCELLED,):
            return RetryDecision(should_retry=False, reason="user cancelled")

        return RetryDecision(
            should_retry=True,
            reason=f"confidence {confidence:.2f} below threshold, category={category.value}",
        )

    async def extract_learnings(
        self,
        plan:   ExecutionPlan,
        result: ExecutionResult,
    ) -> List[str]:
        """
        Derive short, reusable facts from this execution for long-term memory.
        Conservative — only emits a learning when there is a clear, specific
        signal worth remembering (avoids polluting memory with noise).
        """
        learnings: List[str] = []
        if getattr(plan, "intent", None) and hasattr(plan.intent, "intent"):
            intent_name = plan.intent.intent.value.lower()
        else:
            intent_name = "general"

        if result.status == ExecutionStatus.FAILED and result.error:
            failing_tool = self._tool_from_failed_step(plan, result.failed_step_id)
            if failing_tool:
                learnings.append(
                    f"Tool '{failing_tool}' failed for intent '{intent_name}': "
                    f"{result.error[:120]}"
                )

        if result.attempts >= 2 and result.status == ExecutionStatus.COMPLETED:
            learnings.append(
                f"Intent '{intent_name}' required {result.attempts} attempts "
                f"before succeeding — consider adjusting default strategy."
            )

        if result.total_duration_s > plan.timeout_s * 0.8:
            learnings.append(
                f"Intent '{intent_name}' execution took "
                f"{result.total_duration_s:.1f}s, close to the "
                f"{plan.timeout_s:.0f}s timeout — consider raising it."
            )

        if self._contains_marker(result.response, _HALLUCINATION_MARKERS):
            learnings.append(
                f"LLM response for intent '{intent_name}' contained "
                f"hallucination markers — review prompt for this category."
            )

        return learnings

    # ── Confidence / quality scoring ──────────────────────────────────────────

    def _score_confidence(
        self,
        plan:   ExecutionPlan,
        result: ExecutionResult,
    ) -> float:
        if result.status != ExecutionStatus.COMPLETED:
            base = 0.30
        else:
            base = 0.90

        skipped_steps = max(0, result.steps_total - result.steps_completed)
        base -= 0.10 * skipped_steps
        base -= 0.05 * max(0, result.attempts)

        if self._contains_marker(result.response, _UNCERTAINTY_MARKERS):
            base -= 0.15

        if self._contains_marker(result.response, _HALLUCINATION_MARKERS):
            base -= 0.30

        return max(0.0, min(0.95, base))

    def _score_quality(
        self,
        plan:   ExecutionPlan,
        result: ExecutionResult,
    ) -> float:
        if not result.response or not result.response.strip():
            return 0.0

        score = 0.7
        length = len(result.response.strip())

        if length < 5:
            score -= 0.4
        elif length > 2000:
            score -= 0.1

        if result.status == ExecutionStatus.COMPLETED:
            score += 0.2

        if result.tool_calls_made:
            score += 0.1

        return max(0.0, min(1.0, score))

    # ── Failure classification ────────────────────────────────────────────────

    async def _classify_failure(
        self,
        plan:   ExecutionPlan,
        result: ExecutionResult,
    ) -> FailureCategory:
        if result.status == ExecutionStatus.CANCELLED:
            error_lower = (result.error or "").lower()
            if "denied" in error_lower or "cancel" in error_lower:
                return FailureCategory.USER_CANCELLED
            return FailureCategory.USER_CANCELLED

        error_text = (result.error or "").lower()

        if "timed out" in error_text or "timeout" in error_text:
            return FailureCategory.TIMEOUT

        if result.status == ExecutionStatus.AWAITING_DEPENDENCY:
            return FailureCategory.DEPENDENCY_FAILED

        if self._tool_from_failed_step(plan, result.failed_step_id):
            return FailureCategory.TOOL_ERROR

        if self._contains_marker(result.response, _HALLUCINATION_MARKERS):
            return FailureCategory.LLM_HALLUCINATION

        if not result.response and result.llm_calls_made > 0:
            return FailureCategory.MISSING_CONTEXT

        # Ambiguous — defer to LLM analysis if available
        if self._llm_analyze:
            try:
                verdict = await self._llm_analyze(
                    f"Classify this JARVIS task failure into one of: "
                    f"WRONG_INTENT, MISSING_CONTEXT, TOOL_ERROR, LLM_HALLUCINATION. "
                    f"Intent: {plan.intent.intent.value}. "
                    f"Error: {result.error or '(none)'}. "
                    f"Response: {result.response[:200]}. "
                    f"Reply with the category name only."
                )
                verdict = verdict.strip().upper()
                if verdict in FailureCategory.__members__:
                    return FailureCategory[verdict]
            except Exception as exc:
                logger.debug(f"[reflection] LLM failure analysis unavailable: {exc}")

        return FailureCategory.TOOL_ERROR if result.tool_calls_made else FailureCategory.WRONG_INTENT

    def _build_failure_analysis(
        self,
        category: FailureCategory,
        result:   ExecutionResult,
    ) -> tuple[str, Optional[str]]:
        analyses: Dict[FailureCategory, tuple[str, str]] = {
            FailureCategory.TOOL_ERROR: (
                f"A tool call failed: {result.error or 'unknown error'}.",
                "Try an alternative tool or adjust the arguments.",
            ),
            FailureCategory.LLM_HALLUCINATION: (
                "The LLM response showed signs of hallucination or fabrication.",
                "Regenerate with a stricter prompt or lower temperature.",
            ),
            FailureCategory.WRONG_INTENT: (
                "The classified intent likely did not match the user's actual request.",
                "Reclassify with the original text and additional context.",
            ),
            FailureCategory.MISSING_CONTEXT: (
                "The LLM lacked sufficient context to produce a response.",
                "Fetch additional memory context before retrying.",
            ),
            FailureCategory.TIMEOUT: (
                f"The step exceeded its timeout: {result.error or ''}",
                "Increase the timeout or simplify the step.",
            ),
            FailureCategory.DEPENDENCY_FAILED: (
                "A prerequisite step did not complete, blocking this task.",
                "Resolve the failed dependency before retrying.",
            ),
            FailureCategory.USER_CANCELLED: (
                "The user declined or cancelled the requested action.",
                None,
            ),
        }
        analysis, hint = analyses.get(category, ("Unspecified failure.", None))
        return analysis, hint

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _contains_marker(text: str, markers: tuple) -> bool:
        if not text:
            return False
        lowered = text.lower()
        return any(m in lowered for m in markers)

    @staticmethod
    def _tool_from_failed_step(
        plan: ExecutionPlan,
        failed_step_id: Optional[str],
    ) -> Optional[str]:
        if not failed_step_id:
            return None
        step = plan.step_by_id(failed_step_id)
        return step.tool_name if step else None

    # ── Self-improvement hook (future) ────────────────────────────────────────

    async def suggest_policy_adjustment(
        self,
        reports: List[ReflectionReport],
    ) -> Dict[str, Any]:
        """
        Reserved hook for future self-improvement: aggregate ReflectionReports
        across sessions to recommend ReasoningPolicy threshold adjustments
        (e.g. raise timeout for an intent category with frequent TIMEOUT
        failures). No-op until a policy-tuning subsystem is wired in.
        """
        return {}

    # ── EventBus helper ───────────────────────────────────────────────────────

    async def _emit(self, event: str, **data: Any) -> None:
        if self._bus is None:
            return
        try:
            await self._bus.emit(event, **data)
        except Exception as exc:
            logger.debug(f"[reflection] bus emit failed for '{event}': {exc}")
