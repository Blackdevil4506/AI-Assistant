"""
jarvis/reasoning/policy.py
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.reasoning import (
        ExecutionPlan,
        FailurePolicy,
        IntentResult,
        PlanStrategy,
        TaskPriority,
    )


@dataclass
class PolicyConfig:
    """Configurable thresholds. Override at construction — nothing is hardcoded."""

    # Confidence below which intent triggers LLM for system/file intents
    tool_direct_confidence_threshold: float = 0.80

    # Per-category max retries
    default_max_retries:   int = 2
    llm_max_retries:       int = 1
    tool_max_retries:      int = 3

    # Per-category timeouts (seconds)
    default_timeout_s:     float = 30.0
    llm_timeout_s:         float = 45.0
    tool_timeout_s:        float = 20.0
    web_search_timeout_s:  float = 15.0

    # Confirmation timeout (seconds)
    confirmation_timeout_s: float = 30.0

    # Destructive tool names that always require confirmation
    destructive_tools: tuple = (
        "delete_file", "kill_process", "run_command",
        "write_file", "append_file",
    )

    # Background task concurrency limit
    max_background_tasks: int = 2


class ReasoningPolicy:
    """
    Central decision authority for the reasoning layer.
    Pure logic — no async, no I/O, no external calls.
    """

    def __init__(self, config: Optional[PolicyConfig] = None) -> None:
        self._cfg = config or PolicyConfig()

    # ── Strategy selection ────────────────────────────────────────────────────

    def select_strategy(self, intent: "IntentResult") -> "PlanStrategy":
        from jarvis.reasoning import IntentCategory, PlanStrategy

        category   = intent.intent
        confidence = intent.confidence

        if category == IntentCategory.CONVERSATION:
            return PlanStrategy.CONVERSATION

        if category == IntentCategory.SYSTEM_CONTROL:
            return (
                PlanStrategy.DIRECT_TOOL
                if confidence >= self._cfg.tool_direct_confidence_threshold
                else PlanStrategy.LLM_GUIDED
            )

        if category == IntentCategory.FILE_OPERATION:
            destructive = any(
                k in str(intent.entities).lower() or k in getattr(intent, "raw_text", "").lower()
                for k in ("delete", "remove", "wipe")
            )
            return PlanStrategy.DIRECT_TOOL if destructive else PlanStrategy.LLM_GUIDED

        if category == IntentCategory.AUTOMATION:
            return PlanStrategy.TOOL_CHAIN

        if category in (
            IntentCategory.WEB_SEARCH,
            IntentCategory.REASONING,
            IntentCategory.CODING,
            IntentCategory.CYBERSECURITY,
        ):
            return PlanStrategy.LLM_GUIDED

        if category == IntentCategory.SCHEDULING:
            return PlanStrategy.MIXED

        if category == IntentCategory.MEMORY_OPERATION:
            return PlanStrategy.DIRECT_TOOL

        if category == IntentCategory.VOICE_CONTROL:
            return PlanStrategy.DIRECT_TOOL

        if category == IntentCategory.COMMUNICATION:
            return PlanStrategy.TOOL_CHAIN

        return PlanStrategy.LLM_GUIDED

    # ── LLM requirement ───────────────────────────────────────────────────────

    def requires_llm(self, intent: "IntentResult") -> bool:
        from jarvis.reasoning import IntentCategory, PlanStrategy

        strategy = self.select_strategy(intent)
        return strategy in (
            PlanStrategy.LLM_GUIDED,
            PlanStrategy.MIXED,
            PlanStrategy.CONVERSATION,
        )

    # ── Confirmation requirement ──────────────────────────────────────────────

    def requires_confirmation(
        self,
        intent: "IntentResult",
        plan:   "ExecutionPlan",
    ) -> bool:
        from jarvis.reasoning import StepType

        # Any step invoking a destructive tool
        for step in plan.steps:
            if (
                step.step_type == StepType.TOOL_CALL
                and step.tool_name in self._cfg.destructive_tools
            ):
                return True

        # Non-cancellable critical tasks
        from jarvis.reasoning import TaskPriority
        if plan.priority == TaskPriority.CRITICAL and not plan.cancellable:
            return True

        return False

    # ── Retry policy ──────────────────────────────────────────────────────────

    def max_retries(self, intent: "IntentResult") -> int:
        from jarvis.reasoning import IntentCategory

        if intent.intent in (
            IntentCategory.REASONING, IntentCategory.CONVERSATION,
            IntentCategory.CODING, IntentCategory.CYBERSECURITY,
        ):
            return self._cfg.llm_max_retries

        if intent.intent in (
            IntentCategory.SYSTEM_CONTROL, IntentCategory.FILE_OPERATION,
        ):
            return self._cfg.tool_max_retries

        return self._cfg.default_max_retries

    # ── Timeout policy ────────────────────────────────────────────────────────

    def timeout_s(self, intent: "IntentResult") -> float:
        from jarvis.reasoning import IntentCategory

        if intent.intent == IntentCategory.WEB_SEARCH:
            return self._cfg.web_search_timeout_s

        if self.requires_llm(intent):
            return self._cfg.llm_timeout_s

        return self._cfg.tool_timeout_s

    # ── Priority policy ───────────────────────────────────────────────────────

    def default_priority(self, intent: "IntentResult") -> "TaskPriority":
        from jarvis.reasoning import IntentCategory, TaskPriority

        if intent.intent in (
            IntentCategory.VOICE_CONTROL, IntentCategory.SYSTEM_CONTROL,
        ):
            return TaskPriority.HIGH

        if intent.intent in (
            IntentCategory.AUTOMATION, IntentCategory.SCHEDULING,
        ):
            return TaskPriority.LOW

        return TaskPriority.NORMAL

    # ── Interruption policy ───────────────────────────────────────────────────

    def can_interrupt(
        self,
        running:  "ExecutionPlan",
        incoming: "ExecutionPlan",
    ) -> bool:
        from jarvis.reasoning import StepType, TaskPriority

        if not running.interruptible:
            return False

        # Never interrupt a step mid-confirmation
        # (checked by executor at step boundaries, not here)

        if incoming.priority == TaskPriority.CRITICAL:
            return True

        if incoming.priority < running.priority:   # lower int = higher priority
            return True

        return False

    # ── Future hooks (no-op until subsystems exist) ───────────────────────────

    def security_check_required(self, intent: "IntentResult") -> bool:
        """Reserved for SecurityModule. Always False until wired."""
        return False

    def vision_required(self, intent: "IntentResult") -> bool:
        """Reserved for VisionModule. Always False until wired."""
        from jarvis.reasoning import IntentCategory
        return intent.intent == IntentCategory.VISION

    def preferred_provider(self, intent: "IntentResult") -> str:
        """Reserved for multi-provider LLM Router. Returns 'default' until wired."""
        return "default"
